"""PostgreSQL + filesystem repository for user document/resume attachments."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from psycopg_pool import AsyncConnectionPool

from src.db.config import PROJECT_ROOT, settings

ALLOWED_EXTENSIONS = {".pdf", ".doc", ".docx", ".txt", ".md"}

CREATE_ATTACHMENTS_SQL = """
CREATE TABLE IF NOT EXISTS user_attachments (
    id           TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL DEFAULT 'default',
    filename     TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes   BIGINT NOT NULL,
    storage_path TEXT NOT NULL,
    is_resume    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_user_attachments_user_id
    ON user_attachments (user_id, created_at DESC);
"""

SAFE_ATTACHMENT_COLS = (
    "id, user_id, filename, content_type, size_bytes, is_resume, created_at"
)


def _safe_segment(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.\-]", "_", raw.strip())
    return cleaned[:100] or "file"


class AttachmentRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool
        self._uploads_root = (PROJECT_ROOT / settings.uploads_dir).resolve()

    async def ensure_schema(self) -> None:
        self._uploads_root.mkdir(parents=True, exist_ok=True)
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(CREATE_ATTACHMENTS_SQL)
            await conn.commit()

    async def save_attachment(
        self,
        *,
        user_id: str,
        filename: str,
        content_type: str,
        data: bytes,
        is_resume: bool = True,
    ) -> dict[str, Any]:
        orig_name = Path(filename or "document.pdf").name
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise ValueError(
                f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            )
        if not data:
            raise ValueError("Uploaded file is empty.")
        if len(data) > settings.max_attachment_bytes:
            raise ValueError(
                f"File exceeds max size ({settings.max_attachment_bytes // (1024 * 1024)} MB)."
            )

        att_id = f"att-{uuid.uuid4().hex[:12]}"
        safe_uid = _safe_segment(user_id or "default")
        safe_name = _safe_segment(orig_name)
        user_dir = self._uploads_root / safe_uid
        user_dir.mkdir(parents=True, exist_ok=True)
        target_path = user_dir / f"{att_id}_{safe_name}"
        target_path.write_bytes(data)

        ctype = content_type or (
            "application/pdf" if ext == ".pdf" else "application/octet-stream"
        )
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    INSERT INTO user_attachments (
                        id, user_id, filename, content_type, size_bytes, storage_path, is_resume
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING {SAFE_ATTACHMENT_COLS}
                    """,
                    (
                        att_id,
                        user_id or "default",
                        orig_name,
                        ctype,
                        len(data),
                        str(target_path),
                        is_resume,
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()
        return dict(row) if row else {}

    async def list_attachments(self, user_id: str = "default") -> list[dict[str, Any]]:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    SELECT {SAFE_ATTACHMENT_COLS}
                    FROM user_attachments
                    WHERE user_id = %s
                    ORDER BY created_at DESC
                    """,
                    (user_id or "default",),
                )
                rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def get_attachments_by_ids(
        self, user_id: str, attachment_ids: list[str]
    ) -> list[dict[str, Any]]:
        ids = [str(i).strip() for i in attachment_ids if str(i).strip()]
        if not ids:
            return []
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, user_id, filename, content_type, size_bytes, storage_path, is_resume
                    FROM user_attachments
                    WHERE user_id = %s AND id = ANY(%s)
                    ORDER BY created_at DESC
                    """,
                    (user_id or "default", ids),
                )
                rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def get_latest_resume(self, user_id: str = "default") -> dict[str, Any] | None:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, user_id, filename, content_type, size_bytes, storage_path, is_resume
                    FROM user_attachments
                    WHERE user_id = %s AND is_resume = TRUE
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (user_id or "default",),
                )
                row = await cur.fetchone()
        return dict(row) if row else None

    async def delete_attachment(self, user_id: str, attachment_id: str) -> bool:
        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    DELETE FROM user_attachments
                    WHERE id = %s AND user_id = %s
                    RETURNING storage_path
                    """,
                    (attachment_id, user_id or "default"),
                )
                row = await cur.fetchone()
            await conn.commit()
        if not row:
            return False
        path = Path(str(row["storage_path"]))
        if path.is_file():
            path.unlink(missing_ok=True)
        return True
