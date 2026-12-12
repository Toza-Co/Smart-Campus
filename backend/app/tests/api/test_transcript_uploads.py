"""Tests for Task 7.3 Part B: async transcript PDF upload and status APIs."""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.v1.transcripts import get_transcript_upload_service
from app.core.config import get_settings, settings
from app.db.session import get_db
from app.ingestion.store import apply_migration, create_pool, migrate_database
from app.main import create_app
from app.services.document_parser import EnrollmentRow
from app.services.transcript_upload_service import (
    ParsedTranscript,
    TranscriptParser,
    build_transcript_upload_service,
)
from tests.pdf_factory import build_encrypted_pdf, build_pdf


def _make_pdf_bytes(page_texts: list[str]) -> bytes:
    return build_pdf([[(72.0, 720.0, t)] for t in page_texts])


def _make_encrypted_pdf_bytes() -> bytes:
    return build_encrypted_pdf([[(72.0, 720.0, "Secret transcript")]])


@pytest_asyncio.fixture
async def db_pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL)
    await apply_migration(pool)
    await pool.execute(
        "TRUNCATE transcript_uploads, enrollments, students, terms, courses, programs "
        "RESTART IDENTITY CASCADE"
    )
    for code, title, credits in (
        ("CSCI 101", "Introduction to CS", 3),
        ("CSCI 102", "Structured Programming", 3),
        ("MATH 121", "Calculus I", 3),
    ):
        cid = await pool.fetchval(
            "INSERT INTO courses (canonical_code, title, default_credits) "
            "VALUES ($1, $2, $3) RETURNING course_id",
            code,
            title,
            Decimal(credits),
        )
        await pool.execute(
            "INSERT INTO course_codes (code, course_id, is_primary) VALUES ($1, $2, TRUE)",
            code,
            cid,
        )
    # CSCI 102 requires CSCI 101
    c101 = await pool.fetchval(
        "SELECT course_id FROM courses WHERE canonical_code = 'CSCI 101'"
    )
    c102 = await pool.fetchval(
        "SELECT course_id FROM courses WHERE canonical_code = 'CSCI 102'"
    )
    gid = await pool.fetchval(
        "INSERT INTO prerequisite_groups (course_id) VALUES ($1) RETURNING group_id",
        c102,
    )
    await pool.execute(
        "INSERT INTO course_prerequisites "
        "(group_id, course_id, requires_course_id, type) VALUES ($1, $2, $3, 'prerequisite')",
        gid,
        c102,
        c101,
    )
    try:
        yield pool
    finally:
        await pool.close()


class FakeTranscriptParser:
    """Fast injectable ``TranscriptParser`` for deterministic worker tests."""

    def __init__(
        self,
        *,
        parsed: ParsedTranscript | None = None,
        error: Exception | None = None,
    ) -> None:
        self._parsed = parsed
        self._error = error
        self.seen_paths: list[Path] = []

    def parse(self, pdf_path: Path, expected_student_id: str) -> ParsedTranscript:
        self.seen_paths.append(pdf_path)
        assert pdf_path.exists(), "Temp PDF must exist while parser runs"
        if self._error is not None:
            raise self._error
        assert self._parsed is not None
        return self._parsed


def _make_upload_app(
    pool: asyncpg.Pool,
    *,
    enabled: bool = True,
    max_mb: int = 10,
    max_pages: int = 30,
    parser: TranscriptParser | None = None,
):
    app = create_app()
    test_settings = settings.model_copy(
        update={
            "AUTH_MODE": "dev",
            "TRANSCRIPT_UPLOAD_ENABLED": enabled,
            "TRANSCRIPT_MAX_MB": max_mb,
            "TRANSCRIPT_MAX_PAGES": max_pages,
        }
    )
    app.dependency_overrides[get_db] = lambda: pool
    app.dependency_overrides[get_settings] = lambda: test_settings
    if parser is not None:
        app.dependency_overrides[get_transcript_upload_service] = lambda: (
            build_transcript_upload_service(pool, test_settings, parser=parser)
        )
    return app


@pytest.mark.asyncio
async def test_upload_disabled_returns_404_feature_disabled(
    db_pool: asyncpg.Pool,
) -> None:
    app = _make_upload_app(db_pool, enabled=False)
    transport = ASGITransport(app=app)
    pdf_bytes = _make_pdf_bytes(["Student ID: 000000201"])
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_post = await client.post(
            "/api/v1/transcripts/upload",
            headers={"X-Student-Id": "000000201"},
            files={"file": ("transcript.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_post.status_code == 404
        assert r_post.json()["error"]["code"] == "feature_disabled"

        r_get = await client.get(
            "/api/v1/transcripts/uploads/00000000-0000-0000-0000-000000000001",
            headers={"X-Student-Id": "000000201"},
        )
        assert r_get.status_code == 404
        assert r_get.json()["error"]["code"] == "feature_disabled"


@pytest.mark.asyncio
async def test_upload_rejects_empty_wrong_magic_oversized_and_too_many_pages(
    db_pool: asyncpg.Pool,
) -> None:
    app = _make_upload_app(db_pool, enabled=True, max_mb=1, max_pages=2)
    transport = ASGITransport(app=app)
    headers = {"X-Student-Id": "000000201"}

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Empty file -> 422 empty_file
        r_empty = await client.post(
            "/api/v1/transcripts/upload",
            headers=headers,
            files={"file": ("empty.pdf", b"", "application/pdf")},
        )
        assert r_empty.status_code == 422
        assert r_empty.json()["error"]["code"] == "empty_file"

        # 2. Wrong magic bytes (a text file named .pdf) -> 415 unsupported_media_type
        r_magic = await client.post(
            "/api/v1/transcripts/upload",
            headers=headers,
            files={
                "file": (
                    "fake.pdf",
                    b"Hello world, not a PDF at all!",
                    "application/pdf",
                )
            },
        )
        assert r_magic.status_code == 415
        assert r_magic.json()["error"]["code"] == "unsupported_media_type"

        # 3. Oversized file (> 1 MB) -> 413 file_too_large
        oversized_payload = b"%PDF-1.4\n" + (b"0" * (1024 * 1024 + 1024))
        r_large = await client.post(
            "/api/v1/transcripts/upload",
            headers=headers,
            files={"file": ("huge.pdf", oversized_payload, "application/pdf")},
        )
        assert r_large.status_code == 413
        assert r_large.json()["error"]["code"] == "file_too_large"

        # 4. Page count > max_pages (3 pages > 2 limit) -> 422 invalid_pdf
        three_page_pdf = _make_pdf_bytes(["Page 1", "Page 2", "Page 3"])
        r_pages = await client.post(
            "/api/v1/transcripts/upload",
            headers=headers,
            files={"file": ("three.pdf", three_page_pdf, "application/pdf")},
        )
        assert r_pages.status_code == 422
        assert r_pages.json()["error"]["code"] == "invalid_pdf"


@pytest.mark.asyncio
async def test_upload_enabled_cannot_modify_imported_rows_and_deletes_temp_file(
    db_pool: asyncpg.Pool,
) -> None:
    # Seed an existing imported student and enrollment row that upload MUST NOT touch
    await db_pool.execute(
        "INSERT INTO terms (term_id, academic_year, season, term_order) "
        "VALUES ('2024FALL', '2024-2025', 'FALL', 20243)"
    )
    await db_pool.execute(
        "INSERT INTO students (student_id, curriculum, department) "
        "VALUES (201, 'Computer Science', 'Computer Science')"
    )
    c101 = await db_pool.fetchval(
        "SELECT course_id FROM courses WHERE canonical_code = 'CSCI 101'"
    )
    await db_pool.execute(
        "INSERT INTO enrollments (student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (201, '2024FALL', $1, 'CSCI 101', 'LECT', '01', 3, 'C')",
        c101,
    )

    fake_parser = FakeTranscriptParser(
        parsed=ParsedTranscript(
            student_id="000000201",
            rows=(
                EnrollmentRow(
                    student_id=201,
                    academic_year=2024,
                    term="FALL",
                    curriculum="CS25",
                    department="CS",
                    course_id="CSCI 101",
                    course_sub_type="LECT",
                    course_section="01",
                    credits=3.0,
                    grade="A",
                ),
            ),
        )
    )
    app = _make_upload_app(db_pool, enabled=True, parser=fake_parser)
    transport = ASGITransport(app=app)
    pdf_bytes = _make_pdf_bytes(["Student ID: 000000201"])

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_up = await client.post(
            "/api/v1/transcripts/upload",
            headers={"X-Student-Id": "000000201"},
            files={"file": ("transcript.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_up.status_code == 202
        up_body = r_up.json()
        assert up_body["status"] == "queued"
        upload_id = up_body["upload_id"]

        # Temp file must be deleted after background task completion
        assert len(fake_parser.seen_paths) == 1
        assert not fake_parser.seen_paths[0].exists()

        # Job fails cleanly with imported_data_readonly (never mutating imported tables)
        r_status = await client.get(
            f"/api/v1/transcripts/uploads/{upload_id}",
            headers={"X-Student-Id": "000000201"},
        )
        assert r_status.status_code == 200
        st_body = r_status.json()
        assert st_body["status"] == "failed"
        assert st_body["error_code"] == "imported_data_readonly"
        assert st_body["finished_at"] is not None

        # Another student probing the same upload_id -> 404 upload_not_found
        r_other = await client.get(
            f"/api/v1/transcripts/uploads/{upload_id}",
            headers={"X-Student-Id": "000000202"},
        )
        assert r_other.status_code == 404
        assert r_other.json()["error"]["code"] == "upload_not_found"

        # Existing imported student & enrollment row must be completely untouched
        row_count = await db_pool.fetchval(
            "SELECT count(*) FROM enrollments WHERE student_id = 201"
        )
        grade = await db_pool.fetchval(
            "SELECT grade FROM enrollments WHERE student_id = 201"
        )
        curriculum = await db_pool.fetchval(
            "SELECT curriculum FROM students WHERE student_id = 201"
        )
        assert row_count == 1
        assert grade == "C"
        assert curriculum == "Computer Science"

        # Even a 0-row parsed PDF fails with imported_data_readonly (never silently succeeds)
        empty_parser = FakeTranscriptParser(
            parsed=ParsedTranscript(student_id="000000201", rows=())
        )
        app_empty = _make_upload_app(db_pool, enabled=True, parser=empty_parser)
        async with AsyncClient(
            transport=ASGITransport(app=app_empty), base_url="http://test"
        ) as c2:
            r_empty = await c2.post(
                "/api/v1/transcripts/upload",
                headers={"X-Student-Id": "000000201"},
                files={"file": ("empty_rows.pdf", pdf_bytes, "application/pdf")},
            )
            assert r_empty.status_code == 202
            empty_id = r_empty.json()["upload_id"]
            r_st2 = await c2.get(
                f"/api/v1/transcripts/uploads/{empty_id}",
                headers={"X-Student-Id": "000000201"},
            )
            assert r_st2.json()["status"] == "failed"
            assert r_st2.json()["error_code"] == "imported_data_readonly"


@pytest.mark.asyncio
async def test_corrupt_or_encrypted_pdf_ends_in_failed_unreadable_pdf(
    db_pool: asyncpg.Pool,
) -> None:
    # Use the real DefaultPdfTranscriptParser (via parse_pdf) on corrupt and encrypted PDFs
    app = _make_upload_app(db_pool, enabled=True)
    transport = ASGITransport(app=app)
    headers = {"X-Student-Id": "000000201"}

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for payload in (
            b"%PDF-1.4\ncorrupt-not-a-valid-xref",
            _make_encrypted_pdf_bytes(),
        ):
            r_up = await client.post(
                "/api/v1/transcripts/upload",
                headers=headers,
                files={"file": ("bad.pdf", payload, "application/pdf")},
            )
            assert r_up.status_code == 202
            upload_id = r_up.json()["upload_id"]

            r_status = await client.get(
                f"/api/v1/transcripts/uploads/{upload_id}",
                headers=headers,
            )
            assert r_status.status_code == 200
            st = r_status.json()
            assert st["status"] == "failed"
            assert st["error_code"] == "unreadable_pdf"


@pytest.mark.asyncio
async def test_student_mismatch_ends_in_failed_with_no_academic_table_changes(
    db_pool: asyncpg.Pool,
) -> None:
    mismatch_parser = FakeTranscriptParser(
        parsed=ParsedTranscript(
            student_id="000000999",
            rows=(
                EnrollmentRow(
                    student_id=999,
                    academic_year=2024,
                    term="FALL",
                    curriculum="CS25",
                    department="CS",
                    course_id="CSCI 101",
                    course_sub_type="LECT",
                    course_section="01",
                    credits=3.0,
                    grade="A",
                ),
            ),
        )
    )
    app = _make_upload_app(db_pool, enabled=True, parser=mismatch_parser)
    transport = ASGITransport(app=app)
    pdf_bytes = _make_pdf_bytes(["Student ID: 000000999"])

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_up = await client.post(
            "/api/v1/transcripts/upload",
            headers={"X-Student-Id": "000000201"},
            files={"file": ("mismatch.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_up.status_code == 202
        upload_id = r_up.json()["upload_id"]

        r_status = await client.get(
            f"/api/v1/transcripts/uploads/{upload_id}",
            headers={"X-Student-Id": "000000201"},
        )
        assert r_status.status_code == 200
        st = r_status.json()
        assert st["status"] == "failed"
        assert st["error_code"] == "student_mismatch"

    # Verify zero rows were written to students or enrollments
    student_count = await db_pool.fetchval("SELECT count(*) FROM students")
    enrollment_count = await db_pool.fetchval("SELECT count(*) FROM enrollments")
    assert student_count == 0
    assert enrollment_count == 0
