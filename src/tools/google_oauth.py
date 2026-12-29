"""Google OAuth 2.0 consent flow, multi-user token storage, and automatic refresh.

Supports incremental/separate consent screens via scope presets (gmail, sheets, all)
and in-graph LangGraph interrupt() so users can grant access mid-query.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode

from langgraph.types import interrupt

from src.db.config import settings
from src.db.repositories.oauth_repo import OAuthTokenRepository
from src.tools.http_client import get_http_client

logger = logging.getLogger(__name__)

AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

PROVIDER = "google"
REFRESH_SKEW_SECONDS = 60

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
USERINFO_SCOPE = "https://www.googleapis.com/auth/userinfo.email"

SCOPE_PRESETS: dict[str, list[str]] = {
    "gmail": [GMAIL_SCOPE, USERINFO_SCOPE],
    "sheets": [SHEETS_SCOPE, USERINFO_SCOPE],
    "all": [GMAIL_SCOPE, SHEETS_SCOPE, USERINFO_SCOPE],
}


class GoogleOAuthError(Exception):
    """Configuration, network, or token-endpoint failure."""


class GoogleAuthRequired(Exception):
    """No usable Google credentials or missing scope; user consent required."""

    def __init__(self, message: str, missing_scopes: list[str] | None = None) -> None:
        super().__init__(message)
        self.missing_scopes = missing_scopes or []


def is_oauth_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def _require_config() -> None:
    if not is_oauth_configured():
        raise GoogleOAuthError(
            "Google OAuth is not configured. Set GOOGLE_CLIENT_ID and "
            "GOOGLE_CLIENT_SECRET in .env (Web application OAuth client)."
        )


def oauth_scopes() -> list[str]:
    raw = (settings.google_oauth_scopes or "").replace(",", " ")
    return [scope for scope in raw.split() if scope]


def resolve_scopes(scope_preset: str = "all", extra_scopes: list[str] | None = None) -> list[str]:
    if extra_scopes:
        return list(dict.fromkeys([*extra_scopes, USERINFO_SCOPE]))
    preset = (scope_preset or "all").strip().lower()
    if preset in SCOPE_PRESETS and preset != "all":
        return list(SCOPE_PRESETS[preset])
    return oauth_scopes() or list(SCOPE_PRESETS["all"])


def _b64_encode(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")


def _b64_decode(value: str) -> str:
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")


def _sign_state(payload: str) -> str:
    key = settings.google_client_secret.encode("utf-8")
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def build_authorization_url(
    user_id: str = "default",
    scope_preset: str = "all",
    scopes: list[str] | None = None,
    force_consent: bool = True,
) -> str:
    """Build the Google consent URL with an HMAC-signed state carrying user_id."""
    _require_config()
    target_scopes = resolve_scopes(scope_preset, scopes)
    encoded_uid = _b64_encode(user_id or "default")
    payload = f"{encoded_uid}.{secrets.token_urlsafe(16)}.{int(time.time())}"
    state = f"{payload}.{_sign_state(payload)}"
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_oauth_redirect_uri,
        "response_type": "code",
        "scope": " ".join(target_scopes),
        "access_type": "offline",
        "include_granted_scopes": "true",
        "state": state,
    }
    if force_consent:
        params["prompt"] = "consent"
    return f"{AUTHORIZATION_URL}?{urlencode(params)}"


def verify_state(state: str | None, max_age_seconds: int | None = None) -> tuple[bool, str]:
    """Verify HMAC signature and age of OAuth state; return (is_valid, user_id)."""
    if not state or not settings.google_client_secret:
        return False, "default"
    try:
        encoded_uid, nonce, issued_raw, signature = state.split(".")
        issued = int(issued_raw)
        user_id = _b64_decode(encoded_uid)
    except Exception:
        return False, "default"
    expected = _sign_state(f"{encoded_uid}.{nonce}.{issued_raw}")
    if not hmac.compare_digest(signature, expected):
        return False, "default"
    ttl = (
        max_age_seconds
        if max_age_seconds is not None
        else settings.google_oauth_state_ttl_seconds
    )
    if abs(time.time() - issued) > ttl:
        return False, "default"
    return True, (user_id or "default")


def expiry_from_seconds(expires_in: Any) -> datetime:
    try:
        seconds = int(expires_in)
    except (TypeError, ValueError):
        seconds = 3600
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _token_error_message(resp: Any) -> str:
    try:
        body = resp.json()
    except Exception:
        return (resp.text or "")[:300]
    return str(body.get("error_description") or body.get("error") or "unknown error")


async def _parse_token_response(resp: Any) -> dict[str, Any]:
    if resp.status_code >= 400:
        raise GoogleOAuthError(f"Google token endpoint error: {_token_error_message(resp)}")
    data = resp.json()
    if not data.get("access_token"):
        raise GoogleOAuthError("Google token response did not include an access_token.")
    return data


async def exchange_code(code: str) -> dict[str, Any]:
    """Exchange an authorization code for access and refresh tokens."""
    _require_config()
    client = get_http_client()
    try:
        resp = await client.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": settings.google_oauth_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
    except Exception as exc:
        raise GoogleOAuthError(f"Token exchange request failed: {exc}") from exc
    return await _parse_token_response(resp)


async def refresh_access_token(refresh_token: str) -> dict[str, Any]:
    """Get a new access token using the stored refresh token."""
    _require_config()
    client = get_http_client()
    try:
        resp = await client.post(
            TOKEN_URL,
            data={
                "refresh_token": refresh_token,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "grant_type": "refresh_token",
            },
        )
    except Exception as exc:
        raise GoogleOAuthError(f"Token refresh request failed: {exc}") from exc

    if resp.status_code >= 400:
        message = _token_error_message(resp)
        if "invalid_grant" in message.lower():
            raise GoogleAuthRequired(
                "Google refresh token is invalid or revoked. Reconnect via consent screen."
            )
        raise GoogleOAuthError(f"Google token refresh failed: {message}")
    return await _parse_token_response(resp)


async def fetch_userinfo(access_token: str) -> str | None:
    """Return the connected account email (best effort; never blocks storage)."""
    try:
        resp = await get_http_client().get(
            USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if resp.status_code >= 400:
            return None
        email = (resp.json() or {}).get("email")
        return str(email).strip().lower() if email else None
    except Exception as exc:
        logger.warning("Google userinfo lookup failed: %s", exc)
        return None


async def revoke_token(token: str) -> None:
    """Best-effort token revocation at Google before deleting local storage."""
    if not token:
        return
    try:
        await get_http_client().post(REVOKE_URL, data={"token": token})
    except Exception as exc:
        logger.warning("Google token revocation failed: %s", exc)


class GoogleTokenManager:
    """Returns a valid per-user access token, refreshing and persisting it when needed."""

    def __init__(self, repo: OAuthTokenRepository) -> None:
        self._repo = repo

    async def get_access_token(
        self,
        user_id: str = "default",
        force_refresh: bool = False,
        required_scopes: list[str] | None = None,
    ) -> str:
        row = await self._repo.get_tokens(PROVIDER, user_id=user_id)
        if not row:
            raise GoogleAuthRequired(
                "Google account is not connected. Complete the OAuth consent screen.",
                missing_scopes=list(required_scopes or []),
            )

        if required_scopes:
            granted = set(row.get("scopes") or [])
            missing = [s for s in required_scopes if s not in granted]
            if missing:
                raise GoogleAuthRequired(
                    f"Additional Google permission needed: {', '.join(missing)}",
                    missing_scopes=missing,
                )

        access_token = row.get("access_token")
        expires_at = row.get("expires_at")
        still_valid = bool(access_token) and (
            expires_at is None
            or expires_at > datetime.now(timezone.utc) + timedelta(seconds=REFRESH_SKEW_SECONDS)
        )
        if still_valid and not force_refresh:
            return str(access_token)

        refresh_token = row.get("refresh_token")
        if not refresh_token:
            raise GoogleAuthRequired(
                "Google access token expired and no refresh token is stored. Reconnect Google.",
                missing_scopes=list(required_scopes or []),
            )

        try:
            data = await refresh_access_token(str(refresh_token))
        except GoogleAuthRequired:
            await self._repo.delete_tokens(PROVIDER, user_id=user_id)
            raise

        expires = expiry_from_seconds(data.get("expires_in"))
        await self._repo.update_access_token(
            PROVIDER,
            str(data["access_token"]),
            expires,
            str(data.get("token_type") or row.get("token_type") or "Bearer"),
            user_id=user_id,
        )
        logger.info("Refreshed Google access token for user_id=%s.", user_id)
        return str(data["access_token"])

    async def status(self, user_id: str = "default") -> dict[str, Any]:
        row = await self._repo.get_tokens(PROVIDER, user_id=user_id)
        if not row:
            return {
                "connected": False,
                "user_id": user_id,
                "oauth_configured": is_oauth_configured(),
                "scopes": [],
            }
        expires_at = row.get("expires_at")
        return {
            "connected": True,
            "user_id": user_id,
            "oauth_configured": is_oauth_configured(),
            "account_email": row.get("account_email"),
            "scopes": list(row.get("scopes") or []),
            "expires_at": expires_at,
            "has_refresh_token": bool(row.get("refresh_token")),
            "access_token_valid": bool(row.get("access_token"))
            and (expires_at is None or expires_at > datetime.now(timezone.utc)),
            "updated_at": row.get("updated_at"),
        }


GOOGLE_REASONS = {
    "gmail": "To save this in your Gmail drafts, allow access to your Google account.",
    "sheets": "To update your Google Sheet, allow access to your Google account.",
    "all": "To continue, allow access to your Google account.",
}


async def ensure_google_access_token_or_interrupt(
    token_manager: GoogleTokenManager | None,
    *,
    user_id: str,
    required_scopes: list[str],
    scope_preset: str,
    allow_local_fallback: bool = False,
) -> tuple[str | None, str | None]:
    """Ensure a valid Google OAuth token is present, or trigger a LangGraph interrupt().

    Returns (access_token, note_or_error).
    If Google OAuth client creds aren't configured and allow_local_fallback=True,
    returns (None, note) without blocking the user.
    """
    if token_manager is None:
        return None, "OAuth token manager unavailable."

    while True:
        try:
            token = await token_manager.get_access_token(
                user_id=user_id, required_scopes=required_scopes
            )
            return token, None
        except (GoogleAuthRequired, GoogleOAuthError) as exc:
            if not is_oauth_configured():
                return None, str(exc)

            auth_url = build_authorization_url(
                user_id=user_id,
                scope_preset=scope_preset,
                scopes=required_scopes,
                force_consent=True,
            )
            resume_val = interrupt(
                {
                    "action": "google_oauth_required",
                    "provider": "google",
                    "user_id": user_id,
                    "scope_preset": scope_preset,
                    "required_scopes": required_scopes,
                    "auth_url": auth_url,
                    "start_url": f"/auth/google/start?user_id={quote(user_id, safe='')}&scope_preset={scope_preset}",
                    "allow_local_fallback": allow_local_fallback,
                    "reason": GOOGLE_REASONS.get(scope_preset, GOOGLE_REASONS["all"]),
                    "technical_reason": str(exc),
                    "prompt": (
                        "Google access is required. Open the Google OAuth consent screen to allow "
                        "access, then resume."
                    ),
                }
            )
            if isinstance(resume_val, dict) and resume_val.get("fallback_local") and allow_local_fallback:
                return None, "Saved locally without Google OAuth."
            if isinstance(resume_val, dict) and resume_val.get("cancelled"):
                return None, "Google authorization was cancelled by user."
