"""Email worker subgraph implementing Type 3 (draft_email).

Flow:
  ensure_contact
    ├─ [context/tone missing] -> ask_context_and_tone (interrupt) -> generate_preview
    └─ [context present]      -> generate_preview
  -> approve_preview (interrupt: approve/edit/cancel)
    └─ [approved] -> draft_email_node (OAuth check + Gmail/local save) -> END
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from src.config import ainvoke_llm
from src.db.config import settings
from src.db.repositories.oauth_repo import OAuthTokenRepository
from src.db.repositories.outreach_repo import (
    OutreachRepository,
    normalize_company_name,
    normalize_domain,
)
from src.graphs.result_filters import filter_matches
from src.graphs.state import AgentState
from src.tools.email_draft import create_or_update_draft
from src.tools.google_oauth import (
    GMAIL_SCOPE,
    GoogleAuthRequired,
    GoogleOAuthError,
    GoogleTokenManager,
    ensure_google_access_token_or_interrupt,
)
from src.tools.http_client import describe_error


def _latest_user_text(state: AgentState) -> str:
    for msg in reversed(state.get("messages") or []):
        if getattr(msg, "type", None) == "human":
            return str(getattr(msg, "content", ""))
        if isinstance(msg, dict) and msg.get("role") == "user":
            return str(msg.get("content", ""))
    return ""


def _pick_contact(state: AgentState) -> tuple[str | None, dict[str, Any] | None]:
    explicit = (state.get("recipient_email") or "").strip().lower()
    if explicit and "@" in explicit:
        for m in state.get("db_matches") or []:
            if (m.get("email") or "").strip().lower() == explicit:
                return explicit, m
        return explicit, None

    for source_list in (state.get("db_matches") or [], state.get("fallback_results") or []):
        for m in source_list:
            em = (m.get("email") or "").strip().lower()
            if em and "@" in em:
                return em, m
    return None, None


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("text"):
                parts.append(str(block["text"]))
        return "\n".join(parts)
    return str(content)


def _parse_subject_body(raw: str, fallback_company: str) -> tuple[str, str]:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text, strict=False)
        subj = str(data.get("subject") or "").strip()
        body = str(data.get("body") or "").strip()
        if subj and body:
            return subj, body
    except Exception:
        m_subj = re.search(r'"subject"\s*:\s*"((?:\\.|[^"\\])*)"', text, re.DOTALL)
        m_body = re.search(r'"body"\s*:\s*"(.*)"\s*\}?', text, re.DOTALL)
        if m_subj and m_body:
            subj = m_subj.group(1).replace('\\"', '"').strip()
            body = m_body.group(1).replace("\\n", "\n").replace('\\"', '"').strip().rstrip("}").strip()
            if subj and body:
                return subj, body

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("```")]
    subject = f"Interest in Engineering Opportunities at {fallback_company}"
    body_lines = []
    for ln in lines:
        if ln.lower().startswith("subject:"):
            subject = ln.split(":", 1)[1].strip() or subject
        else:
            body_lines.append(ln)
    body = "\n".join(body_lines).strip() or raw.strip()
    return subject, body


def _fallback_draft(
    company: str,
    contact_name: str | None,
    tone: str | None,
    context: str | None,
    prev_body: str | None,
    instructions: str | None = None,
) -> tuple[str, str]:
    greeting = f"Hi {contact_name}," if contact_name else f"Hi {company} Team,"
    subject = f"Software Engineering Opportunity — {company}"
    role_ctx = f" regarding {context}" if context else " regarding engineering roles"
    low_tone = (tone or "").lower()
    low_instructions = (instructions or "").lower()
    wants_short = any(
        w in low_tone for w in ("short", "concise", "brief", "direct")
    ) or any(w in low_instructions for w in ("short", "concise", "brief", "trim"))
    if (prev_body and wants_short) or wants_short:
        body = (
            f"{greeting}\n\n"
            f"I'm reaching out{role_ctx} at {company}. I build backend and multi-agent AI "
            f"systems with Python, FastAPI, PostgreSQL, and LangGraph, and would welcome a brief chat.\n\n"
            f"Best regards,\nBharat"
        )
        return subject, body
    body = (
        f"{greeting}\n\n"
        f"I hope you're doing well. I'm reaching out{role_ctx} at {company}. "
        f"I have hands-on experience building production backend and multi-agent AI applications "
        f"using Python, FastAPI, PostgreSQL, and LangGraph.\n\n"
        f"If your team has relevant openings or can connect me with the right hiring manager, "
        f"I'd love to share my resume for a quick conversation.\n\n"
        f"Best regards,\nBharat"
    )
    return subject, body


def _tone_hint(text: str | None) -> str | None:
    low = (text or "").lower()
    if not low:
        return None
    if re.search(r"\b(?:formal|professional)\b", low):
        return "Formal / Professional"
    if re.search(r"\b(?:concise|brief|short|shorter|shorten|direct)\b", low):
        return "Concise / Direct"
    if re.search(r"\b(?:casual|friendly|warm)\b", low):
        return "Casual / Friendly"
    return None


async def _draft_content_via_llm(
    *,
    company: str,
    contact_name: str | None,
    contact_title: str | None,
    email: str,
    tone: str,
    context: str | None,
    prev_subject: str | None = None,
    prev_body: str | None = None,
    instructions: str | None = None,
) -> tuple[str, str, str | None]:
    """Generate (subject, body, error_note) for one recipient with LLM + fallback."""
    is_revision = bool(prev_body)
    system_prompt = (
        "You are a concise cold-email assistant for job outreach. "
        "Write a clear, respectful, grounded email without inventing fake achievements, "
        "metrics, or referrals. Respond ONLY with JSON: {\"subject\": \"...\", \"body\": \"...\"}."
    )
    user_prompt = (
        f"Task: {'Revise the existing draft' if is_revision else 'Write a new cold outreach email'}\n"
        f"Tone/Genre: {tone}\n"
        f"Role/Context: {context or (instructions if not is_revision else 'job outreach')}\n"
        f"Company: {company}\n"
        f"Recipient: {contact_name or 'Hiring Team'} ({contact_title or 'HR/Recruiting'}) <{email}>\n"
    )
    if instructions and is_revision:
        user_prompt += f"Revision instructions: {instructions}\n"
    if is_revision:
        user_prompt += f"Existing subject: {prev_subject}\nExisting body:\n{prev_body}\n"

    effective_tone = tone
    if is_revision and instructions:
        effective_tone = _tone_hint(instructions) or tone

    try:
        resp = await ainvoke_llm(
            [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
        )
        if resp is None:
            subject, body = _fallback_draft(
                company, contact_name, effective_tone, context, prev_body, instructions
            )
            return subject, body, None
        subject, body = _parse_subject_body(_content_to_text(resp.content), company)
        return subject, body, None
    except Exception as exc:
        subject, body = _fallback_draft(
            company, contact_name, effective_tone, context, prev_body, instructions
        )
        return subject, body, f"llm_draft_fallback: {describe_error('gemini', exc)}"


def _bulk_targets_from_matches(
    matches: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """Pick one top contact per company with an email, capped at limit."""
    seen_companies: set[Any] = set()
    targets: list[dict[str, Any]] = []
    for m in matches:
        email = (m.get("email") or "").strip().lower()
        if not email or "@" not in email:
            continue
        key = (
            m.get("company_id")
            or (m.get("normalized_name") or "").strip().lower()
            or (m.get("company_name") or email.split("@", 1)[-1]).strip().lower()
        )
        if key in seen_companies:
            continue
        seen_companies.add(key)
        targets.append(
            {
                "recipient_email": email,
                "company_id": m.get("company_id"),
                "company_name": m.get("company_name") or m.get("normalized_name") or "Company",
                "contact_name": m.get("full_name"),
                "title": m.get("title"),
                "email_type": m.get("email_type"),
                "contact_id": m.get("contact_id"),
            }
        )
        if len(targets) >= limit:
            break
    return targets


def build_email_subgraph(
    repo: OutreachRepository,
    oauth_repo: OAuthTokenRepository | None = None,
):
    token_manager = GoogleTokenManager(oauth_repo) if oauth_repo is not None else None

    async def ensure_contact(state: AgentState) -> dict[str, Any]:
        if state.get("draft_all"):
            limit = max(1, int(settings.max_bulk_drafts))
            matches = list(state.get("db_matches") or [])
            if not matches:
                matches = [r for r in (state.get("fallback_results") or []) if r.get("email")]
            result_filter = state.get("result_filter")
            filtered_matches: list[dict[str, Any]] | None = None
            if result_filter and matches:
                filtered = filter_matches(matches, result_filter)
                if not filtered:
                    return {
                        "draft_targets": [],
                        "staged_drafts": [],
                        "recipient_email": None,
                        "draft_status": "missing_recipient",
                        "errors": [
                            *(state.get("errors") or []),
                            f"No previously found contacts match the '{result_filter}' filter to draft emails for.",
                        ],
                    }
                matches = filtered
                filtered_matches = filtered

            targets = _bulk_targets_from_matches(matches, limit)
            if not targets:
                return {
                    "draft_targets": [],
                    "staged_drafts": [],
                    "recipient_email": None,
                    "draft_status": "missing_recipient",
                    "errors": [
                        *(state.get("errors") or []),
                        "No non-suppressed recipient emails available in the previous results.",
                    ],
                }

            blocked = await repo.get_blocked_set(
                [t["recipient_email"] for t in targets]
            )
            if blocked:
                targets = [t for t in targets if t["recipient_email"] not in blocked]
            if not targets:
                return {
                    "draft_targets": [],
                    "staged_drafts": [],
                    "recipient_email": None,
                    "draft_status": "blocked_suppressed",
                    "errors": [
                        *(state.get("errors") or []),
                        "All candidate recipient emails are suppressed, bounced or invalid.",
                    ],
                }

            updates_bulk: dict[str, Any] = {
                "draft_targets": targets,
                "recipient_email": targets[0]["recipient_email"],
                "draft_status": "contact_ready",
            }
            if filtered_matches is not None:
                updates_bulk["db_matches"] = filtered_matches
            return updates_bulk

        email, contact = _pick_contact(state)
        db_matches = list(state.get("db_matches") or [])

        # If no contact in state yet, try resolving from DB via company/domain.
        if not email and (state.get("raw_company_name") or state.get("normalized_domain")):
            rows = await repo.lookup_hr(
                normalized_domain=normalize_domain(state.get("normalized_domain")),
                normalized_name=normalize_company_name(
                    state.get("normalized_name") or state.get("raw_company_name")
                ),
                limit=5,
            )
            if rows:
                db_matches = rows
                for r in rows:
                    if r.get("email"):
                        email = str(r["email"]).strip().lower()
                        contact = r
                        break

        if not email:
            return {
                "recipient_email": None,
                "draft_status": "missing_recipient",
                "errors": [
                    *(state.get("errors") or []),
                    "No non-suppressed recipient email available to draft.",
                ],
            }

        if await repo.is_email_blocked(email):
            return {
                "recipient_email": email,
                "draft_status": "blocked_suppressed",
                "errors": [
                    *(state.get("errors") or []),
                    f"Blocked drafting: {email} is suppressed, bounced or invalid.",
                ],
            }

        company_name = (
            (contact or {}).get("company_name")
            or state.get("raw_company_name")
            or state.get("normalized_name")
            or "your company"
        )
        return {
            "db_matches": db_matches,
            "recipient_email": email,
            "raw_company_name": state.get("raw_company_name") or company_name,
            "draft_status": "contact_ready",
            "draft_targets": [],
        }

    def route_after_ensure_contact(state: AgentState) -> str:
        if state.get("draft_status") in {"missing_recipient", "blocked_suppressed"}:
            return END
        has_context = bool(
            state.get("email_tone")
            or state.get("email_context")
            or state.get("draft_body")
        )
        if not has_context and settings.enable_hitl_approval:
            return "ask_context_and_tone"
        return "generate_preview"

    async def ask_context_and_tone(state: AgentState) -> dict[str, Any]:
        company = state.get("raw_company_name") or "this company"
        recipient = state.get("recipient_email") or ""
        if state.get("draft_all"):
            targets = list(state.get("draft_targets") or [])
            recipients = [t["recipient_email"] for t in targets]
            payload: dict[str, Any] = {
                "action": "ask_email_context",
                "bulk": True,
                "draft_count": len(targets),
                "recipients": recipients,
                "recipient_email": recipient,
                "company_name": company if not targets else f"{len(targets)} companies",
                "suggested_tones": ["Cold Outreach", "Concise / Direct", "Referral Ask", "Internship"],
                "prompt": (
                    f"What tone/genre and role context should I use for the {len(targets)} "
                    f"email drafts ({', '.join(recipients[:3])}{', ...' if len(recipients) > 3 else ''})?"
                ),
            }
        else:
            payload = {
                "action": "ask_email_context",
                "recipient_email": recipient,
                "company_name": company,
                "suggested_tones": ["Cold Outreach", "Concise / Direct", "Referral Ask", "Internship"],
                "prompt": f"What tone/genre and role context should I use for the email to {recipient}?",
            }
        answer = interrupt(payload)
        if isinstance(answer, dict):
            if answer.get("cancelled"):
                return {"draft_status": "rejected_by_user"}
            tone = str(answer.get("tone") or "Cold Outreach").strip()
            context = str(answer.get("context") or "").strip() or None
            return {"email_tone": tone, "email_context": context}

        text = str(answer or "").strip()
        if text.lower() in {"cancel", "stop", "no"}:
            return {"draft_status": "rejected_by_user"}
        return {"email_tone": text or "Cold Outreach", "email_context": text or None}

    def route_after_context(state: AgentState) -> str:
        if state.get("draft_status") == "rejected_by_user":
            return END
        return "generate_preview"

    async def generate_preview(state: AgentState) -> dict[str, Any]:
        user_text = _latest_user_text(state)
        tone = state.get("email_tone") or "Cold Outreach"
        context = state.get("email_context")
        prev_subject = state.get("draft_subject")
        prev_body = state.get("draft_body")
        is_revision = bool(prev_body)

        if state.get("draft_all"):
            targets = list(state.get("draft_targets") or [])
            if not targets:
                return {"draft_status": "missing_recipient", "staged_drafts": []}

            async def draft_one(target: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
                subject, body, err = await _draft_content_via_llm(
                    company=target.get("company_name") or state.get("raw_company_name") or "your team",
                    contact_name=target.get("contact_name"),
                    contact_title=target.get("title"),
                    email=target["recipient_email"],
                    tone=tone,
                    context=context,
                    instructions=user_text,
                )
                return {**target, "subject": subject, "body": body}, err

            results = await asyncio.gather(*(draft_one(t) for t in targets))
            staged: list[dict[str, Any]] = []
            errors = list(state.get("errors") or [])
            for item, err in results:
                staged.append(item)
                if err:
                    errors.append(err)
            return {
                "staged_drafts": staged,
                "draft_subject": staged[0]["subject"],
                "draft_body": staged[0]["body"],
                "draft_status": "preview_ready",
                "errors": errors,
            }

        email, contact = _pick_contact(state)
        company = (
            (contact or {}).get("company_name")
            or state.get("raw_company_name")
            or state.get("normalized_name")
            or "your team"
        )
        contact_name = (contact or {}).get("full_name")
        contact_title = (contact or {}).get("title")

        subject, body, err = await _draft_content_via_llm(
            company=company,
            contact_name=contact_name,
            contact_title=contact_title,
            email=email or "",
            tone=tone,
            context=context,
            prev_subject=prev_subject,
            prev_body=prev_body,
            instructions=user_text,
        )
        updates: dict[str, Any] = {
            "draft_subject": subject,
            "draft_body": body,
            "draft_status": "preview_ready",
        }
        if err:
            updates["errors"] = [*(state.get("errors") or []), err]
        return updates

    async def approve_preview(state: AgentState) -> dict[str, Any]:
        if state.get("draft_all"):
            staged = [dict(d) for d in (state.get("staged_drafts") or [])]
            if not staged:
                return {"draft_status": "missing_recipient", "staged_drafts": []}

            if settings.enable_hitl_approval:
                decision = interrupt(
                    {
                        "action": "save_bulk_email_drafts",
                        "draft_count": len(staged),
                        "recipients": [d["recipient_email"] for d in staged],
                        "drafts": [
                            {
                                "recipient_email": d["recipient_email"],
                                "company_name": d.get("company_name"),
                                "contact_name": d.get("contact_name"),
                                "subject": d.get("subject"),
                                "body": d.get("body"),
                            }
                            for d in staged
                        ],
                        "prompt": f"Approve, edit, or cancel these {len(staged)} email drafts before saving.",
                    }
                )
                approved = True
                if isinstance(decision, dict):
                    approved = bool(decision.get("approved", False))
                    edits = decision.get("drafts")
                    if isinstance(edits, list):
                        by_email = {
                            str(e.get("recipient_email") or "").strip().lower(): e
                            for e in edits
                            if isinstance(e, dict)
                        }
                        for d in staged:
                            edit = by_email.get(d["recipient_email"].lower())
                            if edit:
                                if edit.get("subject"):
                                    d["subject"] = str(edit["subject"])
                                if edit.get("body"):
                                    d["body"] = str(edit["body"])
                elif isinstance(decision, bool):
                    approved = decision
                elif isinstance(decision, str):
                    approved = decision.strip().lower() in {"yes", "y", "approve", "approved", "true", "ok"}

                if not approved:
                    return {
                        "staged_drafts": staged,
                        "draft_status": "rejected_by_user",
                    }

            return {
                "staged_drafts": staged,
                "draft_subject": staged[0].get("subject"),
                "draft_body": staged[0].get("body"),
                "draft_status": "approved",
            }

        to_email = state.get("recipient_email") or ""
        subject = (state.get("draft_subject") or "").strip() or f"Opportunity at {state.get('raw_company_name') or 'Company'}"
        body = (state.get("draft_body") or "").strip()
        existing_id = state.get("draft_id")

        if settings.enable_hitl_approval:
            decision = interrupt(
                {
                    "action": "save_email_draft",
                    "recipient_email": to_email,
                    "subject": subject,
                    "body": body,
                    "existing_draft_id": existing_id,
                    "prompt": "Approve, edit, or cancel this email draft before saving.",
                }
            )
            approved = True
            if isinstance(decision, dict):
                approved = bool(decision.get("approved", False))
                if decision.get("subject"):
                    subject = str(decision["subject"])
                if decision.get("body"):
                    body = str(decision["body"])
            elif isinstance(decision, bool):
                approved = decision
            elif isinstance(decision, str):
                approved = decision.strip().lower() in {"yes", "y", "approve", "approved", "true", "ok"}

            if not approved:
                return {
                    "draft_subject": subject,
                    "draft_body": body,
                    "draft_status": "rejected_by_user",
                }

        return {
            "draft_subject": subject,
            "draft_body": body,
            "draft_status": "approved",
        }

    def route_after_approve(state: AgentState) -> str:
        if state.get("draft_status") == "rejected_by_user":
            return END
        return "draft_email_node"

    async def draft_email_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        user_id = str((config.get("configurable") or {}).get("user_id") or "default")

        if state.get("draft_all"):
            staged = [dict(d) for d in (state.get("staged_drafts") or [])]
            errors = list(state.get("errors") or [])
            if not staged:
                return {"draft_status": "missing_recipient", "created_drafts": []}
            blocked = await repo.get_blocked_set(
                [d["recipient_email"] for d in staged]
            )
            if blocked:
                skipped = [d for d in staged if d["recipient_email"].lower() in blocked]
                staged = [d for d in staged if d["recipient_email"].lower() not in blocked]
                for d in skipped:
                    errors.append(f"Skipped suppressed, bounced or invalid recipient: {d['recipient_email']}")
            if not staged:
                return {
                    "draft_status": "blocked_suppressed",
                    "created_drafts": [],
                    "errors": errors,
                }

            access_token, oauth_note = await ensure_google_access_token_or_interrupt(
                token_manager,
                user_id=user_id,
                required_scopes=[GMAIL_SCOPE],
                scope_preset="gmail",
                allow_local_fallback=True,
            )
            if not access_token and token_manager is not None and oauth_note is None:
                try:
                    access_token = await token_manager.get_access_token(
                        user_id=user_id, required_scopes=[GMAIL_SCOPE]
                    )
                except (GoogleAuthRequired, GoogleOAuthError) as exc:
                    oauth_note = str(exc)
            if oauth_note:
                errors.append(f"google_oauth: {oauth_note}")

            semaphore = asyncio.Semaphore(5)

            async def save_one(d: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
                async with semaphore:
                    res = await create_or_update_draft(
                        to_email=d["recipient_email"],
                        subject=d.get("subject") or "",
                        body=d.get("body") or "",
                        existing_draft_id=None,
                        access_token=access_token,
                    )
                    return d, res

            pairs = await asyncio.gather(*(save_one(d) for d in staged))
            created: list[dict[str, Any]] = []
            providers: set[str] = set()
            for d, res in pairs:
                provider = res.get("provider")
                if res.get("ok"):
                    if provider:
                        providers.add(str(provider))
                    created.append(
                        {
                            "recipient_email": d["recipient_email"],
                            "company_name": d.get("company_name"),
                            "contact_name": d.get("contact_name"),
                            "subject": d.get("subject"),
                            "body": d.get("body"),
                            "draft_id": res.get("draft_id"),
                            "provider": provider,
                            "status": f"saved_{provider}",
                        }
                    )
                else:
                    created.append(
                        {
                            "recipient_email": d["recipient_email"],
                            "company_name": d.get("company_name"),
                            "contact_name": d.get("contact_name"),
                            "subject": d.get("subject"),
                            "body": d.get("body"),
                            "draft_id": None,
                            "provider": provider,
                            "status": "save_failed",
                        }
                    )
                    errors.append(f"email_draft ({d['recipient_email']}): {res.get('error')}")

            saved_count = sum(1 for c in created if c.get("draft_id"))
            if saved_count == 0:
                status = "save_failed"
            elif saved_count < len(created):
                status = "saved_partial"
            else:
                provider_label = next(iter(providers)) if len(providers) == 1 else "multi_provider"
                status = f"saved_{provider_label}"
            first_saved = next((c for c in created if c.get("draft_id")), None)
            return {
                "created_drafts": created,
                "staged_drafts": staged,
                "draft_id": first_saved["draft_id"] if first_saved else state.get("draft_id"),
                "draft_subject": first_saved["subject"] if first_saved else state.get("draft_subject"),
                "draft_body": first_saved["body"] if first_saved else state.get("draft_body"),
                "draft_status": status,
                "errors": errors,
            }

        to_email = state.get("recipient_email") or ""
        subject = state.get("draft_subject") or ""
        body = state.get("draft_body") or ""
        existing_id = state.get("draft_id")

        if await repo.is_email_blocked(to_email):
            return {
                "recipient_email": to_email,
                "draft_subject": subject,
                "draft_body": body,
                "draft_status": "blocked_suppressed",
                "errors": [
                    *(state.get("errors") or []),
                    f"Blocked saving draft: {to_email} is suppressed, bounced or invalid.",
                ],
            }

        access_token, oauth_note = await ensure_google_access_token_or_interrupt(
            token_manager,
            user_id=user_id,
            required_scopes=[GMAIL_SCOPE],
            scope_preset="gmail",
            allow_local_fallback=True,
        )

        # Re-read token cleanly if OAuth completed during interrupt.
        if not access_token and token_manager is not None and oauth_note is None:
            try:
                access_token = await token_manager.get_access_token(
                    user_id=user_id, required_scopes=[GMAIL_SCOPE]
                )
            except (GoogleAuthRequired, GoogleOAuthError) as exc:
                oauth_note = str(exc)

        result = await create_or_update_draft(
            to_email=to_email,
            subject=subject,
            body=body,
            existing_draft_id=existing_id,
            access_token=access_token,
        )
        errors = list(state.get("errors") or [])
        if oauth_note:
            errors.append(f"google_oauth: {oauth_note}")
        if result.get("ok"):
            return {
                "draft_id": result.get("draft_id"),
                "draft_subject": subject,
                "draft_body": body,
                "draft_status": f"saved_{result.get('provider')}",
                "errors": errors,
            }
        return {
            "draft_subject": subject,
            "draft_body": body,
            "draft_status": "save_failed",
            "errors": [*errors, f"email_draft: {result.get('error')}"],
        }

    builder = StateGraph(AgentState)
    builder.add_node("ensure_contact", ensure_contact)
    builder.add_node("ask_context_and_tone", ask_context_and_tone)
    builder.add_node("generate_preview", generate_preview)
    builder.add_node("approve_preview", approve_preview)
    builder.add_node("draft_email_node", draft_email_node)

    builder.set_entry_point("ensure_contact")
    builder.add_conditional_edges(
        "ensure_contact",
        route_after_ensure_contact,
        {
            "ask_context_and_tone": "ask_context_and_tone",
            "generate_preview": "generate_preview",
            END: END,
        },
    )
    builder.add_conditional_edges(
        "ask_context_and_tone",
        route_after_context,
        {"generate_preview": "generate_preview", END: END},
    )
    builder.add_edge("generate_preview", "approve_preview")
    builder.add_conditional_edges(
        "approve_preview",
        route_after_approve,
        {"draft_email_node": "draft_email_node", END: END},
    )
    builder.add_edge("draft_email_node", END)

    return builder.compile()
