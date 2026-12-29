"""FastAPI endpoints for uploading and managing email document/resume attachments."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from src.api.security import CurrentUser, refuse_other_user

router = APIRouter(prefix="/attachments", tags=["attachments"])


@router.post("")
async def upload_attachment(
    request: Request,
    current: CurrentUser,
    file: UploadFile = File(...),
    user_id: str | None = Form(default=None),
    is_resume: bool = Form(default=True),
) -> dict[str, Any]:
    repo = getattr(request.app.state, "attachment_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="Attachment repository is not initialized.")

    refuse_other_user(current, user_id)
    data = await file.read()
    try:
        record = await repo.save_attachment(
            user_id=current,
            filename=file.filename or "resume.pdf",
            content_type=file.content_type or "application/pdf",
            data=data,
            is_resume=is_resume,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "uploaded", "attachment": record}


@router.get("")
async def list_attachments(
    request: Request,
    user_id: CurrentUser,
) -> dict[str, Any]:
    repo = getattr(request.app.state, "attachment_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="Attachment repository is not initialized.")
    items = await repo.list_attachments(user_id=user_id)
    return {"user_id": user_id, "attachments": items}


@router.delete("/{attachment_id}")
async def delete_attachment(
    attachment_id: str,
    request: Request,
    user_id: CurrentUser,
) -> dict[str, Any]:
    repo = getattr(request.app.state, "attachment_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="Attachment repository is not initialized.")
    deleted = await repo.delete_attachment(user_id=user_id, attachment_id=attachment_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Attachment not found.")
    return {"status": "deleted", "id": attachment_id}
