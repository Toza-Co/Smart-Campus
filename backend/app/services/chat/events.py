"""Typed internal events emitted by ``ChatOrchestrator.run``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Literal, Union
from uuid import UUID

from app.schemas.chat import Citation


@dataclass(frozen=True)
class TokenEvent:
    """Emitted for each generated text fragment."""

    text: str
    event: Literal["token"] = "token"


@dataclass(frozen=True)
class CitationsEvent:
    """Emitted once after all token events with the retrieved source citations."""

    citations: List[Citation]
    event: Literal["citations"] = "citations"


@dataclass(frozen=True)
class DoneEvent:
    """Emitted once as the final event of a successful chat stream."""

    session_id: UUID
    user_message_id: UUID
    message_id: UUID
    latency_ms: int
    event: Literal["done"] = "done"


@dataclass(frozen=True)
class ErrorEvent:
    """Emitted once as the terminal event when an in-stream failure occurs."""

    code: str
    message: str
    event: Literal["error"] = "error"


ChatEvent = Union[TokenEvent, CitationsEvent, DoneEvent, ErrorEvent]
