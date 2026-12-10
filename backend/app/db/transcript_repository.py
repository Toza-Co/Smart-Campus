"""Database repository for the student transcript (``v_transcript``, ``v_term_gpa``).

Three queries, one per concern, run in one read-only REPEATABLE READ
transaction so the summary, the term series and the rows come from the same
snapshot:

1. ``_SUMMARY_SQL``: student header and cumulative figures (latest
   ``v_term_gpa`` row, picked exactly as the dashboard picks it).
2. ``_TERMS_SQL``: one row per term from ``v_term_gpa``, plus per-term counts
   needed to decide whether the term is still in progress.
3. ``_ROWS_SQL``: every attempt from ``v_transcript`` (one row per component).

No GPA, credit, repeat or transfer arithmetic happens in Python: all figures
come from the views, and the in-progress credit rule is the shared one in
``app.db.credit_rules``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from app.db.credit_rules import in_progress_credit_sql

_SUMMARY_SQL = """
SELECT
    COALESCE(s.curriculum, s.program) AS curriculum,
    s.created_at AS data_as_of,
    g.cum_gpa,
    COALESCE(g.cum_earned, 0::numeric) AS earned_credits,
    COALESCE(g.cum_transfer, 0::numeric) AS transfer_credits,
    COALESCE(ip.in_progress_credits, 0::numeric) AS in_progress_credits
FROM students s
LEFT JOIN LATERAL (
    SELECT vt.cum_gpa, vt.cum_earned, vt.cum_transfer
    FROM v_term_gpa vt
    JOIN terms tm ON tm.term_id = vt.term_id
    WHERE vt.student_id = s.student_id
    ORDER BY tm.term_order DESC
    LIMIT 1
) g ON TRUE
LEFT JOIN LATERAL (
    SELECT COALESCE(SUM(e.credits), 0::numeric) AS in_progress_credits
    FROM enrollments e
    WHERE e.student_id = s.student_id
      AND {in_progress}
) ip ON TRUE
WHERE s.student_id = $1
""".format(in_progress=in_progress_credit_sql("e"))

# term_order = calendar year * 10 + season rank (see load_student_records.term_for),
# so term_order / 10 is the calendar year shown to the student.
_TERMS_SQL = """
SELECT
    g.term_id,
    t.season,
    t.term_order / 10 AS year,
    g.term_gpa,
    g.cum_gpa,
    g.attempted,
    g.earned,
    st.graded_rows,
    st.in_progress_credits
FROM v_term_gpa g
JOIN terms t ON t.term_id = g.term_id
JOIN (
    SELECT
        e.term_id,
        COUNT(*) FILTER (WHERE e.grade IS NOT NULL) AS graded_rows,
        COALESCE(SUM(e.credits) FILTER (WHERE {in_progress}), 0::numeric)
            AS in_progress_credits
    FROM enrollments e
    WHERE e.student_id = $1
    GROUP BY e.term_id
) st ON st.term_id = g.term_id
WHERE g.student_id = $1
ORDER BY t.term_order
""".format(in_progress=in_progress_credit_sql("e"))

_ROWS_SQL = """
SELECT
    v.term_id,
    v.course_code,
    v.course_title,
    v.sub_type,
    v.section,
    v.credits,
    v.grade,
    v.credits_earned,
    v.counts_for_gpa,
    v.is_latest_attempt,
    v.is_transfer,
    {in_progress} AS is_in_progress_credit
FROM v_transcript v
WHERE v.student_id = $1
ORDER BY v.term_order, v.course_code, v.sub_type, v.section, v.enrollment_id
""".format(in_progress=in_progress_credit_sql("v"))


@dataclass(frozen=True)
class TranscriptSummaryRecord:
    curriculum: Optional[str]
    data_as_of: datetime
    cum_gpa: Optional[Decimal]
    earned_credits: Decimal
    transfer_credits: Decimal
    in_progress_credits: Decimal


@dataclass(frozen=True)
class TranscriptTermRecord:
    term_id: str
    season: str
    year: int
    term_gpa: Optional[Decimal]
    cum_gpa: Optional[Decimal]
    attempted: Decimal
    earned: Decimal
    graded_rows: int
    in_progress_credits: Decimal


@dataclass(frozen=True)
class TranscriptRowRecord:
    term_id: str
    course_code: str
    course_title: Optional[str]
    sub_type: str
    section: str
    credits: Decimal
    grade: Optional[str]
    credits_earned: Decimal
    counts_for_gpa: bool
    is_latest_attempt: bool
    is_transfer: bool
    is_in_progress_credit: bool


@dataclass(frozen=True)
class TranscriptRecord:
    summary: TranscriptSummaryRecord
    terms: list[TranscriptTermRecord]
    rows: list[TranscriptRowRecord]


class TranscriptRepository:
    """Read-only transcript queries for one student."""

    def __init__(self, db: Any) -> None:
        # ``db`` is an asyncpg connection (from ``get_db``) or a pool (tests).
        self._db = db

    @asynccontextmanager
    async def _snapshot(self) -> AsyncIterator[Any]:
        if hasattr(self._db, "acquire"):
            async with self._db.acquire() as conn:
                async with conn.transaction(isolation="repeatable_read", readonly=True):
                    yield conn
        else:
            async with self._db.transaction(isolation="repeatable_read", readonly=True):
                yield self._db

    async def get_transcript(self, student_id: str) -> Optional[TranscriptRecord]:
        """Return the transcript, or ``None`` when the student does not exist.

        ``student_id`` is the 9-digit text ID; it becomes an ``int`` only here.
        """
        numeric_id = int(student_id)
        async with self._snapshot() as conn:
            head = await conn.fetchrow(_SUMMARY_SQL, numeric_id)
            if head is None:
                return None
            term_rows = await conn.fetch(_TERMS_SQL, numeric_id)
            course_rows = await conn.fetch(_ROWS_SQL, numeric_id)

        summary = TranscriptSummaryRecord(
            curriculum=head["curriculum"],
            data_as_of=head["data_as_of"],
            cum_gpa=head["cum_gpa"],
            earned_credits=Decimal(head["earned_credits"]),
            transfer_credits=Decimal(head["transfer_credits"]),
            in_progress_credits=Decimal(head["in_progress_credits"]),
        )
        terms = [
            TranscriptTermRecord(
                term_id=r["term_id"],
                season=r["season"],
                year=int(r["year"]),
                term_gpa=r["term_gpa"],
                cum_gpa=r["cum_gpa"],
                attempted=Decimal(r["attempted"]),
                earned=Decimal(r["earned"]),
                graded_rows=int(r["graded_rows"]),
                in_progress_credits=Decimal(r["in_progress_credits"]),
            )
            for r in term_rows
        ]
        rows = [
            TranscriptRowRecord(
                term_id=r["term_id"],
                course_code=r["course_code"],
                course_title=r["course_title"],
                sub_type=r["sub_type"],
                section=r["section"],
                credits=Decimal(r["credits"]),
                grade=r["grade"],
                credits_earned=Decimal(r["credits_earned"]),
                counts_for_gpa=bool(r["counts_for_gpa"]),
                is_latest_attempt=bool(r["is_latest_attempt"]),
                is_transfer=bool(r["is_transfer"]),
                is_in_progress_credit=bool(r["is_in_progress_credit"]),
            )
            for r in course_rows
        ]
        return TranscriptRecord(summary=summary, terms=terms, rows=rows)
