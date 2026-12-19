"""Pydantic request, citation, and SSE event schemas for POST /api/v1/chat."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.config import settings
from app.services.retrieval import RetrievedChunk

ChatDomain = Literal["advising", "internships"]

_SNIPPET_MAX_CHARS = 300


class ChatRequest(BaseModel):
    """Incoming request body for ``POST /api/v1/chat``."""

    model_config = ConfigDict(extra="forbid")

    session_id: Optional[UUID] = Field(
        default=None,
        description="Existing chat session UUID. When omitted/null, a new session is created.",
    )
    message: str = Field(
        ...,
        description="User question in Arabic or English (stripped; must not be empty).",
    )
    domain: Optional[ChatDomain] = Field(
        default=None,
        description="Optional domain hint ('advising' or 'internships').",
    )
    department: Optional[str] = Field(
        default=None,
        description="Optional department filter (e.g., 'CS').",
    )
    academic_year: Optional[str] = Field(
        default=None,
        description="Optional academic year filter (e.g., '2024-2025').",
    )

    @field_validator("message", mode="before")
    @classmethod
    def _strip_message(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("message")
    @classmethod
    def _validate_message_bounds(cls, value: str) -> str:
        if not value:
            raise ValueError("message must not be empty or whitespace-only")
        max_chars = settings.CHAT_MAX_MESSAGE_CHARS
        if len(value) > max_chars:
            raise ValueError(
                f"message length ({len(value)}) exceeds maximum of {max_chars} characters"
            )
        return value


CITATION_EXAMPLE: Dict[str, Any] = {
    "index": 1,
    "chunk_id": "cs_new_bylaws_25.md#0042",
    "source_file": "cs_new_bylaws_25.md",
    "section": "Article 15 > Graduation requirements",
    "page_numbers": [12, 13],
    "snippet": "Students must complete 138 credit hours to graduate ...",
    "score": 0.8731,
    "language": "en",
}


class Citation(BaseModel):
    """One source citation (Task 7.8): the single shared shape.

    The same model is used for the live ``citations`` SSE event, the JSON
    stored in ``chat_messages.citations`` and the reload response of
    ``GET /api/v1/sessions/{session_id}/messages``. Field names are fixed: the
    frontend and the Teams bot depend on them.

    Unknown extra fields are ignored rather than rejected, so a later optional
    field (for example citation verification, Task 3.10) does not break
    readers of stored rows or clients generated from this schema.
    """

    model_config = ConfigDict(
        extra="ignore",
        frozen=True,
        json_schema_extra={"examples": [CITATION_EXAMPLE]},
    )

    index: int = Field(
        ...,
        ge=1,
        description="1-based citation number matching [n] in the prompt context.",
    )
    chunk_id: str = Field(..., description="Stable chunk identifier.")
    source_file: str = Field(..., description="Source document filename.")
    section: Optional[str] = Field(
        default=None,
        description="Section heading or joined section hierarchy, if available.",
    )
    page_numbers: Optional[List[int]] = Field(
        default=None,
        description="1-based page numbers covered by the chunk, if available.",
    )
    snippet: Optional[str] = Field(
        ...,
        description=(
            "First ~300 characters of the chunk content. Always set for live "
            "citations; null only for a reloaded message stored in an older "
            "shape that had no snippet."
        ),
    )
    score: Optional[float] = Field(
        ...,
        description=(
            "Retrieval score of the chunk (cosine similarity in [-1.0, 1.0], or "
            "the reranker score when reranking is on). Always set for live "
            "citations; null only for a reloaded message stored in an older "
            "shape that had no score."
        ),
    )
    language: Optional[str] = Field(
        default=None,
        description="Detected chunk language ('ar', 'en', or 'mixed').",
    )

    @classmethod
    def from_chunk(cls, index: int, chunk: RetrievedChunk) -> Citation:
        """Build a sanitized ``Citation`` from a :class:`RetrievedChunk`."""
        from app.services.knowledge_sources import (
            TEAMS_QA_LABEL,
            is_teams_qa,
            teams_qa_answer,
            teams_qa_section,
        )

        if is_teams_qa(chunk):
            # Past internship Q&A (Task 2.16): labelled as such, month only,
            # and the snippet is the answer, never the past student's question.
            return cls(
                index=index,
                chunk_id=chunk.chunk_id,
                source_file=TEAMS_QA_LABEL,
                section=teams_qa_section(getattr(chunk, "source_month", None)),
                page_numbers=None,
                snippet=teams_qa_answer(chunk.content)[:_SNIPPET_MAX_CHARS],
                score=float(chunk.score),
                language=chunk.language,
            )
        section: str | None = chunk.section
        if section is None:
            hierarchy = getattr(chunk, "section_hierarchy", None)
            if isinstance(hierarchy, (list, tuple)) and hierarchy:
                section = " > ".join(str(part) for part in hierarchy if str(part))
            elif isinstance(hierarchy, str) and hierarchy.strip():
                section = hierarchy.strip()
            else:
                if chunk.domain == "internships":
                    from app.prompts.internships import (
                        infer_internships_chunk_section,
                    )

                    section = infer_internships_chunk_section(chunk)
                else:
                    from app.prompts.advising import infer_chunk_section

                    section = infer_chunk_section(chunk)

        raw_pages = getattr(chunk, "page_numbers", None)
        page_numbers: list[int] | None = None
        if isinstance(raw_pages, (list, tuple)):
            page_numbers = [int(p) for p in raw_pages]
        else:
            p_start = getattr(chunk, "page_start", None)
            p_end = getattr(chunk, "page_end", None)
            if isinstance(p_start, int) and isinstance(p_end, int):
                if p_start <= p_end:
                    page_numbers = list(range(p_start, p_end + 1))
                else:
                    page_numbers = [p_start]
            elif isinstance(p_start, int):
                page_numbers = [p_start]
            elif isinstance(p_end, int):
                page_numbers = [p_end]

        cleaned_content = chunk.content.strip()
        snippet = cleaned_content[:_SNIPPET_MAX_CHARS]

        return cls(
            index=index,
            chunk_id=chunk.chunk_id,
            source_file=chunk.source_file,
            section=section,
            page_numbers=page_numbers,
            snippet=snippet,
            score=float(chunk.score),
            language=chunk.language,
        )


class TokenEventPayload(BaseModel):
    """Payload for ``event: token`` SSE frames."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str


class CitationsEventPayload(BaseModel):
    """Payload for ``event: citations`` SSE frames."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    citations: List[Citation]


class DoneEventPayload(BaseModel):
    """Payload for ``event: done`` SSE frames."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: UUID
    user_message_id: UUID
    message_id: UUID
    latency_ms: int = Field(..., ge=0)


class ErrorEventDetail(BaseModel):
    """Inner error object for ``event: error`` SSE frames."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    message: str


class ErrorEventPayload(BaseModel):
    """Payload for ``event: error`` SSE frames (matches the HTTP error envelope)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    error: ErrorEventDetail


SESSION_MESSAGES_DEFAULT_LIMIT = 50
SESSION_MESSAGES_MAX_LIMIT = 200


class SessionMessage(BaseModel):
    """One message of a reloaded chat session (``user`` or ``assistant``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID = Field(..., description="Message id.")
    role: Literal["user", "assistant"] = Field(..., description="Author role.")
    content: str = Field(..., description="Message text as stored.")
    created_at: datetime = Field(..., description="When the message was stored (UTC).")
    citations: List[Citation] = Field(
        default_factory=list,
        description=(
            "Sources of an assistant message, in the same shape and order as "
            "the live ``citations`` SSE event. Always empty for user messages; "
            "empty for a stored row that cannot be read."
        ),
    )


class SessionMessagesResponse(BaseModel):
    """One page of ``GET /api/v1/sessions/{session_id}/messages``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: UUID = Field(..., description="The session these messages belong to.")
    messages: List[SessionMessage] = Field(
        ..., description="Messages in this page, oldest first."
    )
    next_cursor: Optional[str] = Field(
        default=None,
        description=(
            "Opaque cursor for the next page; pass it back as ``cursor``. "
            "``null`` on the last page."
        ),
    )
