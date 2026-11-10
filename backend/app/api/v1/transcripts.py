"""Async transcript upload and status route handlers (Task 7.3 Part B)."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Request,
    UploadFile,
    status,
)

from app.api.deps.identity import get_current_student_id
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.schemas.transcripts import (
    TranscriptUploadAcceptedResponse,
    TranscriptUploadStatusResponse,
)
from app.services.transcript_upload_service import (
    TranscriptUploadService,
    build_transcript_upload_service,
)

router = APIRouter(prefix="/transcripts", tags=["transcripts"])


def get_transcript_upload_service(
    request: Request,
    db: Annotated[Any, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TranscriptUploadService:
    """FastAPI dependency providing a ``TranscriptUploadService``."""
    pool = getattr(request.app.state, "db_pool", None) or db
    return build_transcript_upload_service(pool, settings)


@router.post(
    "/upload",
    response_model=TranscriptUploadAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a student transcript PDF for asynchronous parsing",
)
async def upload_transcript(
    background_tasks: BackgroundTasks,
    student_id: Annotated[str, Depends(get_current_student_id)],
    service: Annotated[TranscriptUploadService, Depends(get_transcript_upload_service)],
    file: Annotated[UploadFile, File(description="Student transcript PDF file")],
) -> TranscriptUploadAcceptedResponse:
    """Validate the uploaded PDF and schedule background parsing and DB upsert."""
    accepted, temp_path = await service.enqueue_upload(student_id, file)
    background_tasks.add_task(
        service.process_upload_job,
        accepted.upload_id,
        student_id,
        temp_path,
    )
    return accepted


@router.get(
    "/uploads/{upload_id}",
    response_model=TranscriptUploadStatusResponse,
    summary="Get status of a transcript upload job",
)
async def get_transcript_upload_status(
    upload_id: UUID,
    student_id: Annotated[str, Depends(get_current_student_id)],
    service: Annotated[TranscriptUploadService, Depends(get_transcript_upload_service)],
) -> TranscriptUploadStatusResponse:
    """Return the current status of ``upload_id`` scoped to the owning student."""
    return await service.get_upload_status(upload_id, student_id)
