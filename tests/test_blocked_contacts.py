"""Bounced, invalid and suppressed contacts never reach a user, a draft or a sheet."""

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from src.graphs.agents.email_agent import build_email_subgraph
from src.graphs.agents.sheet_agent import build_sheet_subgraph
from src.tools.google_oauth import SHEETS_SCOPE


class ConnectedGoogle:
    """Stands in for OAuthTokenRepository with a linked account."""

    async def get_tokens(self, provider, user_id):
        return {"access_token": "t", "scopes": [SHEETS_SCOPE], "expires_at": None}


def emails(rows):
    return [r["email"] for r in rows if r["email"]]


@pytest.mark.parametrize("status", ["bounced", "invalid"])
async def test_lookup_and_discovery_hide_dead_contacts(repo, add_company, status):
    add_company("Acme", "acme.com", ["dead@acme.com"], verification_status=status)
    add_company("Beta", "beta.com", ["hr@beta.com"])

    assert await repo.lookup_hr(normalized_name="acme") == []
    assert emails(await repo.discover_by_region()) == ["hr@beta.com"]


async def test_address_that_bounced_at_one_company_is_hidden_at_another(repo, add_company):
    add_company("Acme", "acme.com", ["hr@group.com"], verification_status="bounced")
    add_company("Beta", "beta.com", ["hr@group.com"])

    assert await repo.lookup_hr(normalized_name="beta") == []


async def test_finding_a_bounced_address_again_does_not_bring_it_back(repo, db, add_company):
    add_company("Acme", "acme.com", ["hr@acme.com"], verification_status="bounced")

    saved = await repo.upsert_discovered_records(
        [{"company_name": "Acme", "email": "hr@acme.com", "source": "web_tavily"}]
    )

    assert saved == []
    assert db.execute("SELECT verification_status FROM contacts").fetchall() == [
        {"verification_status": "bounced"}
    ]


@pytest.mark.parametrize("bulk", [False, True])
async def test_contact_that_bounced_since_the_lookup_is_not_drafted(repo, add_company, bulk):
    add_company("Acme", "acme.com", ["hr@acme.com"], verification_status="bounced")
    match = {"company_name": "Acme", "email": "hr@acme.com"}

    result = await build_email_subgraph(repo).ainvoke({"db_matches": [match], "draft_all": bulk})

    assert result["draft_status"] == "blocked_suppressed"
    assert "__interrupt__" not in result


async def test_contact_blocked_since_the_lookup_is_not_exported(repo, add_company):
    add_company("Acme", "acme.com", ["hr@acme.com"], verification_status="bounced")
    await repo.suppress_email("stop@acme.com")
    rows = [{"company_name": "Acme", "email": e} for e in ("hr@acme.com", "stop@acme.com", "ok@acme.com")]
    graph = build_sheet_subgraph(repo, ConnectedGoogle())
    graph.checkpointer = MemorySaver()

    result = await graph.ainvoke({"db_matches": rows}, {"configurable": {"thread_id": "t"}})

    [pause] = result["__interrupt__"]
    assert [row[4] for row in pause.value["preview_rows"]] == ["ok@acme.com"]


async def test_contact_suppressed_while_approval_is_pending_is_not_written(repo, web):
    web["sheets.googleapis.com"] = {"spreadsheetId": "s1"}
    graph = build_sheet_subgraph(repo, ConnectedGoogle())
    graph.checkpointer = MemorySaver()
    thread = {"configurable": {"thread_id": "t"}}
    rows = [{"company_name": "Acme", "email": e} for e in ("hr@acme.com", "ok@acme.com")]
    await graph.ainvoke({"db_matches": rows}, thread)
    await repo.suppress_email("hr@acme.com")

    await graph.ainvoke(Command(resume={"approved": True}), thread)

    written = "".join(body for host, body in web.requests if host == "sheets.googleapis.com")
    assert "ok@acme.com" in written and "hr@acme.com" not in written
