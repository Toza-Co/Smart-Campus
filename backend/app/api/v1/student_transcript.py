"""Transcript route handler (``GET /api/v1/students/me/transcript``).

Not to be confused with ``transcripts.py`` (``/transcripts``), which handles
uploaded transcript files.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.deps.identity import get_current_student_id
from app.db.session import get_db
from app.schemas.transcript import TranscriptResponse
from app.services.transcript_service import (
    TranscriptService,
    build_transcript_service,
)

router = APIRouter(prefix="/students/me", tags=["students"])


def get_transcript_service(
    db: Annotated[Any, Depends(get_db)],
) -> TranscriptService:
    """FastAPI dependency providing a ``TranscriptService``."""
    return build_transcript_service(db)


@router.get(
    "/transcript",
    response_model=TranscriptResponse,
    summary="Get current student's full transcript",
)
async def get_my_transcript(
    student_id: Annotated[str, Depends(get_current_student_id)],
    service: Annotated[TranscriptService, Depends(get_transcript_service)],
) -> TranscriptResponse:
    """Return every attempt by term, the per-term GPA series and the summary."""
    return await service.get_transcript(student_id)
