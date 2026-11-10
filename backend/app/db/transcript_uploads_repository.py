"""Database repository for ``transcript_uploads`` job tracking (Task 7.3 Part B)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

import asyncpg


@dataclass(frozen=True)
class TranscriptUploadRecord:
    """Row from ``transcript_uploads``."""

    upload_id: UUID
    student_id: str
    status: str
    error_code: Optional[str]
    error_message: Optional[str]
    created_at: datetime
    finished_at: Optional[datetime]


class TranscriptUploadsRepository:
    """CRUD operations on ``transcript_uploads``."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    @property
    def pool(self) -> Any:
        return self._pool

    async def create_job(self, student_id: str) -> TranscriptUploadRecord:
        """Insert a new ``queued`` upload job for ``student_id``."""
        row = await self._pool.fetchrow(
            """
            INSERT INTO transcript_uploads (student_id, status)
            VALUES ($1, 'queued')
            RETURNING id, student_id, status, error_code, error_message,
                      created_at, finished_at
            """,
            student_id,
        )
        assert row is not None
        return self._to_record(row)

    async def mark_processing(self, upload_id: UUID) -> None:
        """Transition job status from ``queued`` to ``processing``."""
        await self._pool.execute(
            """
            UPDATE transcript_uploads
            SET status = 'processing'
            WHERE id = $1
            """,
            upload_id,
        )

    async def mark_succeeded(self, upload_id: UUID) -> None:
        """Transition job status to ``succeeded`` with ``finished_at = now()``."""
        await self._pool.execute(
            """
            UPDATE transcript_uploads
            SET status = 'succeeded',
                error_code = NULL,
                error_message = NULL,
                finished_at = now()
            WHERE id = $1
            """,
            upload_id,
        )

    async def mark_failed(
        self,
        upload_id: UUID,
        *,
        error_code: str,
        error_message: str,
    ) -> None:
        """Transition job status to ``failed`` with error metadata."""
        await self._pool.execute(
            """
            UPDATE transcript_uploads
            SET status = 'failed',
                error_code = $2,
                error_message = $3,
                finished_at = now()
            WHERE id = $1
            """,
            upload_id,
            error_code,
            error_message,
        )

    async def get_job_for_student(
        self, upload_id: UUID, student_id: str
    ) -> Optional[TranscriptUploadRecord]:
        """Fetch an upload job scoped to ``student_id`` (returns None if not owned)."""
        row = await self._pool.fetchrow(
            """
            SELECT id, student_id, status, error_code, error_message,
                   created_at, finished_at
            FROM transcript_uploads
            WHERE id = $1 AND student_id = $2
            """,
            upload_id,
            student_id,
        )
        if row is None:
            return None
        return self._to_record(row)

    @staticmethod
    def _to_record(row: asyncpg.Record) -> TranscriptUploadRecord:
        return TranscriptUploadRecord(
            upload_id=row["id"],
            student_id=str(row["student_id"]),
            status=str(row["status"]),
            error_code=row["error_code"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            finished_at=row["finished_at"],
        )
