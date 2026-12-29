"""Who may call the API, as which user, and which threads they can touch."""

from contextlib import asynccontextmanager

import dns.asyncresolver
import httpx
import pytest

from src import main
from src.db.config import settings

ALICE = "alice-token-0123456789-0123456789"
BOB = "bob-token-0123456789-0123456789-01"
PUBLIC = {"/health/db", "/auth/google/callback"}


@asynccontextmanager
async def running_api(ip="127.0.0.1", host="localhost:8000", **headers):
    async with main.app.router.lifespan_context(main.app):
        transport = httpx.ASGITransport(app=main.app, client=(ip, 5000))
        async with httpx.AsyncClient(
            transport=transport, base_url=f"http://{host}", headers=headers
        ) as client:
            yield client


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def tokens(db, monkeypatch):
    monkeypatch.setattr(settings, "api_tokens", f"alice:{ALICE}, bob:{BOB}")


async def test_without_tokens_only_this_computer_may_call_the_api(db):
    async with running_api() as api:
        assert (await api.get("/auth/google/status")).json()["user_id"] == "default"
    async with running_api(ip="192.168.1.20") as api:
        assert (await api.get("/auth/google/status")).status_code == 401


@pytest.mark.parametrize(
    "request_from",
    [{"host": "rebound.evil.com:8000"}, {"Origin": "https://evil.com"}, {"Origin": "null"}, {"Origin": "http://["}],
)
async def test_without_tokens_other_websites_cannot_use_the_open_local_api(db, request_from):
    async with running_api(**request_from) as api:
        assert (await api.post("/auth/google/disconnect")).status_code == 401


async def test_local_frontend_may_use_the_open_local_api(db):
    async with running_api(Origin="http://localhost:5173") as api:
        assert (await api.post("/auth/google/disconnect")).status_code == 200


@pytest.mark.parametrize("headers", [{}, bearer("wrong"), bearer(""), {"Authorization": f"Basic {ALICE}"}])
async def test_every_private_endpoint_needs_a_valid_token(tokens, headers):
    async with running_api() as api:
        for path, methods in main.app.openapi()["paths"].items():
            if path in PUBLIC:
                continue
            for method in methods:
                res = await api.request(method, path.replace("{thread_id}", "t"), headers=headers)
                assert res.status_code == 401, f"{method} {path}"


async def test_the_token_decides_the_user(tokens):
    async with running_api() as api:
        res = await api.get("/auth/google/status", headers=bearer(ALICE))
        assert res.json()["user_id"] == "alice"


async def test_naming_another_user_is_refused(tokens):
    async with running_api() as api:
        alice = bearer(ALICE)
        assert (await api.get("/auth/google/status?user_id=bob", headers=alice)).status_code == 403
        assert (
            await api.get("/auth/google/status", headers={**alice, "X-User-Id": "bob"})
        ).status_code == 403
        assert (
            await api.post("/chat/t", json={"message": "hi", "user_id": "bob"}, headers=alice)
        ).status_code == 403
        assert (await api.get("/auth/google/status?user_id=alice", headers=alice)).status_code == 200


async def test_users_cannot_reach_each_others_threads(tokens, add_company):
    add_company("Acme", "acme.com", ["hr@acme.com"])
    async with running_api() as api:

        async def chat(token, thread="t", **body):
            return (await api.post(f"/chat/{thread}", json=body, headers=bearer(token))).json()

        paused = await chat(ALICE, message="Find HR for Acme and draft a cold email")
        assert paused["interrupts"][0]["action"] == "ask_email_context"

        intruder = await chat(BOB, resume={"tone": "Formal", "context": "x"})
        assert intruder["matches"] == [] and intruder["interrupts"] == []

        resumed = await chat(ALICE, resume={"tone": "Formal", "context": "backend role"})
        assert resumed["interrupts"][0]["action"] == "save_email_draft"
        assert resumed["thread_id"] == "t"


@pytest.mark.parametrize("value", ["alice", "alice:short", "../x:" + "a" * 40, f"a:{ALICE},b:{ALICE}"])
async def test_unusable_tokens_stop_startup_without_being_printed(db, monkeypatch, value):
    monkeypatch.setattr(settings, "api_tokens", value)
    with pytest.raises(RuntimeError, match="API_TOKENS") as error:
        async with running_api():
            pass
    assert value.split(":")[-1] not in str(error.value)


async def test_outside_development_tokens_are_required(db, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    with pytest.raises(RuntimeError, match="API_TOKENS"):
        async with running_api():
            pass


async def test_outside_development_a_broken_checkpointer_stops_startup(tokens, monkeypatch):
    async def broken():
        raise OSError("checkpoint database is down")

    monkeypatch.setattr(main, "get_create_checkpoint_pool", broken)
    async with running_api() as api:
        assert (await api.get("/health/db")).status_code == 200

    monkeypatch.setattr(settings, "app_env", "production")
    with pytest.raises(RuntimeError, match="checkpointer"):
        async with running_api():
            pass


async def test_oauth_callback_page_cannot_run_injected_script(db):
    async with running_api() as api:
        res = await api.get("/auth/google/callback", params={"error": "</script><script>alert(1)</script>"})
        assert "<script>alert(1)" not in res.text


async def test_oauth_callback_tells_only_the_frontend(db, monkeypatch):
    monkeypatch.setattr(settings, "cors_origins", "https://jobs.example.com")
    async with running_api() as api:
        page = (await api.get("/auth/google/callback", params={"error": "access_denied"})).text
        assert '"https://jobs.example.com"' in page
        assert "'*'" not in page and '"*"' not in page


async def test_suppressed_contact_disappears_from_the_thread(db, add_company):
    add_company("Acme", "acme.com", ["hr@acme.com", "jobs@acme.com"])
    async with running_api() as api:
        found = (await api.post("/chat/t", json={"message": "Find HR for Acme"})).json()
        assert len(found["matches"]) == 2
        await api.post("/suppressions", json={"email": "hr@acme.com"})

        later = (await api.post("/chat/t", json={"message": "hello"})).json()
        assert [m["email"] for m in later["matches"]] == ["jobs@acme.com"]


async def test_broken_web_data_does_not_fail_the_request(db, web, monkeypatch):
    async def no_records(*args, **kwargs):
        return []

    monkeypatch.setattr(dns.asyncresolver, "resolve", no_records)
    monkeypatch.setattr(settings, "tavily_api_key", "fake")
    web["api.tavily.com"] = {
        "results": [{"title": "x\x00", "url": "https://e.net/\x00", "content": "a@b.com \x00 \ud800"}]
    }
    async with running_api() as api:
        res = await api.post("/chat/t", json={"message": "Find HR for Acme"})
        assert res.status_code == 200, res.text
    assert db.execute("SELECT count(*) AS n FROM import_quarantine").fetchone()["n"] == 1
