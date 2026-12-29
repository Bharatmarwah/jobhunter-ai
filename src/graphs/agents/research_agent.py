"""Research worker subgraph implementing Type 1 (lookup_hr) & Type 2 (discover_companies).

Type 1: normalize -> db_lookup (TTL + last_checked_at)
  -> [hit & fresh] -> END
  -> [miss/stale]  -> fallback_enrich -> verify_and_dedupe -> upsert_db -> END

Type 2: normalize -> db_lookup (location/role, target_count)
  -> [enough hits]         -> END
  -> [delta < target_count]-> web_search -> fallback_enrich (bounded) -> verify_and_dedupe -> upsert_db -> END
"""

from __future__ import annotations

import re
from typing import Any

from langgraph.graph import END, StateGraph

from src.db.config import settings
from src.db.repositories.outreach_repo import (
    OutreachRepository,
    normalize_company_name,
    normalize_domain,
    normalize_region,
)
from src.email_policy import main_domain, name_fits_domain
from src.graphs.result_filters import filter_matches
from src.graphs.state import AgentState
from src.tools.enrichment import enrich_company_contacts
from src.tools.web_search import scrape_page_text, search_web

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
HR_QUERY_RE = re.compile(r"\b(?:hrs?|recruiters?|contacts?|emails?|mails?|hiring\s+managers?)\b", re.I)
WEB_QUERY_RE = re.compile(r"\b(?:web\s*search|search\s+web|online|live|latest|fresh)\b", re.I)
# How many companies to read before picking those in the requested industry.
INDUSTRY_POOL = 300
DEV_SYNONYMS = ["sde", "software", "engineer", "backend", "fullstack", "tech"]
DEV_HINTS = {
    "java",
    "python",
    "golang",
    "go",
    "node",
    "nodejs",
    "react",
    "spring",
    "developer",
    "dev",
    "swe",
    "sde",
    "software",
    "backend",
    "frontend",
    "fullstack",
    "engineer",
}
NON_ROLE_KEYWORDS = {"hr", "hrs", "recruiter", "recruiters", "contact", "contacts", "email", "emails", "info", "hiring"}
# Job boards and directories: never the site of the company being discussed.
JOB_BOARD_DOMAINS = {
    "shine.com",
    "naukri.com",
    "apna.co",
    "indeed.com",
    "glassdoor.com",
    "glassdoor.co.in",
    "linkedin.com",
    "wellfound.com",
    "rocketreach.co",
    "aeroleads.com",
    "ambitionbox.com",
    "foundit.in",
    "instahyre.com",
    "nextknock.in",
    "hirastra.com",
    "timesjobs.com",
    "freshersworld.com",
    "destinyhrgroup.com",
    "indusindnipponlife.com",
}


def _latest_user_text(state: AgentState) -> str:
    for msg in reversed(state.get("messages") or []):
        if getattr(msg, "type", None) == "human":
            return str(getattr(msg, "content", ""))
        if isinstance(msg, dict) and msg.get("role") == "user":
            return str(msg.get("content", ""))
    return ""


def _unique_company_count(rows: list[dict[str, Any]], *, require_email: bool = False) -> int:
    seen: set[Any] = set()
    for r in rows:
        if require_email and not r.get("email"):
            continue
        key = r.get("company_id") or r.get("normalized_name") or r.get("company_name")
        if key:
            seen.add(key)
    return len(seen)


def _is_job_board(domain: str) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in JOB_BOARD_DOMAINS)


def _company_behind_page(title: str | None, url: str | None) -> tuple[str, str | None]:
    """The company that owns the page, which is often not the one the title is about."""
    host = normalize_domain(url)
    if not host:
        return "Unknown Company", None
    domain = main_domain(host)
    clean_title = (title or "").split("|")[0].split(" - ")[0].strip()
    if len(clean_title) <= 60 and name_fits_domain(clean_title, domain):
        return clean_title, domain
    return domain, domain


def _industry_first(
    rows: list[dict[str, Any]], industry: str, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """Companies known to be in the industry, then ones with no industry recorded.

    Companies recorded as something else are left out. Also says whether any unrecorded
    company made the list.
    """
    known = {r["company_id"] for r in filter_matches(rows, industry)}
    unlabelled = {
        r["company_id"]
        for r in rows
        if not (r.get("category") or r.get("vertical") or r.get("one_liner"))
    } - known
    order = [i for group in (known, unlabelled) for i in dict.fromkeys(r["company_id"] for r in rows) if i in group]
    chosen = order[:limit]
    return (
        [r for i in chosen for r in rows if r["company_id"] == i],
        any(i in unlabelled for i in chosen),
    )


def build_research_subgraph(repo: OutreachRepository):
    async def normalize(state: AgentState) -> dict[str, Any]:
        task = state.get("current_task") or "lookup_hr"
        if task == "discover_companies":
            target = int(state.get("target_count") or settings.default_discover_target_count)
            return {
                "region": normalize_region(state.get("region")),
                "tag": (state.get("tag") or "").strip().lower() or None,
                "target_count": max(1, min(50, target)),
                "staged_candidates": [],
            }

        raw_name = state.get("raw_company_name")
        norm_dom = normalize_domain(state.get("normalized_domain"))
        # "HR for Acme on naukri.com" names where to look, not Acme's own site.
        if norm_dom and raw_name and _is_job_board(norm_dom) and not name_fits_domain(raw_name, norm_dom):
            norm_dom = None
        norm_name = normalize_company_name(state.get("normalized_name") or raw_name)
        return {
            "normalized_name": norm_name,
            "normalized_domain": norm_dom,
            "staged_candidates": [],
        }

    async def db_lookup(state: AgentState) -> dict[str, Any]:
        task = state.get("current_task") or "lookup_hr"
        errors = list(state.get("errors") or [])

        if task == "discover_companies":
            region = state.get("region")
            tag = state.get("tag")
            industry = state.get("result_filter")
            raw_kw = list(state.get("role_keywords") or [])
            role_kw = [k for k in raw_kw if k.strip().lower() not in NON_ROLE_KEYWORDS]
            target = int(state.get("target_count") or settings.default_discover_target_count)
            where = (region or "").title().replace("Ncr", "NCR")

            async def find(keywords: list[str] | None) -> tuple[list[dict[str, Any]], bool]:
                rows = await repo.discover_by_region(
                    region=region,
                    tag=tag,
                    role_keywords=keywords,
                    limit_companies=INDUSTRY_POOL if industry else target,
                    limit_contacts_per_company=3,
                )
                return _industry_first(rows, industry, target) if industry else (rows, False)

            rows, some_unlabelled = await find(role_kw)
            exact_hit = _unique_company_count(rows) >= target

            if role_kw and not exact_hit:
                role = " / ".join(role_kw)
                tokens = {t.lower() for kw in role_kw for t in kw.split()}
                if tokens & DEV_HINTS:
                    found = {r["company_id"] for r in rows}
                    similar, unlabelled = await find(DEV_SYNONYMS)
                    extra = [r for r in similar if r["company_id"] not in found]
                    room = target - len(found)
                    keep = set(list(dict.fromkeys(r["company_id"] for r in extra))[:room])
                    if keep:
                        rows = rows + [r for r in extra if r["company_id"] in keep]
                        some_unlabelled = some_unlabelled or unlabelled
                        errors.append(
                            ("Few companies are" if found else "No company is")
                            + f" listed for {role}, so "
                            + ("the rest are" if found else "these are")
                            + " software companies"
                            + (f" in {where}." if where else ".")
                        )
                if not rows and (region or tag):
                    rows, some_unlabelled = await find(None)
                    if rows:
                        errors.append(
                            f"I can't tell which of these companies hire for {role}; the database doesn't say."
                        )
            if some_unlabelled:
                errors.append(
                    "Most companies have no industry recorded, so some of these may not be "
                    + ("AI companies." if industry == "ai" else "tech companies.")
                )

            user_text = _latest_user_text(state)
            wants_hr = bool(HR_QUERY_RE.search(user_text))
            wants_web = bool(WEB_QUERY_RE.search(user_text))
            hit_count = _unique_company_count(rows, require_email=wants_hr)
            enough = exact_hit and hit_count >= target and not wants_web
            return {
                "db_matches": rows,
                # Already applied above; keeping it would hide rows from a later draft or export.
                "result_filter": None,
                "db_hit": bool(rows),
                "is_fresh": enough,
                "fallback_used": False,
                "fallback_results": [],
                "errors": errors,
            }

        # Type 1: lookup_hr with TTL + last_checked_at freshness check
        rows = await repo.lookup_hr(
            normalized_domain=state.get("normalized_domain"),
            normalized_name=state.get("normalized_name"),
            limit=10,
            ttl_days=settings.contact_ttl_days,
        )
        if not rows and state.get("other_company_name"):
            rows = await repo.lookup_hr(
                normalized_name=state["other_company_name"], limit=10, ttl_days=settings.contact_ttl_days
            )
        email_rows = [r for r in rows if r.get("email")]
        wants_web = bool(WEB_QUERY_RE.search(_latest_user_text(state)))
        # Rows are ranked by email priority/confidence; the top contact decides freshness.
        is_fresh = bool(email_rows) and bool(email_rows[0].get("is_fresh", True)) and not wants_web
        return {
            "db_matches": rows,
            "db_hit": bool(email_rows),
            "is_fresh": is_fresh,
            "fallback_used": False,
            "fallback_results": [],
        }

    def route_after_lookup(state: AgentState) -> str:
        task = state.get("current_task") or "lookup_hr"
        if task == "discover_companies":
            if state.get("is_fresh"):
                return END
            return "web_search"
        if state.get("db_hit") and state.get("is_fresh"):
            return END
        return "fallback_enrich"

    async def web_search(state: AgentState) -> dict[str, Any]:
        """Type 2 web search when DB matches are below target_count or lack HR emails."""
        errors = list(state.get("errors") or [])
        user_text = _latest_user_text(state)
        role_str = " ".join(state.get("role_keywords") or []) or "tech software"
        region_str = state.get("region") or "India"
        tag_str = state.get("tag") or ""
        if HR_QUERY_RE.search(user_text):
            query = f"{role_str} companies {tag_str} in {region_str} HR recruiter email contact".strip()
        else:
            query = f"{role_str} hiring companies {tag_str} in {region_str} careers".strip()

        web_resp = await search_web(query=query, max_results=6)
        web_leads: list[dict[str, Any]] = []
        if web_resp.get("ok"):
            for item in web_resp.get("results") or []:
                web_leads.append(
                    {
                        "company_name": item.get("title"),
                        "title": item.get("title"),
                        "url": item.get("url"),
                        "snippet": item.get("snippet"),
                        "source": f"web_{web_resp.get('provider')}",
                    }
                )
        elif web_resp.get("error"):
            errors.append(f"web_search: {web_resp['error']}")

        return {
            "fallback_used": True,
            "fallback_results": web_leads,
            "errors": errors,
        }

    async def fallback_enrich(state: AgentState) -> dict[str, Any]:
        """Bounded enrichment for Type 1 miss/stale or Type 2 web-discovered companies."""
        task = state.get("current_task") or "lookup_hr"
        errors = list(state.get("errors") or [])
        staged: list[dict[str, Any]] = []
        fallback_results = list(state.get("fallback_results") or [])

        if task == "discover_companies":
            target = int(state.get("target_count") or settings.default_discover_target_count)
            db_matches = list(state.get("db_matches") or [])
            delta = max(0, target - _unique_company_count(db_matches, require_email=True))
            bound = min(delta if delta > 0 else 3, 5)

            # 1. Enrich up to 3 DB companies that currently lack an email (e.g. career_pages rows).
            seen_db_comps: set[str] = set()
            companies_with_email = {
                str(m.get("company_name") or "").lower() for m in db_matches if m.get("email")
            }
            for m in db_matches:
                cname = str(m.get("company_name") or "").strip()
                if not cname or cname.lower() in companies_with_email or cname.lower() in seen_db_comps:
                    continue
                seen_db_comps.add(cname.lower())
                dom = m.get("normalized_domain") or normalize_domain(m.get("career_page_url"))
                enr = await enrich_company_contacts(company_name=cname, domain=dom, limit=2)
                if enr.get("provider") and enr.get("error"):
                    errors.append(f"enrichment: {enr['error']}")
                if enr.get("contacts"):
                    staged.extend({**c, "company_id": m.get("company_id")} for c in enr["contacts"])
                elif m.get("career_page_url") and settings.firecrawl_api_key:
                    scraped = await scrape_page_text(str(m["career_page_url"]))
                    if scraped.get("ok") and scraped.get("content"):
                        for raw_em in EMAIL_RE.findall(scraped["content"]):
                            staged.append(
                                {
                                    "company_id": m.get("company_id"),
                                    "company_name": cname,
                                    "normalized_domain": dom,
                                    "source_url": m["career_page_url"],
                                    "email": raw_em.lower(),
                                    "email_type": "careers",
                                    "source": "firecrawl_scrape",
                                    "confidence": 0.45,
                                }
                            )
                    elif scraped.get("error"):
                        errors.append(f"page_read: {scraped['error']}")
                if len(seen_db_comps) >= 3:
                    break

            # 2. Extract/enrich from bounded web search results (skip job-board aggregators).
            for item in fallback_results[:bound]:
                url = str(item.get("url") or "")
                item_host = normalize_domain(url)
                if item_host and _is_job_board(item_host):
                    continue
                snippet = str(item.get("snippet") or "")
                comp_name, dom = _company_behind_page(item.get("title"), url)
                found_in_snippet = False
                for raw_em in EMAIL_RE.findall(snippet):
                    found_in_snippet = True
                    staged.append(
                        {
                            "company_name": comp_name,
                            "normalized_domain": dom,
                            "source_url": url,
                            "email": raw_em.lower(),
                            "email_type": "general",
                            "source": item.get("source") or "web_search",
                            "confidence": 0.40,
                        }
                    )
                if not found_in_snippet and dom and (settings.hunter_api_key or settings.rocketreach_api_key or settings.apollo_api_key):
                    enr = await enrich_company_contacts(company_name=comp_name, domain=dom, limit=2)
                    if enr.get("ok"):
                        staged.extend(enr.get("contacts") or [])
                    elif enr.get("provider"):
                        errors.append(f"enrichment: {enr['error']}")
            return {"staged_candidates": staged, "errors": errors}

        # Type 1: lookup_hr fallback enrichment
        company = (
            state.get("raw_company_name")
            or state.get("normalized_name")
            or state.get("normalized_domain")
            or ""
        )
        domain = state.get("normalized_domain")

        enrich_resp = await enrich_company_contacts(company_name=company, domain=domain, limit=5)
        if enrich_resp.get("ok"):
            staged.extend(enrich_resp.get("contacts") or [])
        elif enrich_resp.get("error"):
            errors.append(f"enrichment: {enrich_resp['error']}")

        if not staged:
            query = f"{company} HR recruiter careers contact email"
            web_resp = await search_web(query=query, max_results=5)
            if web_resp.get("ok"):
                for item in web_resp.get("results") or []:
                    fallback_results.append(
                        {
                            "company_name": company,
                            "normalized_domain": domain,
                            "title": item.get("title"),
                            "url": item.get("url"),
                            "snippet": item.get("snippet"),
                            "source": f"web_{web_resp.get('provider')}",
                        }
                    )
                    for raw_em in EMAIL_RE.findall(str(item.get("snippet") or "")):
                        staged.append(
                            {
                                "company_name": company,
                                "normalized_domain": domain,
                                "source_url": item.get("url"),
                                "email": raw_em.lower(),
                                "email_type": "general",
                                "source": f"web_{web_resp.get('provider')}",
                                "confidence": 0.35,
                            }
                        )
                # Smart tool escalation: if snippets had no emails and Firecrawl is configured,
                # scrape the top 2 search result pages (e.g. /contact or /careers) to extract grounded emails.
                if not staged and settings.firecrawl_api_key:
                    for item in (web_resp.get("results") or [])[:2]:
                        url = str(item.get("url") or "")
                        if not url:
                            continue
                        scraped = await scrape_page_text(url)
                        if scraped.get("ok") and scraped.get("content"):
                            for raw_em in EMAIL_RE.findall(scraped["content"]):
                                staged.append(
                                    {
                                        "company_name": company,
                                        "normalized_domain": domain,
                                        "source_url": url,
                                        "email": raw_em.lower(),
                                        "email_type": "general",
                                        "source": "firecrawl_scrape",
                                        "confidence": 0.45,
                                    }
                                )
                            if staged:
                                break
                        elif scraped.get("error"):
                            errors.append(f"page_read: {scraped['error']}")
            elif web_resp.get("error"):
                errors.append(f"web_search: {web_resp['error']}")

        if domain:
            # Only the user can name a domain here, so it may fill in a missing one.
            staged = [{**c, "domain_confirmed": True} for c in staged]
        return {
            "fallback_used": True,
            "fallback_results": fallback_results,
            "staged_candidates": staged,
            "errors": errors,
        }

    async def verify_and_dedupe(state: AgentState) -> dict[str, Any]:
        """Validate email syntax, drop blocked emails, and deduplicate.

        Whether an email belongs to the company is decided when it is saved.
        """
        raw_candidates = list(state.get("staged_candidates") or [])
        if not raw_candidates:
            return {"staged_candidates": []}

        emails = [str(c.get("email") or "").strip().lower() for c in raw_candidates]
        blocked = await repo.get_blocked_set(emails)

        deduped: list[dict[str, Any]] = []
        seen_emails: set[str] = set()
        for c in raw_candidates:
            em = str(c.get("email") or "").strip().lower()
            if not em or not EMAIL_RE.fullmatch(em) or "*" in em:
                continue
            if em in blocked or em in seen_emails:
                continue
            seen_emails.add(em)
            deduped.append({**c, "email": em})

        return {"staged_candidates": deduped}

    async def upsert_db(state: AgentState) -> dict[str, Any]:
        candidates = list(state.get("staged_candidates") or [])
        if not candidates:
            return {}

        saved = await repo.upsert_discovered_records(candidates)
        merged = list(state.get("db_matches") or [])
        existing_emails = {(m.get("email") or "").lower() for m in merged if m.get("email")}
        for s in saved:
            if (s.get("email") or "").lower() not in existing_emails:
                merged.append(s)
        errors = list(state.get("errors") or [])
        rejected = len(candidates) - len(saved)
        if rejected:
            errors.append(
                f"{rejected} email{'s were' if rejected > 1 else ' was'} found but not saved: only working "
                "addresses on the company's own domain are kept. If you know the company's website, "
                "include it in your message (for example: HR for Acme, acme.com)"
            )
        return {
            "errors": errors,
            "db_matches": merged,
            "db_hit": bool(merged),
            "is_fresh": True,
            "staged_candidates": [],
        }

    builder = StateGraph(AgentState)
    builder.add_node("normalize", normalize)
    builder.add_node("db_lookup", db_lookup)
    builder.add_node("web_search", web_search)
    builder.add_node("fallback_enrich", fallback_enrich)
    builder.add_node("verify_and_dedupe", verify_and_dedupe)
    builder.add_node("upsert_db", upsert_db)

    builder.set_entry_point("normalize")
    builder.add_edge("normalize", "db_lookup")
    builder.add_conditional_edges(
        "db_lookup",
        route_after_lookup,
        {
            "web_search": "web_search",
            "fallback_enrich": "fallback_enrich",
            END: END,
        },
    )
    builder.add_edge("web_search", "fallback_enrich")
    builder.add_edge("fallback_enrich", "verify_and_dedupe")
    builder.add_edge("verify_and_dedupe", "upsert_db")
    builder.add_edge("upsert_db", END)

    return builder.compile()
