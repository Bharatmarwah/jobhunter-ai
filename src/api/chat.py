"""FastAPI endpoints for health checks, multi-agent chat, and email suppression."""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from langchain_core.messages import HumanMessage
from langgraph.types import Command

from src.api.security import CurrentUser, current_user, refuse_other_user, thread_key
from src.graphs.supervisor import technical_errors
from src.schema import ChatRequest, ChatResponse, SuppressRequest, ThreadMessage, ThreadResponse

logger = logging.getLogger(__name__)
THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")

router = APIRouter()


async def _response_fields(
    request: Request, thread_id: str, values: dict[str, Any], interrupts: list[Any]
) -> dict[str, Any]:
    matches = list(values.get("db_matches") or values.get("fallback_results") or [])
    # A paused step has not stored its reason in the thread yet.
    google_reasons = [
        i.value["technical_reason"]
        for i in interrupts
        if isinstance(i.value, dict) and i.value.get("technical_reason")
    ]
    return {
        "thread_id": thread_id,
        "status": "interrupted" if interrupts else "completed",
        "interrupts": [i.value for i in interrupts],
        "interrupt_id": interrupts[0].id if interrupts else None,
        "intents": list(values.get("intents") or []),
        "reply": values.get("final_response"),
        # Thread state can hold contacts that were suppressed after they were found.
        "matches": await request.app.state.outreach_repo.without_blocked(matches),
        "draft_id": values.get("draft_id"),
        "drafts": list(values.get("created_drafts") or []),
        "sheet_id": values.get("sheet_id"),
        "sheet_url": values.get("sheet_url"),
        "technical_errors": technical_errors(
            [*(values.get("errors") or []), *(f"google_oauth: {reason}" for reason in google_reasons)]
        ),
    }


def _graph_and_config(request: Request, thread_id: str, user_id: str) -> tuple[Any, dict[str, Any]]:
    graph = getattr(request.app.state, "job_hant_graph", None)
    if graph is None:
        raise HTTPException(status_code=503, detail="Agent graph is not initialized.")
    if not THREAD_ID_RE.match(thread_id):
        raise HTTPException(
            status_code=422,
            detail="thread_id must be 1-128 characters of letters, digits, '_', '.', ':', or '-'.",
        )
    return graph, {"configurable": {"thread_id": thread_key(user_id, thread_id), "user_id": user_id}}


@router.get("/health/db")
async def health_db(request: Request) -> dict[str, Any]:
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="Database pool is not initialized.")
    try:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT 1 AS ok")
                row = await cur.fetchone()
        return {"status": "ok", "db": row["ok"] if isinstance(row, dict) else row[0]}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database check failed: {exc}")


@router.post("/chat/{thread_id}", response_model=ChatResponse)
async def chat_agent(
    thread_id: str,
    body: ChatRequest,
    request: Request,
    user_id: CurrentUser,
) -> ChatResponse:
    refuse_other_user(user_id, body.user_id)
    graph, config = _graph_and_config(request, thread_id, user_id)

    if body.resume is None and not (body.message and body.message.strip()):
        raise HTTPException(
            status_code=422,
            detail="Provide either a non-empty 'message' or a 'resume' payload.",
        )

    if body.resume is not None:
        if body.interrupt_id:
            # A card left over from before a reload must not approve a different step.
            pending = (await graph.aget_state(config)).interrupts
            if body.interrupt_id not in [i.id for i in pending]:
                raise HTTPException(status_code=409, detail="This step was already answered.")
        graph_input: Any = Command(resume=body.resume)
    else:
        graph_input = {"messages": [HumanMessage(content=body.message.strip())]}

    try:
        result = await graph.ainvoke(graph_input, config=config)
    except Exception:
        logger.exception("Agent execution failed for thread_id=%s", thread_id)
        raise HTTPException(status_code=500, detail="Something went wrong. Please try again.")

    return ChatResponse(
        **await _response_fields(request, thread_id, result, list(result.get("__interrupt__") or []))
    )


@router.get("/chat/{thread_id}", response_model=ThreadResponse)
async def open_thread(thread_id: str, request: Request, user_id: CurrentUser) -> ThreadResponse:
    """The conversation as it stands, so a reopened page shows what is really pending."""
    graph, config = _graph_and_config(request, thread_id, user_id)
    state = await graph.aget_state(config)
    fields = await _response_fields(request, thread_id, state.values, list(state.interrupts))
    # A step that failed also stays next in line, but nothing is working on it.
    if state.next and not state.interrupts and not any(task.error for task in state.tasks):
        fields["status"] = "running"
    roles = {"human": "user", "ai": "assistant"}
    messages = [
        ThreadMessage(role=roles[m.type], text=str(m.content))
        for m in state.values.get("messages") or []
        if getattr(m, "type", None) in roles
    ]
    return ThreadResponse(**fields, messages=messages)


@router.post("/suppressions", dependencies=[Depends(current_user)])
async def add_suppression(body: SuppressRequest, request: Request) -> dict[str, Any]:
    repo = getattr(request.app.state, "outreach_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="Repository is not initialized.")
    try:
        saved = await repo.suppress_email(
            email=body.email,
            reason=body.reason,
            source_file=body.source_file,
        )
        return {"status": "suppressed", "record": saved}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
