"""Live end-to-end verification for the job_hant multi-agent API.

Runs the real FastAPI lifespan + LangGraph graph + PostgreSQL (job_hunt) and
checks:
  1. GET /health/db
  2. Single-intent HR lookup + suppressed_emails filtering
  3. Compound multi-agent turn (lookup_hr -> draft_email) with HITL interrupt/resume
  4. Checkpointed follow-up revision on the same thread_id (after a restart)
  5. General/off-topic handling and missing-field validation
  6. Region and YC discovery via discover_by_region

Usage:
  .venv\\Scripts\\python.exe scripts\\smoke_test.py
"""

from __future__ import annotations

import asyncio
import os
import secrets
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The script signs in as its own user, with a token that lasts for this run only.
SMOKE_USER = "smoke_test_user"
SMOKE_TOKEN = secrets.token_urlsafe(32)
os.environ["API_TOKENS"] = f"{SMOKE_USER}:{SMOKE_TOKEN}"

import httpx  # noqa: E402
import psycopg  # noqa: E402

from src.api.security import thread_key  # noqa: E402
from src.db.config import settings  # noqa: E402
from src.db.repositories.outreach_repo import normalize_region  # noqa: E402
from src.graphs.result_filters import detect_result_filter, filter_matches  # noqa: E402
from src.graphs.supervisor import (  # noqa: E402
    _normalize_user_text,
    _rule_based_classify,
)
from src.loop import selector_loop_factory  # noqa: E402
from src.main import app  # noqa: E402
from src.tools.google_oauth import (  # noqa: E402
    build_authorization_url,
    verify_state,
)

SUPPRESSED_TEST_EMAIL = "careers@stripe.com"


def check(condition: bool, message: str, details: Any = None) -> None:
    if not condition:
        raise AssertionError(f"FAILED: {message}" + (f" | {details!r}" if details is not None else ""))
    print(f"  PASS: {message}")


async def resume_approval(client: Any, thread_id: str) -> dict[str, Any]:
    """Approve the draft; if OAuth is configured for an unlinked user, fall back to a local draft."""
    r = await client.post(
        f"/chat/{thread_id}",
        json={"resume": {"approved": True}, "user_id": SMOKE_USER},
    )
    check(r.status_code == 200, "resume (approved) status 200", r.text)
    data = r.json()
    if data.get("status") == "interrupted":
        oauth_intr = data["interrupts"][0]
        check(
            oauth_intr.get("action") == "google_oauth_required",
            "OAuth consent interrupt raised for unlinked user",
            oauth_intr,
        )
        r = await client.post(
            f"/chat/{thread_id}",
            json={"resume": {"fallback_local": True}, "user_id": SMOKE_USER},
        )
        check(r.status_code == 200, "resume (local fallback) status 200", r.text)
        data = r.json()
    return data


async def resume_bulk_approval(client: Any, thread_id: str) -> dict[str, Any]:
    """Approve a bulk draft save; fall back to local drafts for the unlinked smoke user."""
    r = await client.post(
        f"/chat/{thread_id}",
        json={"resume": {"approved": True}, "user_id": SMOKE_USER},
    )
    check(r.status_code == 200, "resume (bulk approved) status 200", r.text)
    data = r.json()
    if data.get("status") == "interrupted":
        oauth_intr = data["interrupts"][0]
        check(
            oauth_intr.get("action") == "google_oauth_required",
            "bulk OAuth consent interrupt raised for unlinked user",
            oauth_intr,
        )
        r = await client.post(
            f"/chat/{thread_id}",
            json={"resume": {"fallback_local": True}, "user_id": SMOKE_USER},
        )
        check(r.status_code == 200, "resume (bulk local fallback) status 200", r.text)
        data = r.json()
    return data


@asynccontextmanager
async def lifespan_app():
    """Enter the FastAPI app lifespan exactly as uvicorn would."""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://smoke-test",
            timeout=120.0,
            headers={"Authorization": f"Bearer {SMOKE_TOKEN}"},
        ) as client:
            yield client


async def cleanup_db(thread_ids: list[str]) -> None:
    async with await psycopg.AsyncConnection.connect(
        settings.database_url, autocommit=True
    ) as conn:
        await conn.execute(
            "DELETE FROM suppressed_emails WHERE LOWER(email) = %s AND source_file = %s",
            (SUPPRESSED_TEST_EMAIL.lower(), "smoke_test"),
        )
        if thread_ids:
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                await conn.execute(
                    f"DELETE FROM {settings.db_checkpoint_schema}.{table} WHERE thread_id = ANY(%s)",
                    ([thread_key(SMOKE_USER, t) for t in thread_ids],),
                )


async def main() -> None:
    run_id = uuid.uuid4().hex[:8]
    thread_compound = f"smoke-compound-{run_id}"
    thread_lookup = f"smoke-lookup-{run_id}"
    thread_general = f"smoke-general-{run_id}"
    thread_validation = f"smoke-validation-{run_id}"
    thread_discover = f"smoke-discover-{run_id}"
    thread_yc = f"smoke-yc-{run_id}"
    thread_typo_discover = f"smoke-typo-discover-{run_id}"
    thread_bulk_draft = f"smoke-bulk-draft-{run_id}"
    thread_reference_draft = f"smoke-reference-draft-{run_id}"
    thread_sysmind = f"smoke-sysmind-{run_id}"
    all_threads = [
        thread_compound,
        thread_lookup,
        thread_general,
        thread_validation,
        thread_discover,
        thread_yc,
        thread_typo_discover,
        thread_bulk_draft,
        thread_reference_draft,
        thread_sysmind,
    ]

    # ---------------- Deterministic helper checks (no network) ----------------
    print("\n[Helper 0] Rule guards, typo normalization, result filters")
    r = _rule_based_classify("find all the companies hr in new delhi")
    check(r["intents"] == ["discover_companies"], "plural companies HR query routes to discover", r["intents"])
    check(r["region"] == "delhi ncr", "region normalized to delhi ncr", r["region"])
    typo_msg = "find all the compainies hr infromation located in new delhi and gurugurom and nodia"
    check("companies" in _normalize_user_text(typo_msg), "typo normalization fixes compainies", _normalize_user_text(typo_msg))
    r = _rule_based_classify(typo_msg)
    check(r["intents"] == ["discover_companies"], "typo-heavy plural query routes to discover", r["intents"])
    check(
        normalize_region("gurugurom") == "delhi ncr" and normalize_region("nodia") == "delhi ncr",
        "region typo variants normalize to delhi ncr",
    )
    r = _rule_based_classify("draft emails for all")
    check(r["intents"] == ["draft_email"] and r["draft_all"] is True, "plural 'draft emails for all' is bulk draft", r)
    ref_msg = "i said draft the email for all the finds you did"
    r = _rule_based_classify(ref_msg)
    check(r["intents"] == ["draft_email"] and r["draft_all"] is True, "reference phrase -> bulk draft_email", r)
    check(r["raw_company_name"] is None, "reference phrase never becomes a company name", r["raw_company_name"])
    filter_msg = "find out the ones that is tech based and adde them in google sheet"
    check(detect_result_filter(filter_msg) == "tech", "detect 'tech based' result filter")
    r = _rule_based_classify(filter_msg)
    check(
        r["intents"] == ["manage_sheet"] and r["result_filter"] == "tech" and r["raw_company_name"] is None,
        "tech filter + sheet message has no bogus lookup/company",
        r,
    )
    sample_rows = [
        {"company_name": "Successive Technologies", "category": "Cloud Dev"},
        {"company_name": "Algoworks", "category": "Salesforce/Web"},
        {"company_name": "Quytech", "category": "Blockchain/AI"},
        {"company_name": "Some Staffing", "category": "Staffing/Recruitment"},
    ]
    filtered = filter_matches(sample_rows, "tech")
    check(
        [r["company_name"] for r in filtered] == ["Successive Technologies", "Algoworks", "Quytech"],
        "tech filter keeps tech rows and drops non-tech row",
        [r["company_name"] for r in filtered],
    )

    draft_id_after_turn1 = None
    body_after_turn1 = None

    try:
        # ---------------- Phase 1: fresh app instance ----------------
        print("\n[Phase 1] Fresh app lifespan")
        async with lifespan_app() as client:
            r = await client.get("/health/db")
            check(r.status_code == 200 and r.json().get("status") == "ok", "GET /health/db", r.text)

            # --- 0. Google OAuth endpoints (no real Google account required) ---
            print("\n[Test 0] Google OAuth consent endpoints")
            r = await client.get("/auth/google/status")
            check(r.status_code == 200 and "connected" in r.json(), "GET /auth/google/status", r.text)
            r = await client.get("/auth/google/start", follow_redirects=False)
            check(r.status_code in (307, 503), "GET /auth/google/start returns redirect or config error", r.status_code)
            if r.status_code == 307:
                check("accounts.google.com" in r.headers.get("location", ""), "consent URL points at Google")
            r = await client.get(
                "/auth/google/callback?code=fake&state=tampered",
                follow_redirects=False,
            )
            check(r.status_code == 400, "callback rejects an invalid state", r.status_code)

            original_id = settings.google_client_id
            original_secret = settings.google_client_secret
            try:
                settings.google_client_id = original_id or "smoke-test-client-id"
                settings.google_client_secret = original_secret or "smoke-test-client-secret"
                url = build_authorization_url(user_id="smoke-user", scope_preset="gmail")
                state_value = parse_qs(urlparse(url).query).get("state", [""])[0]
                valid_state, parsed_uid = verify_state(state_value)
                check(valid_state and parsed_uid == "smoke-user", "OAuth state HMAC verifies with user_id", (valid_state, parsed_uid))
                tampered_state, _ = verify_state(state_value + "x")
                check(not tampered_state, "tampered OAuth state rejected")
            finally:
                settings.google_client_id = original_id
                settings.google_client_secret = original_secret

            # Direct DB check: stricter pg_trgm must not return unrelated companies for Sysmind Tech.
            repo = getattr(app.state, "outreach_repo", None)
            check(repo is not None, "outreach repository initialized")
            fuzzy_rows = await repo.lookup_hr(normalized_name="sysmind tech", limit=10)
            check(
                not fuzzy_rows,
                "stricter pg_trgm fuzzy lookup rejects SaHind Tech / SRM Tech for Sysmind Tech",
                [r.get("company_name") for r in fuzzy_rows] if fuzzy_rows else [],
            )

            # --- 1. Single-intent lookup + suppression filtering ---
            print("\n[Test 1] Single-intent HR lookup + suppression filtering")
            r = await client.post(
                f"/chat/{thread_lookup}",
                json={"message": "Find HR for Stripe"},
            )
            check(r.status_code == 200, "lookup status 200", r.text)
            data = r.json()
            check(data["status"] == "completed", "lookup completes without interrupt", data)
            check("lookup_hr" in data["intents"], "intent is lookup_hr", data["intents"])
            check(len(data["matches"]) > 0, "lookup returns matches", data.get("matches"))
            emails = [str(m.get("email", "")).lower() for m in data["matches"]]
            check(SUPPRESSED_TEST_EMAIL in emails, "baseline lookup includes careers@stripe.com", emails)
            check("I found" in (data.get("reply") or ""), "reply lists what was found")

            # Suppress that email through the API and re-run lookup on a new thread.
            r = await client.post(
                "/suppressions",
                json={
                    "email": SUPPRESSED_TEST_EMAIL,
                    "reason": "smoke_test_suppression",
                    "source_file": "smoke_test",
                },
            )
            check(r.status_code == 200 and r.json().get("status") == "suppressed", "POST /suppressions", r.text)

            thread_lookup2 = f"smoke-lookup-suppressed-{run_id}"
            all_threads.append(thread_lookup2)
            r = await client.post(
                f"/chat/{thread_lookup2}",
                json={"message": "Find HR for Stripe"},
            )
            data = r.json()
            emails = [str(m.get("email", "")).lower() for m in data["matches"]]
            check(len(emails) > 0, "suppressed lookup still returns other matches", emails)
            check(SUPPRESSED_TEST_EMAIL not in emails, "suppressed email is excluded from matches", emails)

            # --- 2. Compound multi-agent turn ---
            print("\n[Test 2] Compound multi-agent turn (lookup_hr + draft_email)")
            r = await client.post(
                f"/chat/{thread_compound}",
                json={"message": "Find HR for Stripe and draft a cold email", "user_id": SMOKE_USER},
            )
            check(r.status_code == 200, "compound status 200", r.text)
            data = r.json()
            check(data["status"] == "interrupted", "compound turn pauses for HITL approval", data)
            check("lookup_hr" in data["intents"] and "draft_email" in data["intents"], "both intents detected", data["intents"])
            check(len(data["matches"]) > 0, "research produced matches before drafting", data.get("matches"))
            check(len(data["interrupts"]) == 1, "one interrupt payload returned", data["interrupts"])
            intr = data["interrupts"][0]
            check(intr.get("action") == "ask_email_context", "first interrupt asks for email context/tone", intr)
            check(bool(intr.get("recipient_email")) and "@" in intr["recipient_email"], "recipient email present before context prompt", intr)
            check(
                intr["recipient_email"].lower() != SUPPRESSED_TEST_EMAIL,
                "draft recipient is not the suppressed email",
                intr["recipient_email"],
            )

            r = await client.post(
                f"/chat/{thread_compound}",
                json={"resume": {"tone": "Cold Outreach", "context": "backend engineering role"}, "user_id": SMOKE_USER},
            )
            check(r.status_code == 200, "resume (context) status 200", r.text)
            data = r.json()
            check(data["status"] == "interrupted", "draft preview pauses for approval", data)
            check(len(data["interrupts"]) == 1, "one draft preview interrupt returned", data["interrupts"])
            intr = data["interrupts"][0]
            check(intr.get("action") == "save_email_draft", "interrupt action is save_email_draft", intr)
            check(bool(intr.get("recipient_email")) and "@" in intr["recipient_email"], "recipient email present", intr)
            check(bool(intr.get("subject")) and bool(intr.get("body")), "subject and body drafted", intr)
            check(
                intr["recipient_email"].lower() != SUPPRESSED_TEST_EMAIL,
                "draft recipient is not the suppressed email",
                intr["recipient_email"],
            )
            body_after_turn1 = intr["body"]

            data = await resume_approval(client, thread_compound)
            check(data["status"] == "completed", "resume completes the turn", data)
            check(data["draft_id"] is not None, "draft_id returned after save", data)
            draft_id_after_turn1 = data["draft_id"]
            check((data.get("reply") or "").find("Subject:") != -1, "reply includes the saved draft")

        # Clean suppression before Phase 2.
        async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
            await conn.execute(
                "DELETE FROM suppressed_emails WHERE LOWER(email) = %s AND source_file = %s",
                (SUPPRESSED_TEST_EMAIL.lower(), "smoke_test"),
            )

        # ---------------- Phase 2: brand-new app instance (checkpoint persistence) ----------------
        print("\n[Phase 2] New app lifespan (PostgreSQL checkpointer reload)")
        async with lifespan_app() as client:
            # --- 3. Follow-up revision on the same thread_id ---
            print("\n[Test 3] Checkpointed follow-up revision on same thread_id")
            r = await client.post(
                f"/chat/{thread_compound}",
                json={"message": "Make it shorter and more formal.", "user_id": SMOKE_USER},
            )
            check(r.status_code == 200, "follow-up status 200", r.text)
            data = r.json()
            check(data["status"] == "interrupted", "follow-up pauses for HITL approval", data)
            check(data["intents"] == ["draft_email"], "follow-up classified as draft_email revision", data["intents"])
            intr2 = data["interrupts"][0]
            check(intr2.get("action") == "save_email_draft", "revision interrupt action", intr2)
            check(intr2.get("existing_draft_id") == draft_id_after_turn1, "revision targets existing draft", intr2)
            check(intr2.get("body") != body_after_turn1, "revised body differs from original", {"old": body_after_turn1, "new": intr2.get("body")})
            check(intr2.get("recipient_email") not in (None, ""), "revision keeps recipient from checkpoint", intr2)

            data = await resume_approval(client, thread_compound)
            check(data["status"] == "completed", "revision resume completes", data)
            check(data["draft_id"] == draft_id_after_turn1, "revision updated the same draft_id", data["draft_id"])
            check("Subject:" in (data.get("reply") or ""), "reply includes revised draft")

            # --- 4. General / off-topic and missing-field validation ---
            print("\n[Test 4] General/off-topic + missing-field validation")
            r = await client.post(
                f"/chat/{thread_general}",
                json={"message": "What is the weather in Paris?"},
            )
            data = r.json()
            check(data["status"] == "completed", "off-topic completes", data)
            check(data["intents"] == ["general"], "off-topic classified as general", data["intents"])
            check("job-hunting assistant" in (data.get("reply") or ""), "general reply lists capabilities")

            r = await client.post(
                f"/chat/{thread_validation}",
                json={"message": "Find HR for"},
            )
            data = r.json()
            check(data["status"] == "completed", "missing-field completes", data)
            check("company_name or domain" in (data.get("reply") or ""), "missing company asks for company_name or domain", data.get("reply"))

            thread_validation2 = f"smoke-validation-draft-{run_id}"
            all_threads.append(thread_validation2)
            r = await client.post(
                f"/chat/{thread_validation2}",
                json={"message": "Draft a cold email"},
            )
            data = r.json()
            check("recipient_email or company_name" in (data.get("reply") or ""), "missing draft target asks for recipient_email or company_name", data.get("reply"))

            # --- 5. Discovery ---
            print("\n[Test 5] Region + role discovery")
            r = await client.post(
                f"/chat/{thread_discover}",
                json={"message": "Show companies in Delhi NCR hiring for software roles"},
            )
            check(r.status_code == 200, "discovery status 200", r.text)
            data = r.json()
            check(data["status"] == "completed", "discovery completes", data)
            check(data["intents"] == ["discover_companies"], "intent is discover_companies", data["intents"])
            check(len(data["matches"]) > 0, "Delhi NCR software discovery returns rows", data.get("matches"))
            regions = {(m.get("region") or "").lower() for m in data["matches"]}
            check("delhi ncr" in regions, "discovery rows are in delhi ncr", regions)

            print("\n[Test 6] YC + role discovery")
            r = await client.post(
                f"/chat/{thread_yc}",
                json={"message": "List YC startups hiring for backend roles"},
            )
            data = r.json()
            check(data["status"] == "completed", "YC discovery completes", data)
            check(data["intents"] == ["discover_companies"], "YC discovery intent is discover_companies", data["intents"])
            check(len(data["matches"]) > 0, "YC backend discovery returns rows", data.get("matches"))
            tags_seen = [set((m.get("tags") or [])) for m in data["matches"]]
            check(any("yc" in t for t in tags_seen), "YC discovery rows are tagged yc", tags_seen[:3])

            # --- 7. Typo-heavy bulk discovery phrasing ---
            print("\n[Test 7] Typo-heavy plural discovery query")
            r = await client.post(
                f"/chat/{thread_typo_discover}",
                json={"message": typo_msg},
            )
            check(r.status_code == 200, "typo discovery status 200", r.text)
            data = r.json()
            check(data["status"] == "completed", "typo discovery completes", data)
            check(
                data["intents"] == ["discover_companies"],
                "typo-heavy query classified as discover_companies",
                data["intents"],
            )
            check(len(data["matches"]) > 0, "typo discovery returns rows", data.get("matches"))
            typo_regions = {(m.get("region") or "").lower() for m in data["matches"]}
            check("delhi ncr" in typo_regions, "typo discovery rows are in delhi ncr", typo_regions)

            # --- 8. Bulk drafting for all previously found (tech-filtered) contacts ---
            print("\n[Test 8] Bulk email drafting (tech filter + context + approval + OAuth fallback)")
            r = await client.post(
                f"/chat/{thread_bulk_draft}",
                json={
                    "message": "Show top 3 companies in Delhi NCR hiring for software roles",
                    "user_id": SMOKE_USER,
                },
            )
            check(r.status_code == 200, "bulk seed discovery status 200", r.text)
            seed_data = r.json()
            check(
                seed_data["status"] == "completed"
                and seed_data["intents"] == ["discover_companies"]
                and len(seed_data["matches"]) > 0,
                "bulk thread seeded with discovered matches",
                seed_data.get("intents"),
            )
            expected_targets: list[str] = []
            seen_companies: set[Any] = set()
            for m in filter_matches(seed_data["matches"], "tech"):
                em = (m.get("email") or "").strip().lower()
                if not em or "@" not in em:
                    continue
                key = m.get("company_id") or m.get("company_name")
                if key in seen_companies:
                    continue
                seen_companies.add(key)
                expected_targets.append(em)
                if len(expected_targets) >= settings.max_bulk_drafts:
                    break

            r = await client.post(
                f"/chat/{thread_bulk_draft}",
                json={"message": "draft emails for all the tech based ones", "user_id": SMOKE_USER},
            )
            check(r.status_code == 200, "bulk draft turn status 200", r.text)
            data = r.json()
            check(data["status"] == "interrupted", "bulk draft pauses for tone/context", data)
            check(
                data["intents"] == ["draft_email"],
                "bulk draft classified only as draft_email (no lookup)",
                data["intents"],
            )
            intr = data["interrupts"][0]
            check(
                intr.get("action") == "ask_email_context" and intr.get("bulk") is True,
                "bulk first interrupt asks context/tone once with bulk flag",
                intr,
            )
            bulk_count = int(intr.get("draft_count") or 0)
            check(
                0 < bulk_count <= settings.max_bulk_drafts
                and len(intr.get("recipients") or []) == bulk_count,
                "bulk interrupt reports one target per company within cap",
                intr,
            )
            check(
                intr.get("recipients") == expected_targets,
                "bulk targets are one top contact per tech-filtered company (non-tech row excluded)",
                {"expected": expected_targets, "actual": intr.get("recipients")},
            )

            r = await client.post(
                f"/chat/{thread_bulk_draft}",
                json={
                    "resume": {"tone": "Cold Outreach", "context": "backend engineering role"},
                    "user_id": SMOKE_USER,
                },
            )
            check(r.status_code == 200, "resume (bulk context) status 200", r.text)
            data = r.json()
            check(data["status"] == "interrupted", "bulk preview pauses for approval", data)
            intr = data["interrupts"][0]
            check(
                intr.get("action") == "save_bulk_email_drafts"
                and len(intr.get("drafts") or []) == bulk_count,
                "bulk preview returns save_bulk_email_drafts with all drafts",
                intr.get("action"),
            )
            check(
                all(d.get("subject") and d.get("body") and d.get("recipient_email") for d in intr.get("drafts") or []),
                "every bulk draft has recipient/subject/body",
            )
            preview_recipients = [d["recipient_email"] for d in intr["drafts"]]

            data = await resume_bulk_approval(client, thread_bulk_draft)
            check(data["status"] == "completed", "bulk draft save completes", data)
            drafts = data.get("drafts") or []
            check(len(drafts) == bulk_count, "ChatResponse returns created drafts list", len(drafts))
            check(
                [d.get("recipient_email") for d in drafts] == preview_recipients,
                "created bulk drafts match preview recipients",
                [d.get("recipient_email") for d in drafts],
            )
            check(
                all(str(d.get("draft_id") or "").startswith("local-draft-") for d in drafts),
                "unlinked smoke user bulk drafts saved with local fallback provider",
                [d.get("draft_id") for d in drafts],
            )
            check(
                "Email drafts (" in (data.get("reply") or "")
                and "saved in this app" in (data.get("reply") or ""),
                "bulk reply summarizes saved drafts",
                data.get("reply"),
            )

            # --- 9. Reference phrase never becomes a bogus company lookup ---
            print("\n[Test 9] 'draft the email for all the finds you did' references prior results")
            r = await client.post(
                f"/chat/{thread_reference_draft}",
                json={"message": "Discover YC companies", "user_id": SMOKE_USER},
            )
            check(r.status_code == 200 and r.json().get("status") == "completed", "reference seed discovery completes", r.text)
            r = await client.post(
                f"/chat/{thread_reference_draft}",
                json={"message": ref_msg, "user_id": SMOKE_USER},
            )
            check(r.status_code == 200, "reference draft status 200", r.text)
            data = r.json()
            check(data["status"] == "interrupted", "reference draft pauses for tone/context", data)
            check(data["intents"] == ["draft_email"], "reference phrase classified as draft_email only", data["intents"])
            check(
                all((m.get("company_name") or "").strip().lower() != "all the finds you did" for m in data["matches"]),
                "reference phrase never appears as a looked-up company",
                [m.get("company_name") for m in data["matches"][:5]],
            )
            intr = data["interrupts"][0]
            check(
                intr.get("action") == "ask_email_context" and intr.get("bulk") is True,
                "reference phrase triggers bulk draft context prompt",
                intr,
            )
            r = await client.post(
                f"/chat/{thread_reference_draft}",
                json={"resume": {"cancelled": True}, "user_id": SMOKE_USER},
            )
            check(r.status_code == 200, "reference draft cancel status 200", r.text)
            data = r.json()
            check(data["status"] == "completed", "cancelled reference bulk draft completes", data)
            check(
                "not saved because approval was declined" in (data.get("reply") or ""),
                "cancelled bulk draft reply explains nothing was saved",
                data.get("reply"),
            )

            # --- 10. Unrelated fuzzy matches rejected for Sysmind Tech lookup ---
            print("\n[Test 10] Sysmind Tech lookup does not return unrelated companies")
            r = await client.post(
                f"/chat/{thread_sysmind}",
                json={"message": "find me hr for sysmind tech in noida"},
            )
            check(r.status_code == 200, "sysmind lookup status 200", r.text)
            data = r.json()
            check(data["status"] == "completed", "sysmind lookup completes", data)
            check(data["intents"] == ["lookup_hr"], "sysmind query intent is lookup_hr", data["intents"])
            match_names = {(m.get("company_name") or "").strip().lower() for m in data["matches"]}
            check(
                "sahind tech" not in match_names and "srm tech" not in match_names,
                "sysmind lookup excludes SaHind Tech / SRM Tech",
                sorted(match_names)[:10],
            )
            check(
                "sa hind" not in (data.get("reply") or "").lower()
                and "srm tech" not in (data.get("reply") or "").lower(),
                "sysmind reply does not present unrelated companies",
                data.get("reply"),
            )

            # --- Basic API validation ---
            r = await client.post(f"/chat/{thread_general}", json={"message": "   "})
            check(r.status_code == 422, "blank message -> 422", r.status_code)
            r = await client.post("/chat/bad thread id!", json={"message": "hi"})
            check(r.status_code == 422, "invalid thread_id -> 422", r.status_code)

        print("\nALL SMOKE TESTS PASSED")
    finally:
        await cleanup_db(all_threads)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.run(main(), loop_factory=selector_loop_factory)
    else:
        asyncio.run(main())
