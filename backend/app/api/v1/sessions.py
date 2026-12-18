"""Reload a chat session: ``GET /api/v1/sessions/{session_id}/messages`` (Task 7.8).

Returns the stored ``user`` and ``assistant`` messages of one session, oldest
first, with each assistant message's citations in the same shared
:class:`~app.schemas.chat.Citation` shape the live ``citations`` SSE event
used. Old stored shapes are converted on read
(:mod:`app.services.chat.citations_compat`).

Only the owner can read a session. A session that does not exist and a
session that belongs to someone else get the same 404 body, so session ids
cannot be probed. ``system`` messages (prompt text) are never returned.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from datetime import datetime
from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.deps.identity import get_current_student_id
from app.core.errors import AppError
from app.db.chat_repository import MessageCursor
from app.schemas.chat import (
    SESSION_MESSAGES_DEFAULT_LIMIT,
    SESSION_MESSAGES_MAX_LIMIT,
    SessionMessage,
    SessionMessagesResponse,
)
from app.services.chat.citations_compat import citations_from_stored
from app.services.chat.defaults import SessionNotFoundError, get_chat_repository
from app.services.chat.protocols import ChatRepository, MessageRecord

logger = logging.getLogger("smartcampus.api.sessions")

router = APIRouter(prefix="/sessions", tags=["chat"])

_NOT_FOUND_MESSAGE = "The requested chat session was not found."


def encode_cursor(record: MessageRecord) -> str:
    """Opaque cursor pointing just after ``record`` (its created_at and id)."""
    raw = json.dumps(
        {"t": record.created_at.isoformat(), "i": str(record.id)},
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> MessageCursor:
    """Inverse of :func:`encode_cursor`; 422 ``invalid_cursor`` if malformed."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        created_at = datetime.fromisoformat(data["t"])
        if created_at.tzinfo is None:
            raise ValueError("cursor time has no timezone")
        return created_at, UUID(data["i"])
    except (
        binascii.Error,
        UnicodeError,
        ValueError,
        TypeError,
        KeyError,
    ):
        raise AppError(
            "The cursor is not valid.", code="invalid_cursor", status_code=422
        ) from None


def _to_message(record: MessageRecord) -> SessionMessage:
    return SessionMessage(
        id=record.id,
        role="assistant" if record.role == "assistant" else "user",
        content=record.content,
        created_at=record.created_at,
        citations=(
            citations_from_stored(record.citations)
            if record.role == "assistant"
            else []
        ),
    )


@router.get(
    "/{session_id}/messages",
    response_model=SessionMessagesResponse,
    summary="Reload one chat session's messages, oldest first",
    responses={
        401: {"description": "Not identified as a student (`unauthenticated`)."},
        404: {
            "description": (
                "Session missing or owned by someone else (`session_not_found`, "
                "identical in both cases)."
            )
        },
        422: {"description": "Invalid `limit` or `cursor`."},
    },
)
async def list_session_messages(
    session_id: UUID,
    student_id: Annotated[str, Depends(get_current_student_id)],
    repository: Annotated[ChatRepository, Depends(get_chat_repository)],
    limit: int = Query(
        SESSION_MESSAGES_DEFAULT_LIMIT,
        ge=1,
        le=SESSION_MESSAGES_MAX_LIMIT,
        description=(
            f"Page size, 1 to {SESSION_MESSAGES_MAX_LIMIT} "
            f"(default {SESSION_MESSAGES_DEFAULT_LIMIT})."
        ),
    ),
    cursor: Optional[str] = Query(
        None, description="``next_cursor`` from the previous page."
    ),
) -> SessionMessagesResponse:
    """Messages of a session the logged-in student owns.

    ``user`` and ``assistant`` messages only; each assistant message carries
    the citations exactly as streamed. No user, student or email field is
    returned.
    """
    after = decode_cursor(cursor) if cursor is not None else None

    owner_id = await repository.find_user_for_student(student_id)
    session = await repository.get_session(session_id)
    if owner_id is None or session is None or session.user_id != owner_id:
        raise SessionNotFoundError(_NOT_FOUND_MESSAGE)

    rows = await repository.list_messages(session_id, limit=limit + 1, after=after)
    page = rows[:limit]
    next_cursor = encode_cursor(page[-1]) if len(rows) > limit and page else None

    logger.info(
        "session messages: session_id=%s returned=%d has_more=%s",
        session_id,
        len(page),
        next_cursor is not None,
    )
    return SessionMessagesResponse(
        session_id=session_id,
        messages=[_to_message(r) for r in page],
        next_cursor=next_cursor,
    )
