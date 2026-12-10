"""Service layer for the student transcript (Task 7.10).

Shapes repository records into ``TranscriptResponse``. It decides two
presentation flags only (term ``status`` and row ``is_in_progress``); every
GPA and credit figure is taken from the views unchanged.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from decimal import Decimal
from typing import Optional

import asyncpg

from app.api.deps.identity import mask_student_id
from app.db.transcript_repository import (
    TranscriptRepository,
    TranscriptRowRecord,
    TranscriptTermRecord,
)
from app.schemas.transcript import (
    TranscriptCourseSchema,
    TranscriptResponse,
    TranscriptSummarySchema,
    TranscriptTermSchema,
)
from app.services.dashboard_service import StudentNotFoundError

logger = logging.getLogger(__name__)

_ZERO = Decimal("0")


def _num(value: Decimal) -> float:
    """Serialise like the dashboard: ``round(float(x), 2)``."""
    return round(float(value), 2)


def _opt(value: Optional[Decimal]) -> Optional[float]:
    return None if value is None else _num(value)


def _course(row: TranscriptRowRecord, term_in_progress: bool) -> TranscriptCourseSchema:
    return TranscriptCourseSchema(
        course_code=row.course_code,
        title=row.course_title,
        sub_type=row.sub_type,
        section=row.section,
        credits=_num(row.credits),
        grade=row.grade,
        credits_earned=_num(row.credits_earned),
        counts_for_gpa=row.counts_for_gpa,
        is_latest_attempt=row.is_latest_attempt,
        is_transfer=row.is_transfer,
        # Shared credit rule, or any ungraded row of a term not graded yet
        # (a zero-credit lab of the current term is still in progress).
        is_in_progress=row.is_in_progress_credit
        or (row.grade is None and term_in_progress),
    )


def _term(
    term: TranscriptTermRecord, rows: list[TranscriptRowRecord]
) -> TranscriptTermSchema:
    in_progress = term.graded_rows == 0
    return TranscriptTermSchema(
        year=term.year,
        term=term.season,
        term_id=term.term_id,
        status="in_progress" if in_progress else "completed",
        term_gpa=_opt(term.term_gpa),
        cum_gpa=_opt(term.cum_gpa),
        # An in-progress term's credits are reported only as in-progress credits.
        attempted_credits=_num(_ZERO if in_progress else term.attempted),
        earned_credits=_num(term.earned),
        in_progress_credits=_num(term.in_progress_credits),
        courses=[_course(r, in_progress) for r in rows],
    )


class TranscriptService:
    """Builds the transcript of one student."""

    def __init__(self, repository: TranscriptRepository) -> None:
        self._repo = repository

    async def get_transcript(self, student_id: str) -> TranscriptResponse:
        record = await self._repo.get_transcript(student_id)
        if record is None:
            logger.info("transcript: student %s not found", mask_student_id(student_id))
            raise StudentNotFoundError()

        rows_by_term: dict[str, list[TranscriptRowRecord]] = defaultdict(list)
        for row in record.rows:
            rows_by_term[row.term_id].append(row)

        s = record.summary
        logger.info(
            "transcript: student %s, %d terms, %d rows",
            mask_student_id(student_id),
            len(record.terms),
            len(record.rows),
        )
        return TranscriptResponse(
            curriculum=s.curriculum,
            data_as_of=s.data_as_of,
            summary=TranscriptSummarySchema(
                cum_gpa=_opt(s.cum_gpa),
                earned_credits=_num(s.earned_credits),
                transfer_credits=_num(s.transfer_credits),
                in_progress_credits=_num(s.in_progress_credits),
            ),
            terms=[_term(t, rows_by_term.get(t.term_id, [])) for t in record.terms],
        )


def build_transcript_service(db: asyncpg.Connection) -> TranscriptService:
    """Construct the default ``TranscriptService`` backed by ``db``."""
    return TranscriptService(TranscriptRepository(db))
