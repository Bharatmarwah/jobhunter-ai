"""HR lookup and discovery with fake Tavily and Firecrawl replies."""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from src import config
from src.db.config import settings
from src.graphs.agents.research_agent import build_research_subgraph
from src.graphs.supervisor import build_master_graph

PAGE = "https://blog.example.net/who-is-hiring"


@pytest.fixture
def search(web, monkeypatch):
    """Set what Tavily finds and, optionally, what Firecrawl reads on the page."""

    def set_result(snippet="", title="Who is hiring", url=PAGE, page_text=None):
        monkeypatch.setattr(settings, "tavily_api_key", "fake")
        web["api.tavily.com"] = {"results": [{"title": title, "url": url, "content": snippet}]}
        if page_text is not None:
            monkeypatch.setattr(settings, "firecrawl_api_key", "fake")
            web["api.firecrawl.dev"] = {"data": {"markdown": page_text}}

    return set_result


async def lookup(repo, **state):
    return await build_research_subgraph(repo).ainvoke({"current_task": "lookup_hr", **state})


def contacts(db):
    return db.execute(
        "SELECT c.name, c.normalized_domain AS domain, k.email FROM contacts k "
        "JOIN companies c ON c.id = k.company_id WHERE k.source <> 'test_csv' ORDER BY k.id"
    ).fetchall()


async def test_email_on_a_third_party_page_is_quarantined_and_the_user_is_told(repo, db, search):
    search(page_text="Contact press@blog.example.net")

    result = await lookup(repo, raw_company_name="Acme")

    assert contacts(db) == []
    [row] = db.execute("SELECT source_file, reason FROM import_quarantine").fetchall()
    assert row["source_file"] == PAGE
    assert row["reason"].startswith("company_domain_unknown:")
    assert not result.get("db_matches")
    assert "1 email was found but not saved" in result["errors"][-1]


async def test_stale_company_is_refreshed_using_its_stored_domain(repo, db, add_company, search):
    add_company("Acme", "acme.com", ["old@acme.com"])
    db.execute("UPDATE contacts SET last_checked_at = now() - interval '60 days'")
    search(snippet="Write to hr@acme.com or tips@blog.example.net")

    await lookup(repo, raw_company_name="Acme")

    assert contacts(db) == [{"name": "Acme", "domain": "acme.com", "email": "hr@acme.com"}]


async def test_similar_company_does_not_lend_its_domain(repo, db, add_company, search):
    add_company("Notion Ink", "notionink.com", ["old@notionink.com"])
    db.execute("UPDATE contacts SET last_checked_at = now() - interval '60 days'")
    search(snippet="hr@notionink.com")

    await lookup(repo, raw_company_name="Notion")

    assert contacts(db) == []


async def test_domain_typed_by_the_user_lets_a_new_company_be_saved(repo, db, search):
    search(snippet="hr@acme.com")

    await lookup(repo, raw_company_name="Acme", normalized_domain="acme.com")

    assert contacts(db) == [{"name": "Acme", "domain": "acme.com", "email": "hr@acme.com"}]


async def test_discovery_saves_only_addresses_on_the_page_owners_domain(repo, db, search):
    search(snippet="jobs@beta.io, someone@gmail.com", title="Beta", url="https://beta.io/careers")

    await build_research_subgraph(repo).ainvoke(
        {"current_task": "discover_companies", "region": "pune", "target_count": 5}
    )

    assert contacts(db) == [{"name": "Beta", "domain": "beta.io", "email": "jobs@beta.io"}]


@pytest.mark.parametrize(
    ("message", "guess"),
    [
        ("Find HR for Acme", "guess.com"),
        ("Find HR for Acme, not-guess.com", "guess.com"),
        ("Find HR for Acme, guess.com.br", "guess.com"),
    ],
)
async def test_domain_guessed_by_the_llm_is_not_trusted(repo, db, search, monkeypatch, message, guess):
    await ask(repo, search, monkeypatch, message, guess)

    assert contacts(db) == []


@pytest.mark.parametrize("site", ["acme.com", "https://www.acme.com/careers", "careers.acme.com", "Acme.com."])
async def test_domain_in_the_message_is_trusted(repo, db, search, monkeypatch, site):
    await ask(repo, search, monkeypatch, f"Find HR for Acme, {site}", "acme.com")

    assert [c["email"] for c in contacts(db)] == ["hr@acme.com"]


async def ask(repo, search, monkeypatch, message, llm_domain):
    """Send a message through the whole graph; the LLM reports llm_domain and so does the web."""

    class FakeLLM:
        async def ainvoke(self, messages):
            return AIMessage(
                json.dumps(
                    {"intents": ["lookup_hr"], "raw_company_name": "Acme", "normalized_domain": llm_domain}
                )
            )

    monkeypatch.setattr(config, "_llm_instance", FakeLLM())
    search(snippet=f"hr@{llm_domain}")
    return await build_master_graph(repo, MemorySaver()).ainvoke(
        {"messages": [HumanMessage(message)]}, {"configurable": {"thread_id": "t"}}
    )


async def discover(repo):
    await build_research_subgraph(repo).ainvoke(
        {"current_task": "discover_companies", "region": "pune", "target_count": 5}
    )


async def test_article_about_a_company_does_not_give_it_the_publishers_email(repo, db, search):
    search(snippet="press@leaddir.net", title="Acme - Careers and HR", url="https://leaddir.net/acme")

    await discover(repo)

    assert contacts(db) == [
        {"name": "leaddir.net", "domain": "leaddir.net", "email": "press@leaddir.net"}
    ]


async def test_careers_subdomain_belongs_to_the_main_domain(repo, db, search):
    search(snippet="hr@acme.com", title="Acme", url="https://careers.acme.com/openings")

    await discover(repo)

    assert contacts(db) == [{"name": "Acme", "domain": "acme.com", "email": "hr@acme.com"}]


async def test_job_board_named_in_the_message_is_not_the_companys_domain(repo, db, add_company, search):
    cid = add_company("Acme")
    search(snippet="hr@naukri.com")

    await lookup(repo, raw_company_name="Acme", normalized_domain="naukri.com")

    assert contacts(db) == []
    row = db.execute("SELECT normalized_domain FROM companies WHERE id = %s", (cid,)).fetchone()
    assert row["normalized_domain"] is None


async def test_job_board_can_itself_be_the_company(repo, db, search):
    search(snippet="hr@naukri.com")

    await lookup(repo, raw_company_name="Naukri", normalized_domain="naukri.com")

    assert [c["email"] for c in contacts(db)] == ["hr@naukri.com"]
