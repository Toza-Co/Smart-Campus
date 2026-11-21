"""Streaming chat completion endpoint: ``POST /api/v1/chat``."""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.core.config import settings
from app.schemas.chat import ChatDomain, ChatRequest
from app.services.chat.defaults import (
    SessionNotFoundError,
    get_chat_orchestrator,
    get_chat_repository,
)
from app.services.chat.protocols import (
    ChatOrchestrator,
    ChatRepository,
    ChatTurnInput,
)
from app.services.chat.sse import stream_chat_sse

logger = logging.getLogger("smartcampus.api.chat")

router = APIRouter(tags=["chat"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


@router.post(
    "/chat",
    summary="Stream a bilingual RAG chat completion over Server-Sent Events",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": (
                "Server-Sent Events (`text/event-stream`) stream emitting "
                "`token`, `citations`, and `done` (or terminal `error`) events."
            ),
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            },
        },
        404: {
            "description": "Supplied `session_id` does not exist (`session_not_found`)."
        },
        422: {"description": "Request validation failed (`validation_error`)."},
    },
)
async def chat_stream(
    payload: ChatRequest,
    repository: ChatRepository = Depends(get_chat_repository),
    orchestrator: ChatOrchestrator = Depends(get_chat_orchestrator),
) -> StreamingResponse:
    """Persist the user message, run RAG orchestration, and stream SSE events.

    NOTE / TODO(Task 7.9): This endpoint is currently unauthenticated and trusts
    a caller-supplied ``session_id``. Task 7.9 will enforce user authentication
    and verify session ownership.
    """
    # 1. Resolve or create session (404 before streaming if unknown session_id)
    if payload.session_id is None:
        session = await repository.create_session(domain=payload.domain)
    else:
        existing = await repository.get_session(payload.session_id)
        if existing is None:
            raise SessionNotFoundError(
                f"Chat session '{payload.session_id}' was not found."
            )
        session = existing

    # 2. Load history FIRST so the current user message is not duplicated
    history = await repository.load_history(session.id)

    # 3. Persist the user message before streaming starts so it survives failures
    user_record = await repository.add_message(
        session.id,
        "user",
        payload.message,
    )
    await repository.touch_session(session.id)

    hint_domain: Optional[ChatDomain] = payload.domain
    if hint_domain is None and session.domain in ("advising", "internships"):
        hint_domain = session.domain

    logger.info(
        "chat request accepted: session_id=%s user_message_id=%s "
        "msg_chars=%d history_turns=%d domain=%s",
        session.id,
        user_record.id,
        len(payload.message),
        len(history),
        hint_domain,
    )

    turn = ChatTurnInput(
        session_id=session.id,
        user_message_id=user_record.id,
        message=payload.message,
        hint_domain=hint_domain,
        department=payload.department,
        academic_year=payload.academic_year,
        history=history,
    )

    sse_iterator = stream_chat_sse(
        orchestrator.run(turn),
        heartbeat_seconds=settings.SSE_HEARTBEAT_SECONDS,
    )
    headers = {
        **SSE_HEADERS,
        "X-Session-Id": str(session.id),
    }
    return StreamingResponse(
        sse_iterator,
        media_type="text/event-stream",
        headers=headers,
    )
