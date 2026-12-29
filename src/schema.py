"""Pydantic request/response schemas for the JobHunt FastAPI service."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from src.db.config import settings as app_settings


class ChatRequest(BaseModel):
    message: str | None = Field(
        default=None,
        max_length=app_settings.chat_max_message_chars,
        description="User message for a new turn.",
    )
    resume: Any | None = Field(
        default=None,
        description="Resume payload for a paused HITL interrupt (e.g. {'approved': true}).",
    )
    interrupt_id: str | None = Field(
        default=None,
        max_length=128,
        description="Which paused step 'resume' answers. Refused with 409 if another one is pending.",
    )
    user_id: str | None = Field(
        default=None,
        max_length=128,
        description="Optional user identifier for per-user Google OAuth tokens.",
    )


class ChatResponse(BaseModel):
    status: str  # "completed" | "interrupted"
    thread_id: str
    interrupts: list[Any] = Field(default_factory=list)
    intents: list[str] = Field(default_factory=list)
    reply: str | None = None
    matches: list[dict[str, Any]] = Field(default_factory=list)
    draft_id: str | None = None
    drafts: list[dict[str, Any]] = Field(default_factory=list)
    sheet_id: str | None = None
    sheet_url: str | None = None
    interrupt_id: str | None = None
    # For whoever maintains the app; reply already covers these in plain words.
    technical_errors: list[str] = Field(default_factory=list)


class ThreadMessage(BaseModel):
    role: str  # "user" | "assistant"
    text: str


class ThreadResponse(ChatResponse):
    """A conversation as it stands. status can also be "running"."""

    messages: list[ThreadMessage] = Field(default_factory=list)


class SuppressRequest(BaseModel):
    email: str = Field(..., min_length=3)
    reason: str = Field(default="manual_suppression")
    source_file: str = Field(default="agent_api")
