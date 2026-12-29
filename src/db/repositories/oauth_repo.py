"""PostgreSQL storage for multi-user Google OAuth credentials.

Stores one row per (user_id, provider) with access_token, refresh_token,
granted scopes, and expiry. Tokens are never returned by public API endpoints.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg_pool import AsyncConnectionPool

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS oauth_tokens (
    user_id        TEXT NOT NULL DEFAULT 'default',
    provider       TEXT NOT NULL DEFAULT 'google',
    account_email  TEXT,
    access_token   TEXT NOT NULL,
    refresh_token  TEXT,
    token_type     TEXT NOT NULL DEFAULT 'Bearer',
    scopes         TEXT[] NOT NULL DEFAULT '{}'::TEXT[],
    expires_at     TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, provider)
)
"""

MIGRATE_MULTIUSER_SQL = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'oauth_tokens' AND column_name = 'user_id'
    ) THEN
        ALTER TABLE oauth_tokens ADD COLUMN user_id TEXT NOT NULL DEFAULT 'default';
        ALTER TABLE oauth_tokens DROP CONSTRAINT IF EXISTS oauth_tokens_pkey;
        ALTER TABLE oauth_tokens ADD PRIMARY KEY (user_id, provider);
    END IF;
END $$;
"""

SAFE_COLUMNS = """
    user_id,
    provider,
    account_email,
    token_type,
    scopes,
    expires_at,
    (refresh_token IS NOT NULL) AS has_refresh_token,
    created_at,
    updated_at
"""


class OAuthTokenRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def ensure_schema(self) -> None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(CREATE_TABLE_SQL)
                await cur.execute(MIGRATE_MULTIUSER_SQL)
            await conn.commit()

    async def save_tokens(
        self,
        provider: str,
        access_token: str,
        refresh_token: str | None,
        token_type: str,
        scopes: list[str],
        expires_at: datetime | None,
        account_email: str | None,
        user_id: str = "default",
    ) -> dict[str, Any]:
        """Upsert tokens; preserve an existing refresh token when Google omits it."""
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    INSERT INTO oauth_tokens (
                        user_id, provider, account_email, access_token, refresh_token,
                        token_type, scopes, expires_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s::TEXT[], %s)
                    ON CONFLICT (user_id, provider) DO UPDATE SET
                        account_email = COALESCE(EXCLUDED.account_email, oauth_tokens.account_email),
                        access_token = EXCLUDED.access_token,
                        refresh_token = COALESCE(EXCLUDED.refresh_token, oauth_tokens.refresh_token),
                        token_type = EXCLUDED.token_type,
                        scopes = ARRAY(
                            SELECT DISTINCT s
                            FROM unnest(COALESCE(oauth_tokens.scopes, '{{}}'::TEXT[]) || COALESCE(EXCLUDED.scopes, '{{}}'::TEXT[])) AS t(s)
                            WHERE s IS NOT NULL AND s <> ''
                            ORDER BY s
                        ),
                        expires_at = EXCLUDED.expires_at,
                        updated_at = NOW()
                    RETURNING {SAFE_COLUMNS}
                    """,
                    (
                        user_id,
                        provider,
                        account_email,
                        access_token,
                        refresh_token,
                        token_type or "Bearer",
                        scopes,
                        expires_at,
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()
        return dict(row) if row else {}

    async def get_tokens(
        self, provider: str = "google", user_id: str = "default"
    ) -> dict[str, Any] | None:
        """Return the full stored row (including tokens) for internal use only."""
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT user_id, provider, account_email, access_token, refresh_token,
                           token_type, scopes, expires_at, created_at, updated_at
                    FROM oauth_tokens
                    WHERE user_id = %s AND provider = %s
                    """,
                    (user_id, provider),
                )
                row = await cur.fetchone()
        return dict(row) if row else None

    async def update_access_token(
        self,
        provider: str,
        access_token: str,
        expires_at: datetime | None,
        token_type: str = "Bearer",
        user_id: str = "default",
    ) -> dict[str, Any] | None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    UPDATE oauth_tokens SET
                        access_token = %s,
                        token_type = %s,
                        expires_at = %s,
                        updated_at = NOW()
                    WHERE user_id = %s AND provider = %s
                    RETURNING {SAFE_COLUMNS}
                    """,
                    (access_token, token_type or "Bearer", expires_at, user_id, provider),
                )
                row = await cur.fetchone()
            await conn.commit()
        return dict(row) if row else None

    async def delete_tokens(
        self, provider: str = "google", user_id: str = "default"
    ) -> bool:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "DELETE FROM oauth_tokens WHERE user_id = %s AND provider = %s",
                    (user_id, provider),
                )
                deleted = cur.rowcount > 0
            await conn.commit()
        return deleted
