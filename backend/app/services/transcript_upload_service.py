"""Service layer and background worker for async transcript PDF uploads (Task 7.3 Part B).

Disabled by default behind ``TRANSCRIPT_UPLOAD_ENABLED=False`` (returns 404
``feature_disabled``). Even if enabled, background parsing NEVER writes to the
spreadsheet-owned student tables (``students``, ``terms``, ``enrollments``,
``courses``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Protocol, Sequence, cast, runtime_checkable
from uuid import UUID

import asyncpg
from fastapi import UploadFile

from app.core.config import Settings
from app.core.errors import AppError
from app.db.transcript_uploads_repository import TranscriptUploadsRepository
from app.schemas.transcripts import (
    TranscriptUploadAcceptedResponse,
    TranscriptUploadStatus,
    TranscriptUploadStatusResponse,
)
from app.services.document_parser import (
    CorruptedDocumentError,
    DocumentParserError,
    EmptyDocumentError,
    EncryptedDocumentError,
    EnrollmentRow,
    parse_pdf,
)

logger = logging.getLogger(__name__)

_CHUNK_SIZE_BYTES = 64 * 1024
_PDF_MAGIC = b"%PDF-"
_PAGE_OBJECT_RE = re.compile(rb"/Type\s*/Page\b")
_STUDENT_ID_LINE_RE = re.compile(r"Student\s*ID\s*[:=-]?\s*(\d{1,9})\b", re.IGNORECASE)
_ENROLLMENT_LINE_RE = re.compile(
    r"^\s*(?P<year>20\d{2})\s+(?P<term>FALL|SPRG|SUMMER)\s*\|\s*"
    r"(?P<curriculum>[A-Za-z0-9_-]+)\s*\|\s*(?P<dept>[A-Za-z0-9_-]+)\s*\|\s*"
    r"(?P<course>[A-Za-z]{2,6}\s*\d{3}[A-Za-z]?)\s*\|\s*"
    r"(?P<sub_type>LECT|TUT|LAB|PRAC|PROJ)\s*\|\s*"
    r"(?P<section>[A-Za-z0-9]+)\s*\|\s*"
    r"(?P<credits>\d+(?:\.\d+)?)\s*(?:\|\s*(?P<grade>[A-Za-z+-]*))?\s*$",
    re.IGNORECASE,
)


class UnreadableTranscriptError(Exception):
    """Raised when a transcript PDF is corrupt, encrypted, or unreadable."""


@dataclass(frozen=True)
class ParsedTranscript:
    """Output of ``TranscriptParser.parse`` ready for DB upsert."""

    student_id: Optional[str]
    rows: tuple[EnrollmentRow, ...]


@runtime_checkable
class TranscriptParser(Protocol):
    """Protocol for synchronous PDF transcript parsers run in a worker thread."""

    def parse(self, pdf_path: Path, expected_student_id: str) -> ParsedTranscript:
        """Parse ``pdf_path`` into a ``ParsedTranscript``."""
        ...


class DefaultPdfTranscriptParser:
    """Default adapter backed by ``parse_pdf`` from ``app.services.document_parser``."""

    def parse(self, pdf_path: Path, expected_student_id: str) -> ParsedTranscript:
        try:
            doc = parse_pdf(pdf_path)
        except (
            CorruptedDocumentError,
            EncryptedDocumentError,
            EmptyDocumentError,
            DocumentParserError,
        ) as exc:
            raise UnreadableTranscriptError(str(exc)) from exc
        except Exception as exc:
            raise UnreadableTranscriptError("Failed to read PDF transcript.") from exc

        text = doc.body or ""
        found_student_id: Optional[str] = None
        sid_match = _STUDENT_ID_LINE_RE.search(text)
        if sid_match:
            found_student_id = sid_match.group(1).zfill(9)

        effective_sid = int(found_student_id or expected_student_id)
        rows: List[EnrollmentRow] = []
        for line in text.splitlines():
            m = _ENROLLMENT_LINE_RE.match(line)
            if not m:
                continue
            raw_grade = (m.group("grade") or "").strip().upper()
            rows.append(
                EnrollmentRow(
                    student_id=effective_sid,
                    academic_year=int(m.group("year")),
                    term=m.group("term").upper(),
                    curriculum=m.group("curriculum").upper(),
                    department=m.group("dept").upper(),
                    course_id=re.sub(r"\s+", " ", m.group("course").strip().upper()),
                    course_sub_type=m.group("sub_type").upper(),
                    course_section=m.group("section"),
                    credits=float(m.group("credits")),
                    grade=raw_grade if raw_grade else None,
                )
            )
        return ParsedTranscript(student_id=found_student_id, rows=tuple(rows))


_SEMAPHORES_BY_CONCURRENCY: Dict[int, asyncio.Semaphore] = {}


def _get_worker_semaphore(concurrency: int) -> asyncio.Semaphore:
    sem = _SEMAPHORES_BY_CONCURRENCY.get(concurrency)
    if sem is None:
        sem = asyncio.Semaphore(max(1, concurrency))
        _SEMAPHORES_BY_CONCURRENCY[concurrency] = sem
    return sem


def _safe_unlink(path: Optional[Path]) -> None:
    if path is None:
        return
    try:
        if path.exists():
            os.unlink(path)
    except OSError:
        pass


class TranscriptUploadService:
    """Validates, queues, and processes transcript PDF uploads."""

    def __init__(
        self,
        repository: TranscriptUploadsRepository,
        settings: Settings,
        *,
        parser: Optional[TranscriptParser] = None,
    ) -> None:
        self._repo = repository
        self._settings = settings
        self._parser: TranscriptParser = parser or DefaultPdfTranscriptParser()

    def _ensure_enabled(self) -> None:
        if not self._settings.TRANSCRIPT_UPLOAD_ENABLED:
            raise AppError(
                "Transcript upload feature is disabled.",
                code="feature_disabled",
                status_code=404,
            )

    async def stream_and_validate_upload(self, upload_file: UploadFile) -> Path:
        """Stream upload in chunks to a temporary file while enforcing limits.

        Never buffers an unbounded request body into memory.
        """
        self._ensure_enabled()
        max_bytes = int(self._settings.TRANSCRIPT_MAX_MB * 1024 * 1024)
        temp_path: Optional[Path] = None
        total_bytes = 0
        header_buf = bytearray()
        page_Markers = 0
        tail = b""

        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
                temp_path = Path(tmp.name)
                while True:
                    chunk = await upload_file.read(_CHUNK_SIZE_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if len(header_buf) < len(_PDF_MAGIC):
                        needed = len(_PDF_MAGIC) - len(header_buf)
                        header_buf.extend(chunk[:needed])
                        if (
                            len(header_buf) == len(_PDF_MAGIC)
                            and bytes(header_buf) != _PDF_MAGIC
                        ):
                            raise AppError(
                                "Uploaded file must be a PDF starting with %PDF-.",
                                code="unsupported_media_type",
                                status_code=415,
                            )
                    if total_bytes > max_bytes:
                        raise AppError(
                            f"Uploaded PDF exceeds the {self._settings.TRANSCRIPT_MAX_MB} MB limit.",
                            code="file_too_large",
                            status_code=413,
                        )
                    window = tail + chunk
                    page_Markers += len(_PAGE_OBJECT_RE.findall(window))
                    tail = window[-32:]
                    tmp.write(chunk)

            if total_bytes == 0:
                raise AppError(
                    "Uploaded PDF file is empty.",
                    code="empty_file",
                    status_code=422,
                )
            if bytes(header_buf) != _PDF_MAGIC:
                raise AppError(
                    "Uploaded file must be a PDF starting with %PDF-.",
                    code="unsupported_media_type",
                    status_code=415,
                )
            if page_Markers > self._settings.TRANSCRIPT_MAX_PAGES:
                raise AppError(
                    f"PDF page count ({page_Markers}) exceeds the limit of "
                    f"{self._settings.TRANSCRIPT_MAX_PAGES} pages.",
                    code="invalid_pdf",
                    status_code=422,
                )
            return temp_path
        except Exception:
            _safe_unlink(temp_path)
            raise

    async def enqueue_upload(
        self, student_id: str, upload_file: UploadFile
    ) -> tuple[TranscriptUploadAcceptedResponse, Path]:
        """Validate upload, create a ``queued`` job row, and return job + temp path."""
        temp_path = await self.stream_and_validate_upload(upload_file)
        try:
            record = await self._repo.create_job(student_id)
        except Exception:
            _safe_unlink(temp_path)
            raise
        return (
            TranscriptUploadAcceptedResponse(
                upload_id=record.upload_id,
                status="queued",
            ),
            temp_path,
        )

    async def process_upload_job(
        self,
        upload_id: UUID,
        student_id: str,
        temp_path: Path,
    ) -> None:
        """Background worker that parses the PDF and upserts academic records."""
        start = time.perf_counter()
        sem = _get_worker_semaphore(self._settings.TRANSCRIPT_WORKER_CONCURRENCY)
        final_status = "failed"
        error_code: Optional[str] = None

        try:
            async with sem:
                await self._repo.mark_processing(upload_id)
                await asyncio.wait_for(
                    self._execute_parse_and_upsert(student_id, temp_path),
                    timeout=self._settings.TRANSCRIPT_JOB_TIMEOUT_SECONDS,
                )
                await self._repo.mark_succeeded(upload_id)
                final_status = "succeeded"
        except asyncio.TimeoutError:
            error_code = "job_timeout"
            await self._repo.mark_failed(
                upload_id,
                error_code=error_code,
                error_message="Transcript processing timed out.",
            )
        except _StudentMismatchJobError as exc:
            error_code = "student_mismatch"
            await self._repo.mark_failed(
                upload_id,
                error_code=error_code,
                error_message=str(exc),
            )
        except _ImportedDataReadOnlyError as exc:
            error_code = "imported_data_readonly"
            await self._repo.mark_failed(
                upload_id,
                error_code=error_code,
                error_message=str(exc),
            )
        except UnreadableTranscriptError as exc:
            error_code = "unreadable_pdf"
            await self._repo.mark_failed(
                upload_id,
                error_code=error_code,
                error_message=str(exc),
            )
        except Exception:
            error_code = "processing_failed"
            await self._repo.mark_failed(
                upload_id,
                error_code=error_code,
                error_message="Failed to import transcript records into the database.",
            )
        finally:
            _safe_unlink(temp_path)
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            logger.info(
                "transcript_upload_job upload_id=%s status=%s duration_ms=%s error_code=%s",
                upload_id,
                final_status,
                duration_ms,
                error_code,
            )

    async def _execute_parse_and_upsert(self, student_id: str, temp_path: Path) -> None:
        parsed = await asyncio.to_thread(self._parser.parse, temp_path, student_id)
        if parsed.student_id is not None:
            normalized_parsed = parsed.student_id.strip().zfill(9)
            if normalized_parsed != student_id.strip().zfill(9):
                raise _StudentMismatchJobError(
                    "Transcript student ID does not match the authenticated student."
                )

        # Safeguard (Issue #33): transcript uploads must NEVER write to the
        # spreadsheet-owned tables (students, terms, enrollments, courses).
        raise _ImportedDataReadOnlyError(
            "Transcript upload cannot modify spreadsheet-imported student records."
        )

    async def get_upload_status(
        self, upload_id: UUID, student_id: str
    ) -> TranscriptUploadStatusResponse:
        """Fetch job status scoped to ``student_id`` (404 if missing or unowned)."""
        self._ensure_enabled()
        record = await self._repo.get_job_for_student(upload_id, student_id)
        if record is None:
            raise AppError(
                "Transcript upload job not found.",
                code="upload_not_found",
                status_code=404,
            )
        return TranscriptUploadStatusResponse(
            upload_id=record.upload_id,
            status=cast(TranscriptUploadStatus, record.status),
            error_code=record.error_code,
            error_message=record.error_message,
            created_at=record.created_at,
            finished_at=record.finished_at,
        )


class _StudentMismatchJobError(Exception):
    """Internal marker when a transcript belongs to a different student."""


class _ImportedDataReadOnlyError(Exception):
    """Internal marker blocking writes to spreadsheet-imported student tables."""


def build_transcript_upload_service(
    pool: asyncpg.Pool,
    settings: Settings,
    *,
    parser: Optional[TranscriptParser] = None,
) -> TranscriptUploadService:
    """Construct a ``TranscriptUploadService``."""
    return TranscriptUploadService(
        TranscriptUploadsRepository(pool),
        settings,
        parser=parser,
    )


__all__: Sequence[str] = (
    "DefaultPdfTranscriptParser",
    "ParsedTranscript",
    "TranscriptParser",
    "TranscriptUploadService",
    "UnreadableTranscriptError",
    "build_transcript_upload_service",
)
