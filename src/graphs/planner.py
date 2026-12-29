"""Reads the user's message with the LLM, then checks the answer against the message.

The LLM gets the message exactly as typed and does the spelling correction. Code never
rewrites the message; it only refuses names, places and addresses the user did not give.
"""

from __future__ import annotations

import json
import logging
import re
from difflib import SequenceMatcher
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from src.config import ainvoke_llm
from src.db.repositories.outreach_repo import CITY_ALIASES, DELHI_NCR_RE, NCR_PLACES, normalize_region

logger = logging.getLogger(__name__)

VALID_INTENTS = {"lookup_hr", "discover_companies", "draft_email", "manage_sheet", "general"}

SYSTEM_PROMPT = """\
You read messages for a job-hunting assistant and return what the user wants as JSON.

Messages are typed quickly. Expect typos, missing words, odd grammar and Hindi mixed with \
English. Work out what the person means and write names, places and roles with correct \
spelling. Copy initials (TCS stays TCS), email addresses and website domains exactly as typed.

intents, in the order they should run:
- lookup_hr: contacts (HR, recruiter, founder) at one company the user names
- discover_companies: find companies, their HR contacts, or jobs by place, industry, role or YC
- draft_email: write a new email or change the current draft
- manage_sheet: put contacts into a Google Sheet
- general: greetings, thanks, questions about the assistant, anything else
Include only what was asked for. HR "in a city" or "of tech companies" names no company, so it \
is discover_companies. A job or skill, such as "web development", is never a company.

Return ONLY this JSON:
{"intents": [...],
 "raw_company_name": the company the user named, or null. "them", "tech company" and similar are null,
 "company_as_typed": the exact words in the message that name that company, or null,
 "normalized_domain": a website the user typed for that company, or null,
 "region": the one city, area, state or country the user named (the first if several), or null,
 "region_as_typed": the exact words in the message that name that place, or null,
 "role_keywords": [jobs or skills, such as "react native"]; not hr, recruiter or industries,
 "result_filter": "tech" for tech, IT or software companies, "ai" for AI companies, else null,
 "tag": "yc" if the user asks for Y Combinator companies, "entry_level" if for freshers or interns, else null,
 "recipient_email": an address the user typed, or null,
 "target_count": how many companies the user asked for, or null,
 "draft_all": true only if the user wants emails to all the contacts found earlier,
 "is_revision": true only if the user wants to change the current draft; false if it is for someone else}

Earlier messages are given only to help you understand a follow-up, a correction or an answer \
to a question. If the new message is a complete request of its own, ignore them.

Examples:
"need recruters of zomto" -> {"intents": ["lookup_hr"], "raw_company_name": "Zomato", "company_as_typed": "zomto"}
"hr list of softwre compnies in jaypur" -> {"intents": ["discover_companies"], "region": "Jaipur", "region_as_typed": "jaypur", "result_filter": "tech"}
"any java opening pune?" -> {"intents": ["discover_companies"], "region": "Pune", "region_as_typed": "pune", "role_keywords": ["java"]}
"swiggy ka hr do aur mail likh do" -> {"intents": ["lookup_hr", "draft_email"], "raw_company_name": "Swiggy", "company_as_typed": "swiggy"}
"""

# Words that make up "tech company", "all the companies" and so on, but no company's name.
_NOT_A_NAME = set(
    "a all an and any are at based by companies company contact contacts details dev development email "
    "emails employer employers find firm firms for from hiring hr hrs in is it its job jobs list me my of "
    "on one ones organisation organization other recruiter recruiters result results role roles same "
    "software startup startups tech technology that the their them these they this those to web which "
    "with you".split()
)
_TAG_EVIDENCE = {
    "yc": re.compile(r"\byc\b|combinator", re.I),
    "entry_level": re.compile(r"\b(?:fresh|entry|junior|intern|graduate|trainee)", re.I),
}


def parse_json_object(raw: str) -> dict[str, Any] | None:
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end < start:
        return None
    try:
        parsed = json.loads(raw[start : end + 1], strict=False)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def read_message(text: str, context: list[str]) -> dict[str, Any] | None:
    """The LLM's reading of the message, or None if it gave no usable answer."""
    prompt = f"New message: {text}"
    if context:
        prompt = "\n".join(["Earlier in this conversation:", *(f"- {c}" for c in context), "", prompt])
    try:
        resp = await ainvoke_llm([SystemMessage(SYSTEM_PROMPT), HumanMessage(prompt)])
    except Exception as exc:
        # The message itself is private, so only the kind of failure is logged.
        logger.warning("The LLM could not read the message (%s); using simple rules.", type(exc).__name__)
        return None
    if resp is None:
        return None
    reading = parse_json_object(resp.text if isinstance(resp.text, str) else resp.text())
    intents = (reading or {}).get("intents")
    if isinstance(intents, str):
        intents = [intents]
    names = [str(i).strip().lower() for i in intents] if isinstance(intents, list) else []
    valid = [i for i in dict.fromkeys(names) if i in VALID_INTENTS]
    if not valid:
        logger.warning("The LLM's reading had no valid intent; using simple rules.")
        return None
    return {**reading, "intents": valid}


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


def _alike(a: str, b: str) -> bool:
    """Same word, allowing for a typo. Short words must match exactly."""
    if a == b:
        return True
    return min(len(a), len(b)) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.72


def is_filler_name(name: str | None) -> bool:
    """True for "tech company" or "the other one"; False for "Contact Energy"."""
    return all(w in _NOT_A_NAME for w in _words(name or ""))


def _quoted(quote: str | None, text: str) -> bool:
    """True when the LLM's quote really is in the message and says something."""
    words = " ".join((quote or "").lower().split())
    return bool(words) and not is_filler_name(words) and words in " ".join(text.lower().split())


def names_company(name: str, quote: str | None, text: str) -> bool:
    """True when the user wrote this company, in any spelling the LLM can point to."""
    if _quoted(quote, text):
        return True
    wanted, typed = _words(name), _words(text)
    if not wanted:
        return False
    # "make my trip" for MakeMyTrip.
    joined = "".join(wanted)
    for size in range(1, 6):
        for i in range(len(typed) - size + 1):
            if _alike(joined, "".join(typed[i : i + size])):
                return True
    telling = [w for w in wanted if w not in _NOT_A_NAME] or wanted
    return any(_alike(telling[0], t) for t in typed)


def typed_initials(name: str, quote: str | None) -> str | None:
    """"TCS" when the user typed that for Tata Consultancy Services, else None."""
    initials = "".join(w[0] for w in _words(name))
    if quote and len(initials) > 1 and "".join(_words(quote)) == initials:
        return quote.strip().upper()
    return None


def names_place(place: str, quote: str | None, text: str) -> bool:
    """True when the user wrote this place, in any spelling the LLM can point to."""
    if _quoted(quote, text):
        return True
    region = normalize_region(place) or ""
    if DELHI_NCR_RE.search(text) and region == "delhi ncr":
        return True
    spellings = set(_words(f"{place} {region}"))
    spellings |= {alias for alias, city in CITY_ALIASES.items() if city == region}
    if region == "delhi ncr":
        spellings |= NCR_PLACES
    return any(_alike(s, t) for s in spellings for t in _words(text))


def supported_tag(tag: str | None, text: str) -> str | None:
    """Only two tags exist in the database; any other would match nothing."""
    evidence = _TAG_EVIDENCE.get((tag or "").strip().lower())
    return tag.strip().lower() if evidence and evidence.search(text) else None
