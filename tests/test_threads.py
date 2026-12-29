"""Reopening a conversation, and answering only the question that is really pending."""

import json

import httpx
import pytest
from langchain_core.messages import AIMessage
from test_api_auth import running_api

from src import config
from src.db.config import settings
from src.graphs.supervisor import _build_reply_text, technical_errors
from src.tools.http_client import describe_error


@pytest.fixture
def drafting(add_company, monkeypatch):
    """An LLM that always reads "find Acme's HR and draft a mail"."""
    add_company("Acme", "acme.com", ["hr@acme.com"])

    class FakeLLM:
        async def ainvoke(self, messages):
            return AIMessage(json.dumps({"intents": ["lookup_hr", "draft_email"], "raw_company_name": "Acme"}))

    monkeypatch.setattr("src.main.init_llm", lambda: None)
    monkeypatch.setattr(config, "_llm_instance", FakeLLM())


async def test_an_open_question_is_still_there_when_the_conversation_is_reopened(drafting):
    async with running_api() as api:
        sent = (await api.post("/chat/reopen-0", json={"message": "HR for Acme and draft a mail"})).json()
        opened = (await api.get("/chat/reopen-0")).json()

    assert opened["status"] == "interrupted"
    assert opened["interrupts"] == sent["interrupts"]
    assert opened["interrupt_id"] == sent["interrupt_id"]
    assert opened["messages"] == [{"role": "user", "text": "HR for Acme and draft a mail"}]
    assert [m["email"] for m in opened["matches"]] == ["hr@acme.com"]


async def test_an_old_card_cannot_answer_the_next_question(drafting):
    async with running_api() as api:
        first = (await api.post("/chat/reopen-1", json={"message": "HR for Acme and draft a mail"})).json()
        answer = {"resume": {"tone": "Casual", "context": ""}, "interrupt_id": first["interrupt_id"]}
        second = (await api.post("/chat/reopen-1", json=answer)).json()
        repeated = await api.post("/chat/reopen-1", json=answer)
        still_open = (await api.get("/chat/reopen-1")).json()

    assert second["interrupts"][0]["action"] == "save_email_draft"
    assert repeated.status_code == 409
    assert still_open["interrupt_id"] == second["interrupt_id"] != first["interrupt_id"]


async def test_an_unknown_conversation_is_empty():
    async with running_api() as api:
        opened = (await api.get("/chat/never-used")).json()

    assert (opened["messages"], opened["status"]) == ([], "completed")


async def test_blocked_contacts_do_not_come_back_with_an_old_conversation(drafting):
    async with running_api() as api:
        await api.post("/chat/reopen-3", json={"message": "HR for Acme and draft a mail"})
        await api.post("/suppressions", json={"email": "hr@acme.com"})
        opened = (await api.get("/chat/reopen-3")).json()

    assert opened["matches"] == []


async def test_a_failed_step_is_not_shown_as_still_working(drafting, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr("src.db.repositories.outreach_repo.OutreachRepository.lookup_hr", broken)
    async with running_api() as api:
        failed = await api.post("/chat/reopen-4", json={"message": "HR for Acme"})
        opened = (await api.get("/chat/reopen-4")).json()

    assert failed.status_code == 500
    assert opened["status"] == "completed"


APOLLO_REFUSAL = "The api/v1/mixed_people/api_search API is not included in your Free plan."


async def test_a_service_error_is_explained_kindly_and_kept_for_the_console(db, monkeypatch):
    """The real case: Apollo refuses a free plan. The key in its answer must not get out."""

    async def refuse(self, request):
        body = {"error": APOLLO_REFUSAL, "key": request.headers["X-Api-Key"]}
        return httpx.Response(403, json=body, request=request)

    class FakeLLM:
        async def ainvoke(self, messages):
            return AIMessage(json.dumps({"intents": ["lookup_hr"], "raw_company_name": "Acme"}))

    monkeypatch.setattr("src.main.init_llm", lambda: None)
    monkeypatch.setattr(config, "_llm_instance", FakeLLM())
    monkeypatch.setattr(settings, "apollo_api_key", "secret-apollo-key")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
    async with running_api() as api:
        sent = (await api.post("/chat/reopen-5", json={"message": "HR for Acme"})).json()
        opened = (await api.get("/chat/reopen-5")).json()

    assert "I couldn't check every source this time" in sent["reply"]
    assert "on the web" not in sent["reply"]  # it was never searched
    assert sent["reply"].count("Note: ") == 1  # Apollo and the missing web search share one note
    for technical in ("403", "apollo", "enrichment", "API"):
        assert technical not in sent["reply"]
    apollo = sent["technical_errors"][0]
    assert apollo.startswith("enrichment: apollo: HTTP 403 from api.apollo.io/api/v1/mixed_people/api_search")
    assert APOLLO_REFUSAL in apollo
    assert "secret-apollo-key" not in str(sent)
    assert opened["technical_errors"] == sent["technical_errors"]


def test_a_key_in_an_address_is_not_reported():
    request = httpx.Request("GET", "https://api.hunter.io/v2/domain-search?domain=a.com&api_key=k%2F1")
    refused = httpx.HTTPStatusError("x", request=request, response=httpx.Response(401, text="no", request=request))
    leaky = RuntimeError(f"failed for url '{request.url}' twice")

    assert describe_error("hunter", refused) == "hunter: HTTP 401 from api.hunter.io/v2/domain-search: no"
    assert "k%2F1" not in describe_error("hunter", leaky)


def test_a_key_is_hidden_before_a_long_answer_is_cut(monkeypatch):
    monkeypatch.setattr(settings, "apollo_api_key", "secret-apollo-key")
    request = httpx.Request("POST", "https://api.apollo.io/x")
    for filler in range(340, 400):
        response = httpx.Response(403, text="a" * filler + " secret-apollo-key", request=request)
        error = httpx.HTTPStatusError("x", request=request, response=response)
        assert "secr" not in describe_error("apollo", error)


def test_a_service_failure_does_not_push_out_what_the_results_mean():
    errors = ["Place unknown.", "Few for this role.", "No industry.", "enrichment: apollo: HTTP 403"]

    reply = _build_reply_text({"intents": ["discover_companies"], "errors": errors})

    for note in (*errors[:3], "I couldn't check every source this time"):
        assert f"Note: {note}" in reply


def test_a_failed_email_writer_is_not_quoted_to_the_user():
    error = "llm_draft_fallback: gemini: ClientError: 429 RESOURCE_EXHAUSTED"

    assert "429" not in _build_reply_text({"intents": ["draft_email"], "errors": [error]})
    assert technical_errors([error, error]) == [error]


async def test_the_google_card_asks_in_plain_words(drafting, monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "id")
    monkeypatch.setattr(settings, "google_client_secret", "client-secret")
    async with running_api() as api:
        for resume in (None, {"tone": "Casual"}, {"approved": True}):
            body = {"resume": resume} if resume else {"message": "HR for Acme and draft a mail"}
            paused = (await api.post("/chat/reopen-6", json=body)).json()

    [card] = paused["interrupts"]
    assert card["action"] == "google_oauth_required"
    assert card["reason"] == "To save this in your Gmail drafts, allow access to your Google account."
    assert paused["technical_errors"] == [f"google_oauth: {card['technical_reason']}"]


async def test_a_failed_google_sign_in_page_shows_no_technical_text():
    async with running_api() as api:
        page = await api.get("/auth/google/callback", params={"error": "access_denied"})

    shown, _, script = page.text.partition("<script>")
    assert "access_denied" not in shown and "access_denied" in script
