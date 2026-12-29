"""Timeout-guarded email draft creation wrapper (Gmail API or local fallback).

Supports attaching PDF/document files via MIME multipart when creating/updating drafts.
Creates a draft only — never sends an email automatically.
"""

from __future__ import annotations

import base64
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from src.db.config import settings
from src.tools.http_client import describe_error, get_http_client


async def create_or_update_draft(
    to_email: str,
    subject: str,
    body: str,
    existing_draft_id: str | None = None,
    access_token: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Save a draft in Gmail (with optional MIME attachments) or locally."""
    if not to_email or "@" not in to_email:
        return {"ok": False, "draft_id": existing_draft_id, "provider": None, "error": "Invalid recipient email."}

    attached_names: list[str] = []
    if access_token:
        msg = EmailMessage()
        msg["To"] = to_email
        if settings.gmail_sender_email:
            msg["From"] = settings.gmail_sender_email
        msg["Subject"] = subject
        msg.set_content(body)

        for att in attachments or []:
            spath = Path(str(att.get("storage_path") or ""))
            if not spath.is_file():
                continue
            fname = str(att.get("filename") or spath.name)
            ctype = str(att.get("content_type") or "application/octet-stream")
            maintype, _, subtype = ctype.partition("/")
            msg.add_attachment(
                spath.read_bytes(),
                maintype=maintype or "application",
                subtype=subtype or "octet-stream",
                filename=fname,
            )
            attached_names.append(fname)

        raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        headers = {"Authorization": f"Bearer {access_token}"}
        client = get_http_client()
        try:
            if existing_draft_id and not existing_draft_id.startswith("local-"):
                resp = await client.put(
                    f"https://gmail.googleapis.com/gmail/v1/users/me/drafts/{existing_draft_id}",
                    headers=headers,
                    json={"id": existing_draft_id, "message": {"raw": raw_b64}},
                )
            else:
                resp = await client.post(
                    "https://gmail.googleapis.com/gmail/v1/users/me/drafts",
                    headers=headers,
                    json={"message": {"raw": raw_b64}},
                )
            resp.raise_for_status()
            draft_id = resp.json().get("id") or existing_draft_id
            return {
                "ok": True,
                "draft_id": draft_id,
                "provider": "gmail",
                "attachments": attached_names,
                "error": None,
            }
        except Exception as exc:
            return {"ok": False, "draft_id": existing_draft_id, "provider": "gmail", "error": describe_error("gmail", exc)}

    for att in attachments or []:
        if att.get("filename"):
            attached_names.append(str(att["filename"]))

    draft_id = existing_draft_id or f"local-draft-{uuid.uuid4().hex[:10]}"
    return {
        "ok": True,
        "draft_id": draft_id,
        "provider": "local_draft",
        "attachments": attached_names,
        "error": None,
        "note": (
            "Google account is not connected; draft stored only in the thread checkpoint. "
            "Open /auth/google/start to enable Gmail drafts."
        ),
    }
