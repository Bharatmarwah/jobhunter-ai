"""Shared timeout-guarded httpx.AsyncClient for all outbound tool calls.

Reuses connections across requests (important at 100+ concurrent users) and is
initialized/closed by the FastAPI lifespan.
"""

from __future__ import annotations

import re

import httpx

from src.db.config import settings

_client: httpx.AsyncClient | None = None


def init_http_client() -> httpx.AsyncClient:
    """Create the shared HTTP client once at application startup."""
    global _client
    if _client is None or _client.is_closed:
        limits = httpx.Limits(
            max_connections=settings.http_max_connections,
            max_keepalive_connections=settings.http_max_keepalive_connections,
        )
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.http_timeout_seconds),
            limits=limits,
        )
    return _client


def get_http_client() -> httpx.AsyncClient:
    if _client is None or _client.is_closed:
        return init_http_client()
    return _client


async def close_http_client() -> None:
    """Close the shared HTTP client and reset the global reference."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def describe_error(provider: str, exc: Exception) -> str:
    """What went wrong with a provider, for whoever maintains the app. Never includes a key."""
    if isinstance(exc, httpx.HTTPStatusError):
        resp = exc.response
        text = f"HTTP {resp.status_code} from {resp.request.url.host}{resp.request.url.path}: {resp.text}"
    else:
        text = f"{type(exc).__name__}: {exc}"
    for name, value in settings.model_dump().items():
        if value and isinstance(value, str) and name.endswith(("_api_key", "_secret", "_password")):
            text = text.replace(value, "<hidden>")
    # Some providers take the key in the query string, where it may be URL-encoded.
    text = re.sub(r"(https?://[^\s?'\"]+)\?[^\s'\"]+", r"\1", text)
    # Cut last: half a key would no longer be recognised above.
    return f"{provider}: {' '.join(text.split())[:400]}"
