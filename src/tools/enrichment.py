"""Timeout-guarded contact enrichment wrapper (RocketReach / Hunter).

Strictly grounded: only returns emails returned verbatim by configured APIs.
Never fabricates or guesses email addresses.
"""

from __future__ import annotations

from typing import Any

from src import web_text
from src.db.config import settings
from src.tools.http_client import describe_error, get_http_client


async def enrich_company_contacts(
    company_name: str,
    domain: str | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Lookup HR/recruiter contacts via Hunter or RocketReach if configured."""
    client = get_http_client()

    if settings.hunter_api_key and domain:
        try:
            resp = await client.get(
                "https://api.hunter.io/v2/domain-search",
                params={
                    "domain": domain,
                    "api_key": settings.hunter_api_key,
                    "limit": limit,
                },
            )
            resp.raise_for_status()
            data = web_text.clean(resp.json()).get("data", {})
            contacts = []
            for item in data.get("emails", []):
                email = (item.get("value") or "").strip().lower()
                if not email or "@" not in email:
                    continue
                full_name = " ".join(
                    p for p in [item.get("first_name"), item.get("last_name")] if p
                ).strip() or None
                contacts.append(
                    {
                        "company_name": company_name,
                        "normalized_domain": domain,
                        "email": email,
                        "full_name": full_name,
                        "title": item.get("position") or None,
                        "email_type": "hr_direct" if full_name else "general",
                        "linkedin_url": item.get("linkedin") or None,
                        "source": "hunter_enrichment",
                        "confidence": min(0.95, float(item.get("confidence", 60)) / 100.0),
                    }
                )
            return {"ok": True, "provider": "hunter", "contacts": contacts, "error": None}
        except Exception as exc:
            return {"ok": False, "provider": "hunter", "contacts": [], "error": describe_error("hunter", exc)}

    if settings.rocketreach_api_key:
        try:
            payload: dict[str, Any] = {
                "query": {
                    "current_employer": [company_name],
                    "current_title": ["Recruiter", "Talent Acquisition", "HR"],
                },
                "page_size": limit,
            }
            resp = await client.post(
                "https://api.rocketreach.co/api/v2/search",
                headers={"Api-Key": settings.rocketreach_api_key},
                json=payload,
            )
            resp.raise_for_status()
            data = web_text.clean(resp.json())
            contacts = []
            for prof in data.get("profiles", []):
                emails = prof.get("emails") or []
                email = None
                for e in emails:
                    val = e.get("email") if isinstance(e, dict) else e
                    if val and "@" in str(val):
                        email = str(val).strip().lower()
                        break
                if not email:
                    continue
                contacts.append(
                    {
                        "company_name": company_name,
                        "normalized_domain": domain,
                        "email": email,
                        "full_name": prof.get("name") or None,
                        "title": prof.get("current_title") or None,
                        "email_type": "hr_direct",
                        "linkedin_url": prof.get("linkedin_url") or None,
                        "source": "rocketreach_enrichment",
                        "confidence": 0.70,
                    }
                )
            return {"ok": True, "provider": "rocketreach", "contacts": contacts, "error": None}
        except Exception as exc:
            return {"ok": False, "provider": "rocketreach", "contacts": [], "error": describe_error("rocketreach", exc)}

    if settings.apollo_api_key:
        try:
            payload: dict[str, Any] = {
                "person_titles": ["Recruiter", "Talent Acquisition", "HR", "Founder", "CEO"],
                "page": 1,
                "per_page": limit,
            }
            if domain:
                payload["q_organization_domains_list"] = [domain]
            else:
                payload["q_organization_name"] = company_name
            resp = await client.post(
                "https://api.apollo.io/api/v1/mixed_people/api_search",
                headers={"X-Api-Key": settings.apollo_api_key, "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            data = web_text.clean(resp.json())
            contacts = []
            for person in data.get("people", []):
                email = (person.get("email") or "").strip().lower()
                if not email or "@" not in email or "*" in email:
                    continue
                contacts.append(
                    {
                        "company_name": company_name,
                        "normalized_domain": domain,
                        "email": email,
                        "full_name": person.get("name") or None,
                        "title": person.get("title") or None,
                        "email_type": "hr_direct",
                        "linkedin_url": person.get("linkedin_url") or None,
                        "source": "apollo_enrichment",
                        "confidence": 0.72,
                    }
                )
            return {"ok": True, "provider": "apollo", "contacts": contacts, "error": None}
        except Exception as exc:
            return {"ok": False, "provider": "apollo", "contacts": [], "error": describe_error("apollo", exc)}

    return {
        "ok": False,
        "provider": None,
        "contacts": [],
        "error": "No enrichment API key configured (set HUNTER_API_KEY, ROCKETREACH_API_KEY, or APOLLO_API_KEY in .env).",
    }
