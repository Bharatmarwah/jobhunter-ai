"""Async PostgreSQL repository for companies, contacts, and suppressed_emails.

Acquires and releases a pooled connection per method call so no connection is
ever held across LLM calls, external HTTP requests, or HITL interrupts.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

from psycopg import DataError
from psycopg.errors import ProgramLimitExceeded, UniqueViolation
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from src import web_text
from src.db.config import settings
from src.email_policy import belongs_to, email_domain, has_mx, rejection_reason

logger = logging.getLogger(__name__)

MAX_EMAIL_LENGTH = 254

LEGAL_SUFFIX_RE = re.compile(
    r"\b(?:private limited|pvt ltd|pvt limited|inc|llc|corp|corporation|ltd|limited|llp)\b"
)
DELHI_NCR_RE = re.compile(
    r"\b(?:delhi\s*ncr|greater\s+noida|new\s*delhi|delhii?|noidaa?|nodia|gurugram|gurugraam|gurugurom|"
    r"gurugrm|gurugran|gurgoan|gurgaon|faridabad|ghaziabad|ncr)\b",
    re.IGNORECASE,
)
NCR_PLACES = {"delhi", "dilli", "ncr", "noida", "gurugram", "gurgaon", "faridabad", "ghaziabad"}
# Other names people use for a city -> the name stored in companies.region.
CITY_ALIASES = {
    "allahabad": "prayagraj",
    "bangalore": "bengaluru",
    "baroda": "vadodara",
    "blr": "bengaluru",
    "bombay": "mumbai",
    "calcutta": "kolkata",
    "madras": "chennai",
    "hyd": "hyderabad",
    "mysore": "mysuru",
    "poona": "pune",
    "trivandrum": "thiruvananthapuram",
    "vizag": "visakhapatnam",
}
ALLOWED_EMAIL_TYPES = {
    "general",
    "contact",
    "careers",
    "hr_direct",
    "founder",
    "sales",
    "support",
    "other",
}


def normalize_company_name(name: str | None) -> str | None:
    if not name:
        return None
    s = re.sub(r"[^a-z0-9\s]", " ", name.lower())
    s = re.sub(r"\s+", " ", s).strip()
    prev = None
    while prev != s:
        prev = s
        s = LEGAL_SUFFIX_RE.sub(" ", s)
        s = re.sub(r"\s+", " ", s).strip()
    return s or None


def normalize_domain(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.strip().lower()
    if not raw:
        return None
    if "@" in raw and "://" not in raw and "/" not in raw:
        host = raw.rsplit("@", 1)[-1].strip()
    else:
        candidate = raw if "://" in raw else f"http://{raw}"
        try:
            host = (urlparse(candidate).hostname or "").strip().lower()
        except ValueError:
            return None
    if host.startswith("www."):
        host = host[4:]
    host = host.rstrip(".")
    return host if "." in host and " " not in host else None


def normalize_region(region: str | None) -> str | None:
    if not region:
        return None
    cleaned = region.strip().lower()
    if not cleaned:
        return None
    if DELHI_NCR_RE.search(cleaned):
        return "delhi ncr"
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return CITY_ALIASES.get(cleaned, cleaned)


def _safe_email_type(value: str | None) -> str:
    low = (value or "hr_direct").strip().lower()
    if low in ALLOWED_EMAIL_TYPES:
        return low
    if "founder" in low or "ceo" in low:
        return "founder"
    if "career" in low or "job" in low:
        return "careers"
    if "hr" in low or "talent" in low or "recruit" in low or "people" in low:
        return "hr_direct"
    if "contact" in low:
        return "contact"
    return "general"


# Contacts nobody may be shown or drafted to. Applies to the address, so an email that
# bounced at one company is also hidden where it is listed under another.
NOT_BLOCKED_SQL = """
    NOT EXISTS (
        SELECT 1 FROM suppressed_emails se
        WHERE LOWER(se.email) = LOWER(ct.email)
    )
    AND NOT EXISTS (
        SELECT 1 FROM contacts dead
        WHERE dead.email = ct.email
          AND dead.verification_status IN ('bounced', 'invalid')
    )
"""


class OutreachRepository:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        has_mx: Callable[[str], Awaitable[bool | None]] = has_mx,
    ) -> None:
        self._pool = pool
        self._has_mx = has_mx

    async def ensure_schema(self) -> None:
        """Add last_checked_at TTL tracking columns idempotently."""
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "ALTER TABLE companies ADD COLUMN IF NOT EXISTS last_checked_at TIMESTAMPTZ;"
                )
                await cur.execute(
                    "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS last_checked_at TIMESTAMPTZ;"
                )
                await cur.execute(
                    "UPDATE companies SET last_checked_at = COALESCE(last_checked_at, updated_at, NOW()) WHERE last_checked_at IS NULL;"
                )
                await cur.execute(
                    "UPDATE contacts SET last_checked_at = COALESCE(last_checked_at, updated_at, NOW()) WHERE last_checked_at IS NULL;"
                )
            await conn.commit()

    async def lookup_hr(
        self,
        normalized_domain: str | None = None,
        normalized_name: str | None = None,
        limit: int = 10,
        ttl_days: int | None = None,
    ) -> list[dict[str, Any]]:
        """Tiered lookup: exact domain -> exact normalized_name -> pg_trgm >= 0.35.

        Always excludes suppressed, bounced and invalid contacts, and computes TTL freshness via last_checked_at.
        """
        dom = normalize_domain(normalized_domain)
        name = normalize_company_name(normalized_name)
        if not dom and not name:
            return []

        effective_ttl = ttl_days if ttl_days is not None else settings.contact_ttl_days

        base_select = """
            SELECT
                c.id AS company_id,
                c.name AS company_name,
                c.normalized_name,
                c.normalized_domain,
                c.website,
                c.career_page_url,
                c.region,
                c.yc_batch,
                c.tags,
                c.one_liner,
                c.notes,
                c.hiring_roles,
                ct.id AS contact_id,
                ct.email,
                ct.full_name,
                ct.title,
                ct.email_type,
                ct.linkedin_url,
                ct.source,
                ct.confidence::float8 AS confidence,
                ct.verification_status,
                COALESCE(ct.last_checked_at, ct.updated_at)::text AS last_checked_at,
                (COALESCE(ct.last_checked_at, ct.updated_at) >= NOW() - make_interval(days => %s)) AS is_fresh,
                {score_expr} AS match_score,
                {tier_expr} AS match_tier
            FROM companies c
            INNER JOIN contacts ct ON ct.company_id = c.id
            WHERE {where_clause}
              AND {not_blocked}
            ORDER BY
                {order_extra}
                CASE ct.email_type
                    WHEN 'hr_direct' THEN 1
                    WHEN 'founder' THEN 2
                    WHEN 'careers' THEN 3
                    WHEN 'contact' THEN 4
                    ELSE 5
                END,
                ct.confidence DESC,
                ct.id ASC
            LIMIT %s
        """

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                # Tier 1: exact normalized_domain
                if dom:
                    q = base_select.format(
                        score_expr="1.0::float8",
                        tier_expr="'exact_domain'",
                        where_clause="c.normalized_domain = %s",
                        not_blocked=NOT_BLOCKED_SQL,
                        order_extra="",
                    )
                    await cur.execute(q, (effective_ttl, dom, limit))
                    rows = await cur.fetchall()
                    if rows:
                        return list(rows)

                # Tier 2: exact normalized_name
                if name:
                    q = base_select.format(
                        score_expr="1.0::float8",
                        tier_expr="'exact_name'",
                        where_clause="c.normalized_name = %s",
                        not_blocked=NOT_BLOCKED_SQL,
                        order_extra="",
                    )
                    await cur.execute(q, (effective_ttl, name, limit))
                    rows = await cur.fetchall()
                    if rows:
                        return list(rows)

                    # Tier 3: pg_trgm similarity. Multi-word names need a stricter match
                    # (0.5) so unrelated firms like "SaHind Tech" don't shadow "Sysmind Tech";
                    # single long tokens allow one typo (0.4) e.g. "stipe" -> "stripe".
                    trgm_threshold = 0.4 if (len(name.split()) == 1 and len(name) >= 5) else 0.5
                    q = base_select.format(
                        score_expr="similarity(c.normalized_name, %s)::float8",
                        tier_expr="'trgm_similarity'",
                        where_clause="similarity(c.normalized_name, %s) >= %s",
                        not_blocked=NOT_BLOCKED_SQL,
                        order_extra="similarity(c.normalized_name, %s) DESC, ",
                    )
                    await cur.execute(
                        q, (effective_ttl, name, name, trgm_threshold, name, limit)
                    )
                    rows = await cur.fetchall()
                    if rows:
                        return list(rows)

        return []

    async def discover_by_region(
        self,
        region: str | None = None,
        tag: str | None = None,
        role_keywords: list[str] | None = None,
        limit_companies: int = 15,
        limit_contacts_per_company: int = 3,
    ) -> list[dict[str, Any]]:
        """Batched CTE + ROW_NUMBER() query returning companies and their usable contacts."""
        norm_region = normalize_region(region)
        norm_tag = tag.strip().lower() if tag and tag.strip() else None
        keywords = list(dict.fromkeys(kw.strip().lower() for kw in (role_keywords or []) if kw and kw.strip()))

        where_parts: list[str] = []
        params: list[Any] = []

        if norm_region:
            if norm_region == "delhi ncr":
                where_parts.append(
                    "(c.region = %s OR COALESCE(c.location, '') ~* %s OR COALESCE(c.notes, '') ~* %s)"
                )
                ncr_regex = (
                    r"\m(?:delhi|new\s*delhi|noida|nodia|greater\s+noida|gurugram|gurgaon|"
                    r"gurugurom|gurugrm|gurgoan|faridabad|ghaziabad)\M"
                )
                params.extend([norm_region, ncr_regex, ncr_regex])
            else:
                where_parts.append(
                    "(c.region = %s OR c.location ILIKE %s OR COALESCE(c.notes, '') ILIKE %s)"
                )
                params.extend([norm_region, f"%{norm_region}%", f"%{norm_region}%"])
        if norm_tag:
            where_parts.append("%s = ANY(c.tags)")
            params.append(norm_tag)
        if keywords:
            kw_clauses = []
            for kw in keywords:
                # Every word must match: "react native" is not any company with "native" in it.
                word_clauses = []
                for word in kw.split():
                    word_clauses.append(
                        "(COALESCE(c.category, '') ILIKE %s OR COALESCE(c.vertical, '') ILIKE %s "
                        "OR COALESCE(c.one_liner, '') ILIKE %s OR COALESCE(c.notes, '') ILIKE %s "
                        "OR array_to_string(c.hiring_roles, ' ') ILIKE %s "
                        "OR EXISTS (SELECT 1 FROM contacts k WHERE k.company_id = c.id AND COALESCE(k.title, '') ILIKE %s))"
                    )
                    params.extend([f"%{word}%"] * 6)
                kw_clauses.append("(" + " AND ".join(word_clauses) + ")")
            where_parts.append("(" + " OR ".join(kw_clauses) + ")")

        where_sql = " AND ".join(where_parts) if where_parts else "TRUE"

        sql = f"""
            WITH matched_companies AS (
                SELECT
                    c.id, c.name, c.normalized_name, c.normalized_domain,
                    c.website, c.career_page_url, c.region, c.location,
                    c.category, c.vertical, c.yc_batch, c.tags, c.entry_level,
                    c.one_liner, c.notes, c.hiring_roles
                FROM companies c
                WHERE {where_sql}
                ORDER BY
                    (c.career_page_url IS NOT NULL) DESC,
                    ('yc' = ANY(c.tags)) DESC,
                    c.id ASC
                LIMIT %s
            ),
            ranked_contacts AS (
                SELECT
                    mc.id AS company_id,
                    mc.name AS company_name,
                    mc.normalized_name,
                    mc.normalized_domain,
                    mc.website,
                    mc.career_page_url,
                    mc.region,
                    mc.location,
                    mc.category,
                    mc.vertical,
                    mc.yc_batch,
                    mc.tags,
                    mc.entry_level,
                    mc.one_liner,
                    mc.notes,
                    mc.hiring_roles,
                    ct.id AS contact_id,
                    ct.email,
                    ct.full_name,
                    ct.title,
                    ct.email_type,
                    ct.linkedin_url,
                    ct.source,
                    ct.confidence::float8 AS confidence,
                    ct.verification_status,
                    ROW_NUMBER() OVER (
                        PARTITION BY mc.id
                        ORDER BY
                            CASE ct.email_type
                                WHEN 'hr_direct' THEN 1
                                WHEN 'founder' THEN 2
                                WHEN 'careers' THEN 3
                                WHEN 'contact' THEN 4
                                ELSE 5
                            END,
                            ct.confidence DESC NULLS LAST,
                            ct.id ASC
                    ) AS rn
                FROM matched_companies mc
                LEFT JOIN contacts ct
                    ON ct.company_id = mc.id
                   AND {NOT_BLOCKED_SQL}
            )
            SELECT
                company_id, company_name, normalized_name, normalized_domain,
                website, career_page_url, region, location, category, vertical,
                yc_batch, tags, entry_level, one_liner, notes, hiring_roles,
                contact_id, email, full_name,
                title, email_type, linkedin_url, source, confidence, verification_status
            FROM ranked_contacts
            WHERE contact_id IS NULL OR rn <= %s
            ORDER BY company_id ASC, rn ASC
        """
        params.extend([limit_companies, limit_contacts_per_company])

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, params)
                return list(await cur.fetchall())

    async def upsert_discovered_records(
        self, records: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Idempotently upsert companies then contacts; quarantine emails that fail the policy.

        A record's normalized_domain must be the company's own domain, never a guess from
        the email or from a page about the company. Optional keys: company_id when the company is
        already known, domain_confirmed when the user named the domain, and source_url.

        Returns only the saved records, with their company_id.
        """
        if not records:
            return []

        # A lone surrogate or NUL would make Postgres reject the whole request.
        candidates = web_text.clean(records)
        for rec in candidates:
            rec["email"] = str(rec.get("email") or "").strip().lower()
        candidates = [r for r in candidates if "@" in r["email"] and len(r["email"]) <= MAX_EMAIL_LENGTH]
        emails = [r["email"] for r in candidates]
        blocked = await self.get_blocked_set(emails)
        # DNS lookups happen before a connection is taken from the pool.
        domains = sorted({email_domain(e) for e in emails})
        mx = dict(zip(domains, await asyncio.gather(*(self._has_mx(d) for d in domains))))

        saved: list[dict[str, Any]] = []
        async with self._pool.connection() as conn:
            for rec in candidates:
                if rec["email"] in blocked:
                    continue
                # One transaction per record: a bad one cannot undo the others, and no two
                # requests can deadlock by saving the same companies in a different order.
                for attempt in range(2):
                    try:
                        async with conn.transaction(), conn.cursor() as cur:
                            row = await self._save_record(cur, rec, mx[email_domain(rec["email"])])
                        if row:
                            saved.append(row)
                    except UniqueViolation:
                        # Another request just gave a company this domain; look again.
                        if attempt == 0:
                            continue
                        logger.warning("Skipped a record from %s: still conflicting", rec.get("source"))
                    except (DataError, ProgramLimitExceeded) as exc:
                        logger.warning(
                            "Skipped a record from %s: %s", rec.get("source"), type(exc).__name__
                        )
                    break
        return saved

    async def _save_record(
        self, cur: Any, rec: dict[str, Any], mx: bool | None
    ) -> dict[str, Any] | None:
        """Save one record, or quarantine it and return None."""
        email = rec["email"]
        company_name = (rec.get("company_name") or "").strip()
        norm_name = normalize_company_name(rec.get("normalized_name") or company_name)
        norm_dom = normalize_domain(rec.get("normalized_domain"))
        company = await self._find_company(cur, rec, norm_name, norm_dom)
        company_id: int | None = company["id"] if company else None
        if company and company["normalized_domain"]:
            norm_dom = company["normalized_domain"]
        elif company and not rec.get("domain_confirmed"):
            norm_dom = None

        reason = rejection_reason(email, norm_dom, mx)
        if reason:
            await self._quarantine(cur, rec, email, reason, company_id, norm_dom)
            return None

        if not company_name:
            company_name = norm_dom
        if not norm_name:
            norm_name = normalize_company_name(company_name) or company_name.lower()

        website = rec.get("website") or f"https://{norm_dom}"
        region = normalize_region(rec.get("region"))
        source = str(rec.get("source") or "fallback_enrichment")
        tags = [t.strip().lower() for t in (rec.get("tags") or []) if t and t.strip()]

        if company_id is None:
            await cur.execute(
                """
                INSERT INTO companies (
                    name, normalized_name, domain, normalized_domain,
                    website, career_page_url, region, tags, source, last_checked_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::TEXT[], %s, NOW())
                ON CONFLICT (normalized_domain)
                    WHERE normalized_domain IS NOT NULL AND normalized_domain <> ''
                    DO UPDATE SET updated_at = NOW(), last_checked_at = NOW()
                RETURNING id
                """,
                (
                    company_name,
                    norm_name,
                    norm_dom,
                    norm_dom,
                    website,
                    rec.get("career_page_url"),
                    region,
                    tags,
                    source,
                ),
            )
            company_id = int((await cur.fetchone())["id"])
        else:
            await cur.execute(
                """
                UPDATE companies SET
                    domain            = COALESCE(NULLIF(companies.domain, ''), %s),
                    normalized_domain = COALESCE(NULLIF(companies.normalized_domain, ''), %s),
                    website         = COALESCE(companies.website, %s),
                    career_page_url = COALESCE(companies.career_page_url, %s),
                    region          = COALESCE(companies.region, %s),
                    last_checked_at = NOW(),
                    tags = ARRAY(
                        SELECT DISTINCT x
                        FROM unnest(COALESCE(companies.tags, '{}'::TEXT[]) || %s::TEXT[]) AS t(x)
                        WHERE x IS NOT NULL AND x <> ''
                        ORDER BY x
                    )
                WHERE id = %s
                """,
                (
                    norm_dom,
                    norm_dom,
                    website,
                    rec.get("career_page_url"),
                    region,
                    tags,
                    company_id,
                ),
            )

        confidence = max(0.0, min(1.0, float(rec.get("confidence", 0.40))))
        email_type = _safe_email_type(rec.get("email_type"))

        await cur.execute(
            """
            INSERT INTO contacts (
                company_id, email, full_name, title, email_type,
                linkedin_url, source, confidence, verification_status, notes, last_checked_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'unverified', %s, NOW())
            ON CONFLICT (company_id, email) DO UPDATE SET
                full_name    = COALESCE(NULLIF(contacts.full_name, ''), EXCLUDED.full_name),
                title        = COALESCE(NULLIF(contacts.title, ''), EXCLUDED.title),
                linkedin_url = COALESCE(NULLIF(contacts.linkedin_url, ''), EXCLUDED.linkedin_url),
                notes = COALESCE(contacts.notes, EXCLUDED.notes),
                last_checked_at = NOW()
            RETURNING id
            """,
            (
                company_id,
                email,
                rec.get("full_name"),
                rec.get("title"),
                email_type,
                rec.get("linkedin_url"),
                source,
                confidence,
                rec.get("notes"),
            ),
        )
        ret_row = await cur.fetchone()
        return {
            "company_id": company_id,
            "company_name": company_name,
            "normalized_name": norm_name,
            "normalized_domain": norm_dom,
            "website": website,
            "region": region,
            "contact_id": int(ret_row["id"]) if ret_row else None,
            "email": email,
            "full_name": rec.get("full_name"),
            "title": rec.get("title"),
            "email_type": email_type,
            "linkedin_url": rec.get("linkedin_url"),
            "source": source,
            "confidence": confidence,
            "verification_status": "unverified",
        }

    async def _find_company(
        self, cur: Any, rec: dict[str, Any], norm_name: str | None, norm_dom: str | None
    ) -> dict[str, Any] | None:
        """Match by known id, then domain, then name.

        Two companies may share a name, but only the user can say so (domain_confirmed).
        Otherwise the stored company is returned and its own domain decides.
        """
        query = "SELECT id, normalized_domain FROM companies WHERE {} ORDER BY id LIMIT 1"
        if rec.get("company_id"):
            await cur.execute(query.format("id = %s"), (rec["company_id"],))
            return await cur.fetchone()
        if norm_dom:
            await cur.execute(query.format("normalized_domain = %s"), (norm_dom,))
            if row := await cur.fetchone():
                return row
        if not norm_name:
            return None
        await cur.execute(query.format("normalized_name = %s"), (norm_name,))
        row = await cur.fetchone()
        known = row and row["normalized_domain"]
        if known and norm_dom and rec.get("domain_confirmed") and not belongs_to(norm_dom, known):
            return None
        return row

    async def _quarantine(
        self,
        cur: Any,
        rec: dict[str, Any],
        email: str,
        reason: str,
        company_id: int | None,
        company_domain: str | None,
    ) -> None:
        """Record a rejected email once per page and reason."""
        # The table is unique on (source_file, row_number, reason) and row_number is always 0
        # for web data, so the hash keeps two rejects from the same page apart.
        digest = hashlib.sha256(email.encode()).hexdigest()[:12]
        source = str(rec.get("source_url") or rec.get("source") or "unknown")
        # Postgres cannot index very long text; the full URL stays in the payload.
        source = source.encode()[:1000].decode(errors="ignore")
        payload = {**rec, "email": email, "company_id": company_id, "company_domain": company_domain}
        await cur.execute(
            """
            INSERT INTO import_quarantine (source_file, row_number, reason, raw_payload)
            VALUES (%s, 0, %s, %s)
            ON CONFLICT (source_file, row_number, reason) DO NOTHING
            """,
            (source, f"{reason}:{digest}", Jsonb(payload)),
        )

    async def suppress_email(
        self,
        email: str,
        reason: str = "manual_suppression",
        source_file: str = "agent_api",
    ) -> dict[str, Any]:
        cleaned = email.strip().lower()
        if not cleaned or "@" not in cleaned:
            raise ValueError(f"Invalid email address: {email!r}")

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO suppressed_emails (email, source_file, reason)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (email) DO UPDATE SET
                        reason = COALESCE(EXCLUDED.reason, suppressed_emails.reason),
                        source_file = COALESCE(EXCLUDED.source_file, suppressed_emails.source_file)
                    RETURNING id, email, source_file, reason, created_at
                    """,
                    (cleaned, source_file, reason),
                )
                row = await cur.fetchone()
            await conn.commit()
        return dict(row) if row else {"email": cleaned, "reason": reason}

    async def get_blocked_set(self, emails: list[str]) -> set[str]:
        """The given emails that are suppressed, bounced or invalid."""
        normalized = sorted({e.strip().lower() for e in emails if e and "@" in e})
        if not normalized:
            return set()
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT LOWER(email) AS email FROM suppressed_emails WHERE LOWER(email) = ANY(%s)
                    UNION
                    SELECT email FROM contacts
                    WHERE email = ANY(%s) AND verification_status IN ('bounced', 'invalid')
                    """,
                    (normalized, normalized),
                )
                rows = await cur.fetchall()
        return {str(r["email"]) for r in rows}

    async def without_blocked(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop rows whose email is suppressed, bounced or invalid; keep rows without one."""
        blocked = await self.get_blocked_set([r.get("email") or "" for r in rows])
        return [r for r in rows if (r.get("email") or "").strip().lower() not in blocked]

    async def is_email_blocked(self, email: str) -> bool:
        return email.strip().lower() in await self.get_blocked_set([email])
