"""Google Sheet worker subgraph implementing Type 4 (manage_sheet).

Flow:
  resolve_sheet_target -> gather_hr_rows (state -> db_lookup) -> sheets_sync_node (dedupe/upsert by key) -> END
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from src.db.config import settings
from src.db.repositories.oauth_repo import OAuthTokenRepository
from src.db.repositories.outreach_repo import (
    OutreachRepository,
    normalize_company_name,
    normalize_domain,
)
from src.graphs.result_filters import filter_matches
from src.graphs.state import AgentState
from src.tools.google_oauth import (
    SHEETS_SCOPE,
    GoogleAuthRequired,
    GoogleOAuthError,
    GoogleTokenManager,
    ensure_google_access_token_or_interrupt,
)
from src.tools.google_sheets import create_or_append_sheet


def _format_rows(matches: list[dict[str, Any]], state: AgentState) -> list[list[Any]]:
    draft_status = state.get("draft_status") or ""
    draft_id = state.get("draft_id") or ""
    draft_email = (state.get("recipient_email") or "").strip().lower()
    created_by_email = {
        (d.get("recipient_email") or "").strip().lower(): d
        for d in (state.get("created_drafts") or [])
        if d.get("draft_id") and d.get("recipient_email")
    }

    rows: list[list[Any]] = []
    for m in matches:
        email = (m.get("email") or "").strip()
        is_draft_row = bool(draft_email and email.lower() == draft_email)
        row_status = draft_status if is_draft_row else ""
        row_draft_id = draft_id if is_draft_row else ""
        created = created_by_email.get(email.lower())
        if created:
            row_status = created.get("status") or "saved"
            row_draft_id = created.get("draft_id") or ""
        rows.append(
            [
                m.get("company_name") or state.get("raw_company_name") or "",
                m.get("normalized_domain") or state.get("normalized_domain") or "",
                m.get("full_name") or "",
                m.get("title") or "",
                email,
                m.get("email_type") or "",
                m.get("source") or "",
                m.get("confidence") if m.get("confidence") is not None else "",
                row_status,
                row_draft_id,
            ]
        )
    return rows


def build_sheet_subgraph(
    repo: OutreachRepository | None = None,
    oauth_repo: OAuthTokenRepository | None = None,
):
    token_manager = GoogleTokenManager(oauth_repo) if oauth_repo is not None else None

    async def resolve_sheet_target(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        target_id = state.get("sheet_id") or settings.google_sheets_default_id or None
        user_id = str((config.get("configurable") or {}).get("user_id") or "default")

        access_token, oauth_note = await ensure_google_access_token_or_interrupt(
            token_manager,
            user_id=user_id,
            required_scopes=[SHEETS_SCOPE],
            scope_preset="sheets",
            allow_local_fallback=False,
        )
        if not access_token and oauth_note:
            return {
                "sheet_id": target_id,
                "sheet_status": "auth_required",
                "errors": [*(state.get("errors") or []), f"google_oauth: {oauth_note}"],
            }
        return {"sheet_id": target_id, "sheet_status": "target_resolved"}

    def route_after_target(state: AgentState) -> str:
        if state.get("sheet_status") == "auth_required":
            return END
        return "gather_hr_rows"

    async def gather_hr_rows(state: AgentState) -> dict[str, Any]:
        matches = list(state.get("db_matches") or [])
        if not matches:
            matches = [r for r in (state.get("fallback_results") or []) if r.get("email")]

        # State -> db_lookup fallback when manage_sheet is invoked directly on a fresh turn.
        if not matches and repo is not None:
            if state.get("raw_company_name") or state.get("normalized_domain"):
                matches = await repo.lookup_hr(
                    normalized_domain=normalize_domain(state.get("normalized_domain")),
                    normalized_name=normalize_company_name(
                        state.get("normalized_name") or state.get("raw_company_name")
                    ),
                    limit=10,
                )
            elif state.get("region") or state.get("tag") or state.get("role_keywords"):
                matches = await repo.discover_by_region(
                    region=state.get("region"),
                    tag=state.get("tag"),
                    role_keywords=state.get("role_keywords"),
                    limit_companies=15,
                    limit_contacts_per_company=3,
                )

        # Results can be from an earlier turn, and a contact may have been blocked since then.
        if repo is not None:
            matches = await repo.without_blocked(matches)

        if not matches and not state.get("sheet_id"):
            if state.get("result_filter"):
                return {
                    "sheet_status": "no_rows",
                    "errors": [
                        *(state.get("errors") or []),
                        f"No contacts match the '{state.get('result_filter')}' filter; Google Sheet was not modified.",
                    ],
                }
            return {
                "sheet_status": "no_rows",
                "errors": [
                    *(state.get("errors") or []),
                    "No contact rows available to write to Google Sheet.",
                ],
            }

        result_filter = state.get("result_filter")
        if result_filter and matches:
            filtered = filter_matches(matches, result_filter)
            if not filtered:
                return {
                    "sheet_status": "no_rows",
                    "errors": [
                        *(state.get("errors") or []),
                        f"No contacts match the '{result_filter}' filter; Google Sheet was not modified.",
                    ],
                }
            matches = filtered

        return {"db_matches": matches}

    def route_after_gather(state: AgentState) -> str:
        if state.get("sheet_status") == "no_rows":
            return END
        return "sheets_sync_node"

    async def sheets_sync_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        matches = list(state.get("db_matches") or [])
        rows = _format_rows(matches, state)
        target_id = state.get("sheet_id")
        user_id = str((config.get("configurable") or {}).get("user_id") or "default")

        if settings.enable_hitl_approval:
            decision = interrupt(
                {
                    "action": "manage_google_sheet",
                    "existing_sheet_id": target_id,
                    "row_count": len(rows),
                    "preview_rows": rows[:5],
                    "prompt": "Approve syncing (dedupe/upsert) rows to Google Sheet?",
                }
            )
            approved = (
                bool(decision.get("approved", False))
                if isinstance(decision, dict)
                else (
                    decision
                    if isinstance(decision, bool)
                    else str(decision).strip().lower() in {"yes", "y", "approve", "approved", "true", "ok"}
                )
            )
            if not approved:
                return {"sheet_status": "rejected_by_user"}
            # Someone may have been suppressed while the approval was waiting.
            if repo is not None:
                rows = _format_rows(await repo.without_blocked(matches), state)

        access_token: str | None = None
        if token_manager is not None:
            try:
                access_token = await token_manager.get_access_token(
                    user_id=user_id, required_scopes=[SHEETS_SCOPE]
                )
            except (GoogleAuthRequired, GoogleOAuthError) as exc:
                return {
                    "sheet_status": "auth_required",
                    "errors": [*(state.get("errors") or []), f"google_oauth: {exc}"],
                }

        result = await create_or_append_sheet(
            rows=rows,
            sheet_id=target_id,
            access_token=access_token,
        )
        if result.get("ok"):
            added = result.get("rows_written", 0)
            updated = result.get("rows_updated", 0)
            return {
                "sheet_id": result.get("sheet_id"),
                "sheet_url": result.get("sheet_url"),
                "sheet_status": f"synced_added_{added}_updated_{updated}",
            }
        return {
            "sheet_id": result.get("sheet_id"),
            "sheet_url": result.get("sheet_url"),
            "sheet_status": "failed",
            "errors": [*(state.get("errors") or []), f"google_sheets: {result.get('error')}"],
        }

    builder = StateGraph(AgentState)
    builder.add_node("resolve_sheet_target", resolve_sheet_target)
    builder.add_node("gather_hr_rows", gather_hr_rows)
    builder.add_node("sheets_sync_node", sheets_sync_node)

    builder.set_entry_point("resolve_sheet_target")
    builder.add_conditional_edges(
        "resolve_sheet_target",
        route_after_target,
        {"gather_hr_rows": "gather_hr_rows", END: END},
    )
    builder.add_conditional_edges(
        "gather_hr_rows",
        route_after_gather,
        {"sheets_sync_node": "sheets_sync_node", END: END},
    )
    builder.add_edge("sheets_sync_node", END)
    return builder.compile()
