"""Pydantic v2 schemas for async transcript upload and status endpoints (Task 7.3 Part B)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

TranscriptUploadStatus = Literal["queued", "processing", "succeeded", "failed"]


class TranscriptUploadAcceptedResponse(BaseModel):
    """202 Accepted response for ``POST /api/v1/transcripts/upload``."""

    model_config = ConfigDict(extra="forbid")

    upload_id: UUID = Field(..., description="Unique identifier for the upload job.")
    status: Literal["queued"] = Field(
        default="queued",
        description="Initial background job status ('queued').",
    )


class TranscriptUploadStatusResponse(BaseModel):
    """Response for ``GET /api/v1/transcripts/uploads/{upload_id}``."""

    model_config = ConfigDict(extra="forbid")

    upload_id: UUID = Field(..., description="Unique identifier for the upload job.")
    status: TranscriptUploadStatus = Field(
        ...,
        description="Current job state: 'queued', 'processing', 'succeeded', or 'failed'.",
    )
    error_code: Optional[str] = Field(
        default=None,
        description="Machine-readable error code when status is 'failed'.",
    )
    error_message: Optional[str] = Field(
        default=None,
        description="Human-readable error description when status is 'failed'.",
    )
    created_at: datetime = Field(
        ...,
        description="Timestamp when the upload job was created.",
    )
    finished_at: Optional[datetime] = Field(
        default=None,
        description="Timestamp when the background job completed or failed.",
    )
