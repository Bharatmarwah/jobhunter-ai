"""Soft result filters (e.g. "tech based") applied to previously found contacts.

These helpers are deterministic and shared by the supervisor (detection), the
email worker (bulk drafting) and the sheet worker (gather_hr_rows).
"""

from __future__ import annotations

import re
from typing import Any

CANONICAL_FILTERS = ("tech", "ai")

# Tech/software industry signals. Deliberately broad because the companies table
# stores free-text categories (e.g. "Cloud Dev", "Blockchain/AI", "Voice AI / NLP").
TECH_TOKEN_RE = re.compile(
    r"\b(?:tech|technology|technologies|software|saas|ai|ml|artificial\s+intelligence|"
    r"machine\s+learning|cloud|web|dev|developer|developers|development|engineering|"
    r"engineer|data|digital|cyber|cybersecurity|computer|computers|blockchain|analytics|"
    r"automation|robotics|fintech|healthtech|insurtech|ecommerce|e-commerce|payments?|"
    r"platform|java|python|react|node|nodejs|fullstack|full-stack|backend|frontend|api|"
    r"salesforce|nlp|telecom|systems|network|networking|information\s+technology|"
    r"it\s+services|sde|devops|qa|testing|mobile|android|ios|flutter|django|fastapi|"
    r"langgraph|llm|genai|generative|hft|quant|eda|vlsi|semiconductor|embedded)\b",
    re.IGNORECASE,
)
TECH_EXACT_VALUES = {
    "it",
    "it services",
    "it company",
    "information technology",
    "information technology & services",
}

AI_TOKEN_RE = re.compile(
    r"\b(?:ai|ml|artificial\s+intelligence|machine\s+learning|nlp|llm|genai|"
    r"deep\s+learning|computer\s+vision|neural|generative)\b",
    re.IGNORECASE,
)

_FILTER_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "tech": [
        re.compile(r"\btech(?:nology)?[\s\-]*based\b", re.I),
        re.compile(r"\bbased\s+(?:on|in)\s+tech(?:nology)?\b", re.I),
        re.compile(
            r"\b(?:only|just)\s+(?:the\s+)?(?:tech(?:nology)?|software|it|saas)"
            r"(?:\s+(?:ones|companies|firms|startups))?\b",
            re.I,
        ),
        re.compile(
            r"\b(?:tech(?:nology)?|software|it|saas|dev)\s+(?:company|companies|ones|firms?|startups?|leads|contacts)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:that|which|who)\s+(?:is|are)\s+(?:in\s+)?(?:tech(?:nology)?|software|it|saas|dev)\b",
            re.I,
        ),
        re.compile(
            r"\bfilter\b[^.?!\n]*\b(?:tech(?:nology)?|software|it|saas)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:software|tech(?:nology)?|it|saas)[\s\-]+(?:based|focused|oriented|only)\b",
            re.I,
        ),
    ],
    "ai": [
        re.compile(r"\b(?:ai|ml)[\s\-]*based\b", re.I),
        re.compile(r"\bbased\s+(?:on|in)\s+(?:ai|ml)\b", re.I),
        re.compile(
            r"\b(?:only|just)\s+(?:the\s+)?(?:ai|ml)(?:\s+(?:ones|companies|firms|startups))?\b",
            re.I,
        ),
        re.compile(
            r"\b(?:ai|ml)\s+(?:company|companies|ones|firms?|startups?|leads|contacts)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:that|which|who)\s+(?:is|are)\s+(?:in\s+)?(?:ai|ml)\b",
            re.I,
        ),
        re.compile(r"\bfilter\b[^.?!\n]*\b(?:ai|ml)\b", re.I),
    ],
}


def normalize_result_filter(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    low = value.strip().lower()
    if not low or low in {"none", "null", "any", "all"}:
        return None
    for canonical in CANONICAL_FILTERS:
        if low == canonical or canonical in low:
            return canonical
    return None


def detect_result_filter(text: str | None) -> str | None:
    """Detect phrases like 'the ones that are tech based' -> 'tech'."""
    low = text or ""
    if not low:
        return None
    for canonical in ("ai", "tech"):
        if any(p.search(low) for p in _FILTER_PATTERNS[canonical]):
            return canonical
    # Bare "tech based" / "tech-based" fallback (pattern above already handles hyphen).
    return None


def _row_haystack(row: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "company_name",
        "category",
        "vertical",
        "one_liner",
        "notes",
        "title",
        "normalized_domain",
    ):
        val = row.get(key)
        if val:
            parts.append(str(val))
    for key in ("tags", "hiring_roles"):
        val = row.get(key)
        if isinstance(val, (list, tuple, set)):
            parts.extend(str(v) for v in val if v)
        elif val:
            parts.append(str(val))
    return " ".join(parts)


def _exact_match(row: dict[str, Any], allowed: set[str]) -> bool:
    for key in ("category", "vertical", "tags"):
        val = row.get(key)
        if isinstance(val, (list, tuple, set)):
            if any(str(v).strip().lower() in allowed for v in val):
                return True
        elif val and str(val).strip().lower() in allowed:
            return True
    return False


def filter_matches(
    matches: list[dict[str, Any]] | None, result_filter: str | None
) -> list[dict[str, Any]]:
    """Keep only rows whose company looks like it matches the soft filter."""
    rows = list(matches or [])
    canonical = normalize_result_filter(result_filter)
    if not canonical:
        return rows
    if canonical == "ai":
        return [r for r in rows if AI_TOKEN_RE.search(_row_haystack(r))]
    return [
        r
        for r in rows
        if TECH_TOKEN_RE.search(_row_haystack(r)) or _exact_match(r, TECH_EXACT_VALUES)
    ]
