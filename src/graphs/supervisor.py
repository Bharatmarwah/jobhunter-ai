"""Master Supervisor / Router graph orchestrating specialized worker subgraphs.

Architecture:
  START -> intent_classification -> (general -> respond -> END)
                                 \\-> validation_check
                                       |- invalid -> ask_clarification -> END
                                       \\-> valid   -> dispatch
  dispatch picks the next intent (next_intent) from the pending_tasks queue:
    lookup_hr/discover_companies -> research_worker
    draft_email                  -> email_worker
    manage_sheet                 -> sheet_worker
    queue empty                  -> respond -> END
  Each worker returns to dispatch, which routes to the next_intent or respond.
"""

from __future__ import annotations

import re
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.graph import END, StateGraph

from src.db.repositories.oauth_repo import OAuthTokenRepository
from src.db.repositories.outreach_repo import (
    OutreachRepository,
    normalize_company_name,
    normalize_domain,
    normalize_region,
)
from src.email_policy import name_fits_domain
from src.graphs.agents.email_agent import build_email_subgraph
from src.graphs.agents.research_agent import NON_ROLE_KEYWORDS, build_research_subgraph
from src.graphs.agents.sheet_agent import build_sheet_subgraph
from src.graphs.planner import (
    is_filler_name,
    names_company,
    names_place,
    read_message,
    supported_tag,
    typed_initials,
)
from src.graphs.result_filters import CANONICAL_FILTERS, detect_result_filter
from src.graphs.state import AgentState

INTENT_PRIORITY = {
    "lookup_hr": 0,
    "discover_companies": 0,
    "draft_email": 1,
    "manage_sheet": 2,
    "general": 3,
}
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
DOMAIN_RE = re.compile(
    r"\b([a-z0-9][a-z0-9\-]*\.(?:com|io|ai|in|co|org|net|dev|tech|app|us|uk))\b",
    re.IGNORECASE,
)

NCR_HINT_RE = re.compile(
    r"\b(?:delhi\s*ncr|new\s*delhi|delhi|noida|nodia|greater\s+noida|gurugram|gurugaon|gurgaon|"
    r"gurugurom|gurugrm|gurgoan|faridabad|ghaziabad|ncr)\b",
    re.IGNORECASE,
)
CITY_HINT_RE = re.compile(
    r"\b(bengaluru|bangalore|hyderabad|pune|mumbai|chennai|ahmedabad|jaipur|indore|remote|dubai|singapore)\b",
    re.IGNORECASE,
)
# Words that typically mean "edit the existing draft" in a follow-up turn.
REVISION_RE = re.compile(
    r"\b(revise|rewrite|edit|shorten|shorter|concise|brief|formal|informal|casual|"
    r"friendly|professional|polite|tone|rephrase|tweak|polish|improve|subject\s+line|follow[\s\-]?up)\b",
    re.IGNORECASE,
)
# Explicit request to create a new email draft (singular or plural / bulk).
DRAFT_CREATE_RE = re.compile(
    r"\b(?:draft|write|compose|create|prepare)\b[^.?!\n]*\b(?:emails?|mails?|drafts?|outreach|messages?)\b"
    r"|\bcold\s+emails?\b",
    re.IGNORECASE,
)
# "top 20 companies", "find 15 hiring startups", "list 10 firms" -> target_count
TARGET_COUNT_RE = re.compile(
    r"\b(?:top\s+|first\s+|at\s+least\s+)?(\d{1,3})\s+(?:[a-z][a-z\-]*\s+){0,4}?(?:companies|startups|firms)\b",
    re.IGNORECASE,
)
# Plural/bulk discovery nouns: "find all the companies HR in New Delhi".
BULK_COMPANY_RE = re.compile(
    r"\b(?:companies|startups|firms|organizations|orgs|businesses|employers)\b",
    re.IGNORECASE,
)
# Phrases that refer to results from earlier turns instead of naming a company.
PRIOR_REF_RE = re.compile(
    r"\b(?:the\s+ones?|ones\s+that|them|those|these|the\s+finds?|"
    r"you\s+(?:did|found|did\s+find|have\s+found)|that\s+you\s+found|"
    r"previously|previous|above|earlier|the\s+results?|the\s+matches|"
    r"the\s+contacts?|the\s+leads?|the\s+list|all\s+the\s+finds?|"
    r"found\s+ones|from\s+before|the\s+companies\s+(?:you|found))\b",
    re.IGNORECASE,
)
# "draft emails for all", "all the finds you did", "bulk drafts", "every company".
DRAFT_ALL_RE = re.compile(
    r"\b(?:all(?:\s+of)?\s+(?:them|the\s+(?:finds?|contacts?|companies|ones|matches|results|leads|emails?))|"
    r"for\s+(?:all|them|those|these|the\s+ones)|for\s+all\s+the\s+finds?|"
    r"(?:every|each)\s+(?:company|contact)|bulk|"
    r"draft\s+(?:emails?\s+)?(?:for\s+)?all|emails?\s+for\s+all)\b",
    re.IGNORECASE,
)
# Candidate strings made only of filler/reference words; never a real company name.
GENERIC_CANDIDATE_RE = re.compile(
    r"\b(?:all|any|the|this|that|these|those|ones?|them|finds?|you|your|did|found|"
    r"previous|prev|above|earlier|results?|matches|contacts?|leads?|list|which|who|whose|"
    r"are|is|was|were|based|companies|company|startups?|firms?|hr|recruiters?|emails?|"
    r"mails?|drafts?|roles?|jobs?|openings?|positions?|hiring|me|my|in|at|for|of|to|and|"
    r"with|from|out|sheet|spreadsheet|tracker|send|add|find|get|draft|write)\b",
    re.IGNORECASE,
)

# "HR for Acme", "hr of Acme" and "find Acme hr".
COMPANY_AFTER_RE = re.compile(
    r"\b(?:for|at|of)\s+([A-Za-z0-9][A-Za-z0-9\.\-& ]{1,40}?)(?:\s+and\b|\s+in\b|\s+to\b|[,?.!]|$)", re.I
)
COMPANY_BEFORE_HR_RE = re.compile(
    r"\b(?:find|get|need|show|search)\s+([A-Za-z0-9][A-Za-z0-9\.\-& ]{1,40}?)\s+(?:hrs?|recruiters?)\b", re.I
)
# Common typos of ordinary words. Used only by the rules that take over when the LLM is
# down, and only to recognise keywords: names and addresses are read from the raw text.
TYPO_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:compaines|compainies|companeis|comapnies|comapnys|compnies|compnaies|companys)\b", re.I), "companies"),
    (re.compile(r"\b(?:compnay|comapny|compay|companyy)\b", re.I), "company"),
    (re.compile(r"\b(?:gurugurom|gurugrm|gurgoan|gurugraam|gurugran|gurugaon|gurugraam)\b", re.I), "gurugram"),
    (re.compile(r"\b(?:nodia|noidaa|noidha)\b", re.I), "noida"),
    (re.compile(r"\b(?:delhii|newdelhi)\b", re.I), "new delhi"),
    (re.compile(r"\b(?:benguluru|bengaluruu|bangalor|bangalore)\b", re.I), "bengaluru"),
    (re.compile(r"\b(?:hydrabad|hyderbad)\b", re.I), "hyderabad"),
    (re.compile(r"\b(?:mumbia|mumbaii)\b", re.I), "mumbai"),
    (re.compile(r"\b(?:channai|chenai)\b", re.I), "chennai"),
    (re.compile(r"\b(?:darft|dratf|drafft)\b", re.I), "draft"),
    (re.compile(r"\bemials\b", re.I), "emails"),
    (re.compile(r"\b(?:emial|emali|emai)\b", re.I), "email"),
    (re.compile(r"\b(?:shhet|sheett|shete)\b", re.I), "sheet"),
    (re.compile(r"\b(?:googel|goole|gooogle)\b", re.I), "google"),
    (re.compile(r"\b(?:recuiter|recrutier|recruitter)\b", re.I), "recruiter"),
    (re.compile(r"\b(?:hirring|hireing)\b", re.I), "hiring"),
    (re.compile(r"\b(?:infromation|informtion)\b", re.I), "information"),
    (re.compile(r"\b(?:adde|addd)\b", re.I), "add"),
]

TONE_HINT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:formal|professional)\b", re.I), "Formal / Professional"),
    (re.compile(r"\b(?:concise|brief|short|shorter|shorten|direct)\b", re.I), "Concise / Direct"),
    (re.compile(r"\b(?:casual|friendly|warm)\b", re.I), "Casual / Friendly"),
    (re.compile(r"\b(?:internship|intern)\b", re.I), "Internship"),
    (re.compile(r"\b(?:referral|refer)\b", re.I), "Referral Ask"),
]


def _normalize_user_text(text: str | None) -> str:
    out = text or ""
    for pattern, replacement in TYPO_REPLACEMENTS:
        out = pattern.sub(replacement, out)
    return out


def _references_prior_results(text: str | None) -> bool:
    low = (text or "").lower()
    if PRIOR_REF_RE.search(low):
        return True
    return bool(
        re.search(
            r"\b(?:add\s+(?:them|these|those|it|the\s+results?)|from\s+(?:the\s+)?(?:above|results|matches))\b",
            low,
        )
    )


def _is_generic_candidate(candidate: str | None) -> bool:
    if not candidate:
        return True
    cleaned = re.sub(r"^\s*the\s+", "", candidate.strip(), flags=re.IGNORECASE)
    if not cleaned:
        return True
    if _references_prior_results(cleaned):
        return True
    if GENERIC_CANDIDATE_RE.search(cleaned):
        return True
    words = re.findall(r"[a-z0-9]+", cleaned.lower())
    return not words


def _extract_explicit_tone(text: str | None) -> str | None:
    low = text or ""
    if not low:
        return None
    # "Draft a cold email" without any tone adjective should still ask the user.
    if re.search(r"\b(?:draft|write|compose|create|prepare)\s+(?:a\s+|an\s+|the\s+)?cold\s+emails?\b", low) and not any(
        p.search(low) for p, _ in TONE_HINT_PATTERNS
    ):
        return None
    for pattern, label in TONE_HINT_PATTERNS:
        if pattern.search(low):
            return label
    return None


def _is_valid_company_candidate(candidate: str, low_candidate: str) -> bool:
    ignore_candidates = {
        "me", "my", "the", "a", "this", "them", "roles", "jobs", "engineering",
        "least", "scale", "work", "all", "now", "once", "backend", "frontend",
        "software", "data", "ai", "ml", "internships", "openings", "positions",
    }
    if low_candidate in ignore_candidates:
        return False
    if low_candidate.endswith((" roles", " jobs", " positions", " openings", " hiring")):
        return False
    if _is_generic_candidate(candidate):
        return False
    return True


def _latest_user_message(state: AgentState, skip: int = 0) -> str:
    """The user's last message, or an earlier one when skipping some."""
    texts = []
    for msg in state.get("messages") or []:
        if getattr(msg, "type", None) == "human":
            texts.append(str(getattr(msg, "content", "")))
        elif isinstance(msg, dict) and msg.get("role") == "user":
            texts.append(str(msg.get("content", "")))
    return texts[-1 - skip] if len(texts) > skip else ""


def _conversation_context(state: AgentState, previous: str, has_prior_draft: bool) -> list[str]:
    """What the LLM may need to understand a follow-up. Never includes text from web pages."""
    context = []
    if previous:
        context.append(f"the user's previous message: {previous[:500]}")
    if state.get("is_valid") is False:
        context.append(f"the assistant asked back: {_clarification_reply(state)}")
    if state.get("raw_company_name"):
        context.append(f"company being discussed: {state['raw_company_name']}")
    if state.get("db_matches"):
        with_email = sum(1 for m in state["db_matches"] if m.get("email"))
        context.append(f"{len(state['db_matches'])} contacts found, {with_email} with an email")
    if has_prior_draft:
        context.append("there is an email draft the user may want to change")
    return context


def _looks_like_revision(text: str) -> bool:
    return bool(REVISION_RE.search(text or ""))


def _text_names_domain(domain: str, text: str) -> bool:
    """True when the user typed this domain or a subdomain of it, not one that merely contains it."""
    pattern = rf"(?<![\w\-]){re.escape(domain)}(?![\w\-]|\.\w)"
    return bool(re.search(pattern, text, re.IGNORECASE))


BARE_COMPANY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9&.\- ]{1,48}$")
_BARE_COMPANY_REJECT_RE = re.compile(
    r"\b(?:hi|hello|hey|thanks|thank|ok|okay|yes|no|cancel|stop|help|what|why|how|"
    r"who|when|where|sheet|spreadsheet|email|emails|draft|drafts|find|lookup|discover|"
    r"companies|company|startups|roles|jobs|more|again|please|sorry|wrong|not)\b",
    re.IGNORECASE,
)


def _looks_like_bare_company_name(text: str | None) -> bool:
    """True for a short company-only follow-up such as 'sysmind tech'."""
    cleaned = (text or "").strip()
    if not cleaned or not BARE_COMPANY_RE.fullmatch(cleaned):
        return False
    if len(cleaned.split()) > 5:
        return False
    if _BARE_COMPANY_REJECT_RE.search(cleaned) or _is_generic_candidate(cleaned):
        return False
    return True


def _rule_based_classify(
    text: str,
    has_prior_draft: bool = False,
    has_prior_company_context: bool = False,
) -> dict[str, Any]:
    """Lightweight deterministic fallback when LLM is unavailable or returns bad JSON."""
    # An address such as jobs.bangalore@acme.com says nothing about where to search.
    normalized_text = _normalize_user_text(EMAIL_RE.sub(" ", text))
    low = normalized_text.lower()
    intents: list[str] = []

    prior_ref = _references_prior_results(normalized_text)
    result_filter = detect_result_filter(normalized_text)

    # Entity extraction first so intent rules can distinguish a concrete company
    # ("find HR for Sysmind Tech") from filler references ("all the finds you did").
    raw_company: str | None = None
    for pattern in (COMPANY_AFTER_RE, COMPANY_BEFORE_HR_RE):
        m_comp = pattern.search(text)
        candidate = _normalize_user_text(m_comp.group(1)).strip() if m_comp else ""
        if m_comp and _is_valid_company_candidate(candidate, candidate.lower()):
            raw_company = m_comp.group(1).strip()
            break

    region: str | None = None
    m_ncr = NCR_HINT_RE.search(normalized_text)
    if m_ncr:
        region = normalize_region(m_ncr.group(0))
    else:
        m_city = CITY_HINT_RE.search(normalized_text)
        if m_city:
            region = m_city.group(1).strip().lower()

    tag = "yc" if re.search(r"\byc\b|y\s*combinator", low) else None
    email_match = EMAIL_RE.search(text)
    dom_match = DOMAIN_RE.search(text) if not email_match else None

    role_keywords: list[str] = []
    for kw in (
        "backend", "frontend", "fullstack", "ai", "ml", "python", "data", "intern",
        "sde", "software", "devops", "engineer", "developer",
    ):
        if re.search(rf"\b{kw}\b", low):
            role_keywords.append(kw)

    m_target = TARGET_COUNT_RE.search(low)
    target_count = _as_positive_int(m_target.group(1)) if m_target else None
    has_company = bool(raw_company or dom_match or email_match)

    asks_draft = bool(DRAFT_CREATE_RE.search(normalized_text))
    if not asks_draft and has_prior_draft:
        asks_draft = bool(REVISION_RE.search(low) or re.search(r"\b(email|draft|mail)\b", low))
    draft_all = bool(
        asks_draft
        and (
            DRAFT_ALL_RE.search(low)
            or (
                prior_ref
                and not has_company
                and bool(re.search(r"\b(?:emails?|drafts?|them)\b", low))
                and ("draft" in low or "write" in low or "email" in low)
            )
        )
    )

    # Discovery of companies by region/tag/role (plural/bulk nouns) must win over
    # a bare "find ... HR in <city>" phrasing that has no specific company.
    bulk_noun = bool(BULK_COMPANY_RE.search(low))
    mentions_hiring = bool(re.search(r"\b(?:hiring|jobs?|roles?|openings?|positions?)\b", low))
    asks_discover = bool(
        re.search(r"\b(?:discover|list|show)\b[^.?!\n]*\b(?:companies|startups|firms)\b", low)
        or (bulk_noun and (bool(region) or bool(tag) or bool(role_keywords) or mentions_hiring))
        or (
            NCR_HINT_RE.search(low)
            and bool(re.search(r"\b(?:companies|startups|firms|hiring)\b", low))
        )
        or (bool(region) and mentions_hiring)
        or ("yc" in low and bool(re.search(r"\b(?:companies|startups|firms)\b", low)))
        or (bool(region) and bool(re.search(r"\b(?:companies|startups|firms)\b", low)))
    )

    lookup_requested = bool(
        re.search(
            r"\b(?:find|get|lookup|look up|search|fetch|grab|pull)\b[^.?!\n]*"
            r"\b(?:hr|recruiter|recruiters|contacts?|founders?|emails?|email\s+address(?:es)?)\b",
            low,
        )
        or re.search(r"\b(?:hr|recruiter|founder|contacts?)\s+(?:for|at)\b", low)
        or (email_match and not asks_draft)
        or dom_match
    )
    # "draft the email for all the finds you did" / "find out the ones that is tech
    # based" reference earlier results, not a new company lookup.
    if prior_ref and not has_company:
        lookup_requested = False
    if asks_draft and (prior_ref or draft_all) and not has_company:
        lookup_requested = False
    asks_lookup = lookup_requested and not (asks_discover and (bulk_noun or not has_company))

    if asks_discover and not asks_lookup:
        intents.append("discover_companies")
    elif asks_lookup:
        intents.append("lookup_hr")
    if asks_draft:
        intents.append("draft_email")
    asks_sheet = bool(
        re.search(r"\b(?:google\s+sheet|spreadsheet|tracker)\b", low)
        or (
            re.search(r"\bsheet\b", low)
            and re.search(r"\b(?:add|append|save|update|put|track|create|write|log)\b", low)
        )
    )
    if asks_sheet:
        intents.append("manage_sheet")

    if not intents:
        if has_prior_company_context and _looks_like_bare_company_name(text):
            raw_company = text.strip()
            intents = ["lookup_hr"]
        else:
            intents = ["general"]

    return {
        "intents": intents,
        "raw_company_name": raw_company,
        "normalized_domain": dom_match.group(1).lower() if dom_match else None,
        "region": region,
        "role_keywords": role_keywords,
        "tag": tag,
        "recipient_email": email_match.group(0).lower() if email_match else None,
        "target_count": target_count,
        "draft_all": draft_all,
        "result_filter": result_filter,
    }


def _has_email_record(rows: list[dict[str, Any]] | None) -> bool:
    return any(bool((r or {}).get("email")) for r in (rows or []))


def _as_str(value: Any) -> str | None:
    """A non-empty string, or the first one when the LLM returned a list."""
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str) and v.strip()), None)
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return None


def _as_str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out = [str(v).strip() for v in value if isinstance(v, (str, int, float)) and str(v).strip()]
    return list(dict.fromkeys(out))


def _as_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        return None
    if number <= 0:
        return None
    return max(1, min(50, number))


def _clarification_reply(state: AgentState) -> str:
    questions = {
        "company_name or domain": "Which company should I look up? A name or website is enough, such as Stripe or stripe.com.",
        "region, tag, or role_keywords": "What should I search for? Give me a company, a city, a job role, or a type of company.",
        "recipient_email or company_name": "I haven't found any email addresses in this conversation yet. Who should I write to? Give me a company or an email address.",
        "contacts or company_name": "I haven't found any contacts in this conversation yet. Which company should I look up for the sheet?",
    }
    return "\n".join(questions[f] for f in state.get("missing_fields") or [])


EMAIL_TYPE_LABELS = {
    "hr_direct": "HR",
    "founder": "Founder",
    "careers": "Careers inbox",
    "contact": "Contact inbox",
    "general": "General inbox",
}


# Errors that start with one of these came from a service. The user reads the text here instead
# ("" hides the error); the original goes to the browser console through technical_errors.
SERVICE_NOTES = {
    "enrichment": "I couldn't check every source this time, so there may be more contacts to find.",
    "web_search": "I couldn't check every source this time, so there may be more contacts to find.",
    "page_read": "",
    "google_oauth": "I couldn't use your Google account, so nothing was saved there.",
    "google_sheets": "I couldn't update your Google Sheet. Please try again in a moment.",
    "llm_draft_fallback": "I couldn't write a personal email this time, so this uses a standard template.",
    "email_draft": "I couldn't save every draft. Please try again in a moment.",
}
_SERVICE_ERROR_RE = re.compile(rf"({'|'.join(SERVICE_NOTES)})(?: \([^)]*\))?: ")

STATUS_LABELS = {
    "saved_gmail": "saved in Gmail",
    "saved_local_draft": "saved in this app",
    "saved_partial": "some not saved",
    "save_failed": "not saved",
    "auth_required": "Google access needed",
    "no_rows": "nothing to add",
    "failed": "not updated",
    "rejected_by_user": "not changed",
}


def technical_errors(errors: list[str] | None) -> list[str]:
    """The errors that came from a service, without repeats."""
    return list(dict.fromkeys(e for e in errors or [] if _SERVICE_ERROR_RE.match(e)))


def _plain_note(service_error: str) -> str:
    return SERVICE_NOTES[_SERVICE_ERROR_RE.match(service_error).group(1)]


def _build_reply_text(state: AgentState) -> str:
    intents = state.get("intents") or []
    if intents == ["general"]:
        return (
            "I'm your job-hunting assistant. I can:\n"
            "- Find HR and recruiter emails at a company\n"
            "- Find companies by city, job role, or type\n"
            "- Write outreach emails and save them as Gmail drafts\n"
            "- Keep your contacts in a Google Sheet\n\n"
            "Try: Find HR for Stripe and draft a cold email"
        )

    parts: list[str] = []
    matches = state.get("db_matches") or []
    fallback_results = state.get("fallback_results") or []

    if "lookup_hr" in intents or "discover_companies" in intents:
        if matches:
            top = matches[:10]
            lines = []
            for m in top:
                label = m.get("company_name") or m.get("normalized_name") or "Company"
                loc = f" ({m.get('location')})" if m.get("location") else ""
                if m.get("email"):
                    person = m.get("full_name") or EMAIL_TYPE_LABELS.get(m.get("email_type") or "", "Contact")
                    lines.append(f"- {label}{loc}: {person} — {m['email']}")
                elif m.get("career_page_url"):
                    lines.append(f"- {label}{loc}: Careers — {m['career_page_url']}")
                else:
                    lines.append(f"- {label}{loc}: (no email on file)")
            extra = f" (showing {len(top)} of {len(matches)})" if len(matches) > 10 else ""
            noun = "result" if len(matches) == 1 else "results"
            parts.append(f"I found {len(matches)} {noun}{extra}:\n" + "\n".join(lines))

        web_lines = [
            f"- {r.get('title') or r.get('url')} ({r.get('url') or 'no url'})"
            for r in fallback_results[:5]
            if not r.get("email")
        ]
        if web_lines:
            lead_header = (
                "I have no saved contacts for this yet. These pages may help:"
                if not matches
                else "Also on the web:"
            )
            parts.append(lead_header + "\n" + "\n".join(web_lines))

        if not matches and not fallback_results:
            if "lookup_hr" in intents:
                company = (
                    state.get("raw_company_name")
                    or state.get("normalized_name")
                    or state.get("normalized_domain")
                    or "that company"
                )
                searched_web = not any(e.startswith("web_search: ") for e in state.get("errors") or [])
                parts.append(
                    f"I found no contacts for {company}"
                    + (", and nothing useful on the web either." if searched_web else ".")
                )
            else:
                parts.append("I found nothing that matches.")

    if "draft_email" in intents:
        d_status = state.get("draft_status") or "unknown"
        created_drafts = list(state.get("created_drafts") or [])
        is_bulk = bool(state.get("draft_all"))
        if d_status == "blocked_suppressed":
            if is_bulk:
                parts.append(
                    "I didn't write these emails because the addresses are blocked, bounced or invalid."
                )
            else:
                parts.append(
                    f"I didn't write this email because {state.get('recipient_email')} is blocked, bounced or invalid."
                )
        elif d_status == "missing_recipient":
            if is_bulk:
                parts.append(
                    "Could not draft emails because no non-suppressed recipient emails were found in the previous results."
                )
            else:
                parts.append("Could not draft an email because no non-suppressed recipient email was found.")
        elif d_status == "rejected_by_user":
            if is_bulk:
                parts.append("Email drafts were not saved because approval was declined.")
            else:
                parts.append("Draft was not saved because approval was declined.")
        elif is_bulk and created_drafts:
            lines = []
            for d in created_drafts:
                if d.get("draft_id"):
                    lines.append(
                        f"- {d.get('company_name') or 'Company'} <{d.get('recipient_email')}>: "
                        f"{d.get('subject')}"
                    )
                else:
                    lines.append(
                        f"- {d.get('company_name') or 'Company'} <{d.get('recipient_email')}>: failed to save"
                    )
            parts.append(
                f"Email drafts ({STATUS_LABELS.get(d_status, d_status)}, {len(created_drafts)} total):\n" + "\n".join(lines)
            )
        elif is_bulk and not created_drafts:
            parts.append(
                f"Bulk email drafts ({d_status}) staged for "
                f"{len(state.get('staged_drafts') or [])} recipient(s)."
            )
        else:
            parts.append(
                f"Email draft ({STATUS_LABELS.get(d_status, d_status)})"
                + f" to {state.get('recipient_email')}:\n"
                + f"Subject: {state.get('draft_subject')}\n\n"
                + f"{state.get('draft_body')}"
            )

    if "manage_sheet" in intents:
        s_status = state.get("sheet_status") or "unknown"
        if state.get("sheet_url"):
            parts.append(f"Google Sheet ({STATUS_LABELS.get(s_status, "updated")}): {state.get('sheet_url')}")
        else:
            parts.append(f"Google Sheet: {STATUS_LABELS.get(s_status, s_status)}.")

    # A blocked address is already explained above.
    errs = [e for e in state.get("errors") or [] if not e.startswith("Blocked drafting")]
    from_services = technical_errors(errs)
    # Notes about services come on top of the limit: they must not push out what the results mean.
    notes = [e for e in errs if e not in from_services][-3:] + [_plain_note(e) for e in from_services]
    if any(notes):
        parts.append("\n".join(f"Note: {n}" for n in dict.fromkeys(notes) if n))

    return "\n\n".join(parts) if parts else "Done."


def build_master_graph(
    repo: OutreachRepository,
    checkpointer: Any,
    oauth_repo: OAuthTokenRepository | None = None,
):
    """Compile the single shared master LangGraph multi-agent workflow."""
    research_worker = build_research_subgraph(repo)
    email_worker = build_email_subgraph(repo, oauth_repo)
    sheet_worker = build_sheet_subgraph(repo, oauth_repo)

    async def intent_classification(state: AgentState) -> dict[str, Any]:
        text = _latest_user_message(state)
        previous = _latest_user_message(state, skip=1)
        has_prior_draft = bool(state.get("draft_body") or state.get("draft_subject"))
        rule_ext = _rule_based_classify(
            text,
            has_prior_draft=has_prior_draft,
            has_prior_company_context=bool(
                state.get("raw_company_name") or state.get("normalized_domain") or state.get("intents")
            ),
        )
        reading = await read_message(text, _conversation_context(state, previous, has_prior_draft))
        # The rules stand in for the LLM; they never overrule it.
        plan = reading or rule_ext
        intents: list[str] = list(plan["intents"])

        # The LLM may correct spelling, but every name and address must be the user's own.
        said = f"{previous}\n{text}" if reading else text
        current_company = normalize_company_name(state.get("raw_company_name"))
        new_company = _as_str(plan.get("raw_company_name"))
        other_name: str | None = None
        company_unclear = False
        if reading and new_company:
            quote = _as_str(plan.get("company_as_typed"))
            if is_filler_name(new_company):
                new_company = None
            elif names_company(new_company, quote, said):
                # Most companies known by initials are stored that way, so try those first.
                initials = typed_initials(new_company, quote)
                if initials:
                    new_company, other_name = initials, new_company
            elif normalize_company_name(new_company) != current_company:
                # Asking beats guessing, and beats carrying on with the previous company.
                new_company, company_unclear = None, True
        same_company = bool(new_company) and normalize_company_name(new_company) == current_company
        # This domain decides which emails may be saved for the company, so the user must have
        # typed it in this message. The LLM can tell the company's site from another one in the
        # message; a domain it passed over is used only if it matches the company.
        new_domain = normalize_domain(_as_str(plan.get("normalized_domain")))
        if not new_domain or not _text_names_domain(new_domain, text):
            new_domain = normalize_domain(rule_ext.get("normalized_domain"))
            if new_domain and new_company and not name_fits_domain(new_company, new_domain):
                new_domain = None
        if same_company and not new_domain:
            new_domain = state.get("normalized_domain")
        new_email = rule_ext.get("recipient_email")
        llm_email = (_as_str(plan.get("recipient_email")) or "").lower()
        if llm_email in {e.lower() for e in EMAIL_RE.findall(text)}:
            new_email = llm_email
        place = _as_str(plan.get("region"))
        place_known = bool(place) and (
            not reading or names_place(place, _as_str(plan.get("region_as_typed")), said)
        )
        new_region = normalize_region(place) if place_known else None
        new_tag = supported_tag(_as_str(plan.get("tag")), said)
        new_roles = [
            r.lower() for r in _as_str_list(plan.get("role_keywords")) if r.lower() not in NON_ROLE_KEYWORDS
        ]
        new_target_count = _as_positive_int(plan.get("target_count"))
        wanted_filter = (_as_str(plan.get("result_filter")) or "").lower()
        result_filter = wanted_filter if wanted_filter in CANONICAL_FILTERS else None

        # "HR in Delhi" names no company, so it means the companies there.
        if "lookup_hr" in intents and not (new_company or new_domain or company_unclear):
            if new_region or new_tag or new_roles or result_filter:
                intents = [i for i in intents if i != "lookup_hr"]
                if "discover_companies" not in intents:
                    intents.insert(0, "discover_companies")
        if "discover_companies" in intents and "lookup_hr" not in intents:
            new_company = other_name = new_domain = None
            company_unclear = False

        draft_all = "draft_email" in intents and (
            plan.get("draft_all") is True or rule_ext["draft_all"]
        )
        # An email for another company or address is a new one, however the user puts it.
        for_someone_else = bool(
            (new_company and not same_company)
            or company_unclear
            or (new_email and new_email != state.get("recipient_email"))
        )
        wants_change = plan.get("is_revision") if reading else None
        is_revision = bool(
            has_prior_draft
            and "draft_email" in intents
            and not for_someone_else
            and (wants_change if isinstance(wants_change, bool) else _looks_like_revision(text))
        )

        # Look the company up first, so the draft goes to its contacts and not to earlier ones.
        if (
            "draft_email" in intents
            and not is_revision
            and "lookup_hr" not in intents
            and "discover_companies" not in intents
            and (new_company or new_domain)
            and not (draft_all and same_company)
        ):
            intents.insert(0, "lookup_hr")

        intents.sort(key=lambda i: INTENT_PRIORITY.get(i, 3))
        pending_tasks = [] if intents == ["general"] else list(intents)

        updates: dict[str, Any] = {
            "intents": intents,
            "pending_tasks": pending_tasks,
            "next_intent": pending_tasks[0] if pending_tasks else None,
            "current_task": None,
            "is_valid": True,
            "missing_fields": [],
            "final_response": None,
            "errors": [],
            "draft_all": draft_all,
            "company_unclear": company_unclear,
        }
        if company_unclear:
            # We are about to ask; keep the earlier results and company as they are.
            return updates
        if place and not place_known and "discover_companies" in intents:
            updates["errors"] = ["I didn't recognise the place, so these results are not limited to one."]
        research_requested = "lookup_hr" in intents or "discover_companies" in intents
        if result_filter is not None:
            updates["result_filter"] = result_filter
        elif research_requested and not is_revision:
            updates["result_filter"] = None

        # Preserve prior thread state for follow-ups; reset research results only on a new
        # lookup/discover that is not a revision of the existing draft.
        if research_requested and not is_revision:
            updates["db_matches"] = []
            updates["db_hit"] = False
            updates["fallback_used"] = False
            updates["fallback_results"] = []
            if new_company or new_domain or "lookup_hr" not in intents:
                updates["raw_company_name"] = new_company
                updates["other_company_name"] = other_name
                updates["normalized_name"] = normalize_company_name(new_company)
                updates["normalized_domain"] = new_domain
            if "discover_companies" in intents:
                updates["region"] = new_region
                updates["tag"] = new_tag
                updates["role_keywords"] = new_roles
                updates["target_count"] = new_target_count
            # The old recipient belongs to the old results.
            updates["recipient_email"] = new_email
        else:
            # Name and domain change together, so one company never keeps another's domain.
            if (new_company or new_domain) and not is_revision:
                updates["raw_company_name"] = new_company
                updates["other_company_name"] = other_name
                updates["normalized_name"] = normalize_company_name(new_company)
                updates["normalized_domain"] = new_domain
            if new_region and "discover_companies" in intents:
                updates["region"] = new_region
            if new_tag and "discover_companies" in intents:
                updates["tag"] = new_tag
            if new_roles and "discover_companies" in intents:
                updates["role_keywords"] = new_roles
            if new_target_count and "discover_companies" in intents:
                updates["target_count"] = new_target_count
            if new_email:
                updates["recipient_email"] = new_email

        # A new (non-revision) draft request starts fresh: ask tone/context again unless the
        # user already stated one explicitly in this message, and discard stale staged drafts.
        if "draft_email" in intents and not is_revision:
            explicit_tone = _extract_explicit_tone(text)
            updates["email_tone"] = explicit_tone
            updates["email_context"] = None
            updates["staged_drafts"] = []
            updates["created_drafts"] = []
            # Without this, a new email would overwrite the draft saved before it.
            updates["draft_id"] = None
            updates["draft_subject"] = None
            updates["draft_body"] = None
            updates["draft_status"] = None
            updates["draft_targets"] = []

        return updates

    def route_after_intent(state: AgentState) -> str:
        if (state.get("intents") or []) == ["general"]:
            return "respond"
        return "validation_check"

    async def validation_check(state: AgentState) -> dict[str, Any]:
        intents = state.get("intents") or []
        missing: list[str] = []
        if state.get("company_unclear"):
            return {"is_valid": False, "missing_fields": ["company_name or domain"]}

        has_company = bool(
            state.get("raw_company_name")
            or state.get("normalized_name")
            or state.get("normalized_domain")
        )
        has_discovery_filter = bool(
            state.get("region")
            or state.get("tag")
            or state.get("role_keywords")
            or state.get("result_filter")
        )
        has_prior_email = bool(
            state.get("recipient_email")
            or state.get("draft_id")
            or _has_email_record(state.get("db_matches"))
            or _has_email_record(state.get("fallback_results"))
        )
        has_prior_matches = bool(
            state.get("db_matches") or state.get("fallback_results") or state.get("sheet_id")
        )
        will_research_first = "lookup_hr" in intents or "discover_companies" in intents

        for intent in intents:
            if intent == "lookup_hr" and not has_company:
                missing.append("company_name or domain")
            elif intent == "discover_companies" and not has_discovery_filter:
                missing.append("region, tag, or role_keywords")
            elif intent == "draft_email" and not (has_prior_email or will_research_first):
                missing.append("recipient_email or company_name")
            elif intent == "manage_sheet" and not (has_prior_matches or will_research_first):
                missing.append("contacts or company_name")

        deduped_missing = list(dict.fromkeys(missing))
        return {
            "is_valid": len(deduped_missing) == 0,
            "missing_fields": deduped_missing,
        }

    def route_after_validation(state: AgentState) -> str:
        return "dispatch" if state.get("is_valid") else "ask_clarification"

    async def ask_clarification(state: AgentState) -> dict[str, Any]:
        reply = _clarification_reply(state)
        return {
            "final_response": reply,
            "messages": [AIMessage(content=reply)],
        }

    async def dispatch(state: AgentState) -> dict[str, Any]:
        """Pop the next pending task and make it the active next_intent."""
        queue = list(state.get("pending_tasks") or [])
        if not queue:
            return {"current_task": None, "next_intent": None, "pending_tasks": []}
        task = queue[0]
        return {"current_task": task, "next_intent": task, "pending_tasks": queue[1:]}

    def route_task(state: AgentState) -> str:
        task = state.get("next_intent")
        if task in {"lookup_hr", "discover_companies"}:
            return "research_worker"
        if task == "draft_email":
            return "email_worker"
        if task == "manage_sheet":
            return "sheet_worker"
        return "respond"

    async def respond(state: AgentState) -> dict[str, Any]:
        reply = _build_reply_text(state)
        return {
            "final_response": reply,
            "messages": [AIMessage(content=reply)],
        }

    builder = StateGraph(AgentState)
    builder.add_node("intent_classification", intent_classification)
    builder.add_node("validation_check", validation_check)
    builder.add_node("ask_clarification", ask_clarification)
    builder.add_node("dispatch", dispatch)
    builder.add_node("research_worker", research_worker)
    builder.add_node("email_worker", email_worker)
    builder.add_node("sheet_worker", sheet_worker)
    builder.add_node("respond", respond)

    builder.set_entry_point("intent_classification")
    builder.add_conditional_edges(
        "intent_classification",
        route_after_intent,
        {"respond": "respond", "validation_check": "validation_check"},
    )
    builder.add_conditional_edges(
        "validation_check",
        route_after_validation,
        {"dispatch": "dispatch", "ask_clarification": "ask_clarification"},
    )
    builder.add_conditional_edges(
        "dispatch",
        route_task,
        {
            "research_worker": "research_worker",
            "email_worker": "email_worker",
            "sheet_worker": "sheet_worker",
            "respond": "respond",
        },
    )
    builder.add_edge("research_worker", "dispatch")
    builder.add_edge("email_worker", "dispatch")
    builder.add_edge("sheet_worker", "dispatch")
    builder.add_edge("ask_clarification", END)
    builder.add_edge("respond", END)

    return builder.compile(checkpointer=checkpointer)
