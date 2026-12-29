"""Google OAuth consent endpoints for Gmail drafts and Google Sheets.

The user comes from API authentication. Supports incremental
scope presets (gmail, sheets, all), and popup postMessage notification for SPAs.
"""

from __future__ import annotations

import html
import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from src.api.security import CurrentUser
from src.db.config import settings
from src.tools.google_oauth import (
    GoogleAuthRequired,
    GoogleOAuthError,
    build_authorization_url,
    exchange_code,
    expiry_from_seconds,
    fetch_userinfo,
    oauth_scopes,
    revoke_token,
    verify_state,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth/google", tags=["google-oauth"])


def _notify_frontend(payload: dict[str, Any], then: str = "") -> str:
    """Script that reports the result to the window that opened this popup.

    Only our own frontend origins receive it, and "<" is escaped so that no value can
    close the script tag.
    """

    def js(value: Any) -> str:
        return json.dumps(value).replace("<", "\\u003c")

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip() not in ("", "*")]
    return (
        "<script>if (window.opener) {"
        f" for (const origin of {js(origins)}) window.opener.postMessage({js(payload)}, origin);"
        f" {then} }}</script>"
    )


def _page(title: str, body: str, status_code: int = 200, script: str = "") -> HTMLResponse:
    content = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, Segoe UI, sans-serif; margin: 3rem auto;
            max-width: 640px; padding: 0 1.25rem; color: #1f2933; line-height: 1.5; }}
    code {{ background: #f1f5f9; padding: .15rem .35rem; border-radius: 4px; }}
    .ok {{ color: #0f766e; }}
    .err {{ color: #b91c1c; }}
  </style>
</head>
<body>
{body}
{script}
</body>
</html>"""
    return HTMLResponse(content=content, status_code=status_code)


def _connection_failed(reason: str) -> HTMLResponse:
    """Kind words on the page; the app that opened it writes the reason to the browser console."""
    return _page(
        "Google wasn't connected",
        "<h1 class='err'>Google wasn't connected</h1>"
        "<p>Close this window and try again from the app.</p>",
        status_code=400,
        script=_notify_frontend({"type": "google_oauth_complete", "ok": False, "error": reason}),
    )


@router.get("/url")
async def get_google_oauth_url(
    user_id: CurrentUser,
    scope_preset: str = Query(default="all"),
    force_consent: bool = Query(default=True),
) -> dict[str, Any]:
    """Return the signed Google OAuth consent URL as JSON for SPA popups."""
    try:
        url = build_authorization_url(
            user_id=user_id,
            scope_preset=scope_preset,
            force_consent=force_consent,
        )
    except GoogleOAuthError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"auth_url": url, "user_id": user_id, "scope_preset": scope_preset}


@router.get("/start")
async def start_google_oauth(
    user_id: CurrentUser,
    scope_preset: str = Query(default="all"),
    force_consent: bool = Query(default=True),
) -> RedirectResponse:
    """Redirect the browser to Google's OAuth consent screen."""
    try:
        url = build_authorization_url(
            user_id=user_id,
            scope_preset=scope_preset,
            force_consent=force_consent,
        )
    except GoogleOAuthError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return RedirectResponse(url=url, status_code=307)


@router.get("/callback")
async def google_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Any:
    """Exchange the authorization code and persist tokens in PostgreSQL."""
    repo = getattr(request.app.state, "oauth_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="OAuth repository is not initialized.")

    if error:
        return _connection_failed(error)
    if not code:
        return _connection_failed("Google sent no authorization code.")
    valid_state, user_id = verify_state(state)
    if not valid_state:
        return _connection_failed("Invalid or expired OAuth state.")

    try:
        token_data = await exchange_code(code)
    except GoogleOAuthError as exc:
        logger.warning("Google code exchange failed: %s", exc)
        return _connection_failed(str(exc))

    access_token = str(token_data["access_token"])
    refresh_token = token_data.get("refresh_token")
    account_email = await fetch_userinfo(access_token)
    granted_scopes = [
        s for s in str(token_data.get("scope") or "").split() if s
    ] or oauth_scopes()
    expires_at = expiry_from_seconds(token_data.get("expires_in"))

    await repo.save_tokens(
        provider="google",
        access_token=access_token,
        refresh_token=str(refresh_token) if refresh_token else None,
        token_type=str(token_data.get("token_type") or "Bearer"),
        scopes=granted_scopes,
        expires_at=expires_at,
        account_email=account_email,
        user_id=user_id,
    )
    logger.info("Google OAuth connected for user_id=%s (%s).", user_id, account_email or "unknown")

    if settings.google_oauth_success_redirect:
        return RedirectResponse(url=settings.google_oauth_success_redirect, status_code=303)

    result = {
        "type": "google_oauth_complete",
        "ok": True,
        "user_id": user_id,
        "account_email": account_email,
        "scopes": granted_scopes,
    }
    scope_items = "".join(f"<li><code>{html.escape(s)}</code></li>" for s in granted_scopes)
    return _page(
        "Google account connected",
        "<h1 class='ok'>Google account connected</h1>"
        f"<p><strong>User:</strong> {html.escape(user_id)} | "
        f"<strong>Account:</strong> {html.escape(account_email or 'unknown')}</p>"
        f"<p><strong>Granted scopes:</strong></p><ul>{scope_items}</ul>"
        "<p>Access and refresh tokens were saved in PostgreSQL. You can close this window.</p>",
        script=_notify_frontend(result, then="setTimeout(() => window.close(), 600);"),
    )


@router.get("/status")
async def google_oauth_status(
    request: Request,
    user_id: CurrentUser,
) -> dict[str, Any]:
    """Show whether Google is connected for user_id without exposing token values."""
    manager = getattr(request.app.state, "google_tokens", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="OAuth manager is not initialized.")
    return await manager.status(user_id=user_id)


@router.post("/refresh")
async def google_oauth_refresh(
    request: Request,
    user_id: CurrentUser,
) -> dict[str, Any]:
    """Force a refresh-token exchange and update the stored access token."""
    manager = getattr(request.app.state, "google_tokens", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="OAuth manager is not initialized.")
    try:
        await manager.get_access_token(user_id=user_id, force_refresh=True)
    except GoogleAuthRequired as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoogleOAuthError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"status": "refreshed", **(await manager.status(user_id=user_id))}


@router.post("/disconnect")
async def google_oauth_disconnect(
    request: Request,
    user_id: CurrentUser,
) -> dict[str, Any]:
    """Revoke the Google token (best effort) and delete stored credentials."""
    repo = getattr(request.app.state, "oauth_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="OAuth repository is not initialized.")

    row = await repo.get_tokens("google", user_id=user_id)
    if row:
        await revoke_token(str(row.get("refresh_token") or row.get("access_token") or ""))
        await repo.delete_tokens("google", user_id=user_id)
    return {"status": "disconnected", "user_id": user_id, "was_connected": bool(row)}
