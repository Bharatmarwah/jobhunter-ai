"""Test harness: a throwaway Postgres, no .env, no network.

Start the database with:
  docker run -d --name job_hunt_test_db -e POSTGRES_PASSWORD=test \
    -e POSTGRES_DB=job_hunt_test -p 127.0.0.1:55432:5432 postgres:16
"""

import json
import os
import sys
from pathlib import Path

import dns.asyncresolver
import httpx
import psycopg
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres:test@127.0.0.1:55432/job_hunt_test"
)
# The schema is dropped on every run, so refuse anything that is not a test database.
if not psycopg.conninfo.conninfo_to_dict(TEST_DATABASE_URL)["dbname"].endswith("_test"):
    raise RuntimeError("TEST_DATABASE_URL must name a database ending in _test.")

# Must happen before anything imports src: settings are read at import time.
os.environ["ENV_FILE"] = ""
LEAKY_SUFFIXES = ("_API_KEY", "_CLIENT_ID", "_CLIENT_SECRET")
LEAKY_NAMES = {"API_TOKENS", "APP_ENV", "CORS_ORIGINS"}
for name in [n for n in os.environ if n.upper().endswith(LEAKY_SUFFIXES) or n.upper() in LEAKY_NAMES]:
    del os.environ[name]
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

from psycopg.rows import dict_row  # noqa: E402
from psycopg_pool import AsyncConnectionPool  # noqa: E402

from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402

from src import config  # noqa: E402
from src.db.repositories.outreach_repo import OutreachRepository  # noqa: E402
from src.graphs.supervisor import build_master_graph  # noqa: E402
from src.tools import http_client  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def schema():
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        conn.execute("DROP SCHEMA IF EXISTS langgraph CASCADE")
        conn.execute((ROOT / "tests" / "schema.sql").read_text())


class FakeWeb(dict):
    """Replies by host, plus every request sent as (host, body)."""

    def __init__(self):
        super().__init__()
        self.requests: list[tuple[str, str]] = []


@pytest.fixture(autouse=True)
def web(monkeypatch):
    """Fake internet: host -> JSON body. Any other host fails the test, so nothing is spent."""
    replies = FakeWeb()

    async def answer(self, request):
        if request.url.host not in replies:
            raise AssertionError(f"Test tried to reach {request.url.host}")
        replies.requests.append((request.url.host, request.content.decode()))
        return httpx.Response(200, content=json.dumps(replies[request.url.host]), request=request)

    async def no_dns(domain, *args, **kwargs):
        raise AssertionError(f"Test tried to look up {domain}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)
    monkeypatch.setattr(dns.asyncresolver, "resolve", no_dns)
    monkeypatch.setattr(http_client, "_client", None)
    return replies


@pytest.fixture
def db(schema):
    """Autocommit connection for arranging and inspecting rows; tables start empty."""
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True, row_factory=dict_row) as conn:
        conn.execute(
            "TRUNCATE public.companies, public.contacts, public.import_quarantine, "
            "public.suppressed_emails, public.oauth_tokens RESTART IDENTITY CASCADE"
        )
        yield conn


@pytest.fixture
async def pool():
    async with AsyncConnectionPool(
        TEST_DATABASE_URL, min_size=1, max_size=4, open=False, kwargs={"row_factory": dict_row}
    ) as p:
        yield p


@pytest.fixture
def add_company(db):
    def add(name, domain=None, contacts=(), **status):
        cid = db.execute(
            "INSERT INTO companies (name, normalized_name, domain, normalized_domain, source) "
            "VALUES (%s, lower(%s), %s, %s, 'test_csv') RETURNING id",
            (name, name, domain, domain),
        ).fetchone()["id"]
        for email in contacts:
            db.execute(
                "INSERT INTO contacts (company_id, email, email_type, source, confidence, verification_status) "
                "VALUES (%s, %s, 'hr_direct', 'test_csv', 0.5, %s)",
                (cid, email, status.get("verification_status", "unverified")),
            )
        return cid

    return add


@pytest.fixture
def mx():
    """DNS answers by domain; anything not listed accepts mail."""
    return {}


@pytest.fixture
def repo(pool, db, mx):
    async def fake_has_mx(domain):
        return mx.get(domain, True)

    return OutreachRepository(pool, has_mx=fake_has_mx)


@pytest.fixture
def say(repo, monkeypatch):
    """Send one message in a thread, with the LLM reading it as the given fields.

    offline=True makes the LLM fail. send.prompts holds what the LLM was shown.
    """
    graph = build_master_graph(repo, MemorySaver())

    async def send(message, offline=False, **llm_reading):
        class FakeLLM:
            async def ainvoke(self, messages):
                if offline:
                    raise TimeoutError
                send.prompts.append(messages[-1].content)
                return AIMessage(json.dumps({"intents": ["lookup_hr"], **llm_reading}))

        monkeypatch.setattr(config, "_llm_instance", FakeLLM())
        return await graph.ainvoke(
            {"messages": [HumanMessage(message)]}, {"configurable": {"thread_id": "t"}}
        )

    send.prompts = []
    return send
