"""Shared AgentState used by the supervisor and all worker subgraphs.

NOTE: thread_id and user_id are NEVER stored inside AgentState.
Pass them externally via config={"configurable": {"thread_id": ..., "user_id": ...}}.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph.message import add_messages

IntentType = Literal[
    "lookup_hr",
    "discover_companies",
    "draft_email",
    "manage_sheet",
    "general",
]


class AgentState(TypedDict, total=False):
    messages: Annotated[list[Any], add_messages]

    # Routing & multi-step chaining
    intents: list[IntentType]
    pending_tasks: list[str]
    current_task: str | None
    next_intent: str | None

    # Extracted entities
    raw_company_name: str | None
    other_company_name: str | None  # full name when the user typed initials
    company_unclear: bool  # the user named a company, but we could not tell which
    normalized_name: str | None
    normalized_domain: str | None
    region: str | None
    role_keywords: list[str]
    tag: str | None
    target_count: int | None

    # Validation
    is_valid: bool
    missing_fields: list[str]

    # Research results & TTL freshness
    db_matches: list[dict[str, Any]]
    db_hit: bool
    is_fresh: bool
    fallback_used: bool
    fallback_results: list[dict[str, Any]]
    staged_candidates: list[dict[str, Any]]

    # Email draft state & context/tone
    email_tone: str | None
    email_context: str | None
    draft_id: str | None
    draft_subject: str | None
    draft_body: str | None
    draft_status: str | None
    recipient_email: str | None
    draft_all: bool
    draft_targets: list[dict[str, Any]]
    staged_drafts: list[dict[str, Any]]
    created_drafts: list[dict[str, Any]]

    # Google Sheet state
    sheet_id: str | None
    sheet_url: str | None
    sheet_status: str | None
    result_filter: str | None

    # Final reply & diagnostics
    final_response: str | None
    errors: list[str]
