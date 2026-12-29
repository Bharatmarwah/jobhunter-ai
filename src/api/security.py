"""API authentication: the server decides the user, never the request body.

With API_TOKENS set, every call needs "Authorization: Bearer <token>" and the token
decides the user. Without it, only development works, and only from this computer.
"""

from __future__ import annotations

import hmac
import ipaddress
import re
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Header, HTTPException, Query, Request

from src.db.config import settings

LOCAL_USER = "default"
MIN_TOKEN_LENGTH = 32
USER_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}")


def is_development() -> bool:
    return settings.app_env.strip().lower() == "development"


def load_tokens() -> dict[str, str]:
    """Parse API_TOKENS into {token: user_id}. Errors never include a token."""
    tokens: dict[str, str] = {}
    for number, entry in enumerate(filter(None, map(str.strip, settings.api_tokens.split(","))), 1):
        user_id, _, token = (part.strip() for part in entry.partition(":"))
        if not USER_ID_RE.fullmatch(user_id):
            raise RuntimeError(f"API_TOKENS entry {number} needs the form user:token.")
        if len(token) < MIN_TOKEN_LENGTH:
            raise RuntimeError(
                f"API_TOKENS entry {number}: the token needs {MIN_TOKEN_LENGTH} or more characters."
            )
        if token in tokens:
            raise RuntimeError(f"API_TOKENS entry {number} repeats another user's token.")
        tokens[token] = user_id
    return tokens


def check_auth_config() -> None:
    """Fail at startup rather than run an open API."""
    if not load_tokens() and not is_development():
        raise RuntimeError("API_TOKENS must be set when APP_ENV is not development.")


def _is_loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def _hostname(origin: str) -> str | None:
    try:
        return urlsplit(origin).hostname
    except ValueError:
        return None


def _is_local_request(request: Request) -> bool:
    """From this computer, and not sent by some other website open in its browser."""
    origin = request.headers.get("origin")
    return (
        _is_loopback(request.client.host if request.client else None)
        and _is_loopback(request.url.hostname)
        and (origin is None or _is_loopback(_hostname(origin)))
    )


def _authenticate(request: Request, authorization: str | None) -> str:
    tokens = load_tokens()
    if tokens:
        scheme, _, given = (authorization or "").partition(" ")
        if scheme.lower() == "bearer":
            for token, user_id in tokens.items():
                if hmac.compare_digest(token.encode(), given.strip().encode()):
                    return user_id
    elif is_development() and _is_local_request(request):
        return LOCAL_USER
    raise HTTPException(
        status_code=401,
        detail="Missing or invalid API token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def refuse_other_user(user_id: str, claimed: str | None) -> None:
    """Requests may still name a user, but only the one they are authenticated as."""
    if claimed and claimed.strip() and claimed.strip() != user_id:
        raise HTTPException(status_code=403, detail="user_id does not match the API token.")


async def current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    user_id: str | None = Query(default=None),
    x_user_id: str | None = Header(default=None),
) -> str:
    authenticated = _authenticate(request, authorization)
    refuse_other_user(authenticated, user_id)
    refuse_other_user(authenticated, x_user_id)
    return authenticated


CurrentUser = Annotated[str, Depends(current_user)]


def thread_key(user_id: str, thread_id: str) -> str:
    """Checkpoint key that keeps each user's threads apart.

    "/" is not allowed in a thread_id, so no user can spell another user's key. The local
    user keeps the plain id, so threads from before authentication still open.
    """
    return thread_id if user_id == LOCAL_USER else f"{user_id}/{thread_id}"
