"""Swappable student-records repository interface and PostgreSQL implementation.

Task 7.3 (Issue #33): All dashboard reads go through
:class:`StudentRecordsRepository` so that swapping the imported spreadsheet
tables for a future university SIS backend only changes the repository
implementation.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Optional, Protocol, runtime_checkable

from app.db.credit_rules import in_progress_credit_sql
from app.db.eligible_courses_repository import _candidate_program_codes
from app.services.degree_audit import DegreeAudit, load_audit

DataSourceName = Literal["demo_anonymized", "synthetic_demo", "university_sis"]
GpaBasisName = Literal["provisional", "confirmed"]

# Reserved synthetic seed_demo ID range (see docs/demo_data.md).
_SYNTHETIC_MIN_ID = 990000001
_SYNTHETIC_MAX_ID = 990000099

# Fall 2025 (2025 * 10 + 3) is the first term of the 2025-2026 New Bylaws.
_NEW_BYLAWS_START_TERM_ORDER = 20253

_UNSUPPORTED_PLAN_CURRICULA_RE = re.compile(
    r"(?:^|[^A-Z0-9])(AI\d*|ARTIFICIAL\s+INTELLIGENCE|"
    r"BI\d*|BMD\d*|BMI\d*|BIOMEDICAL(?:\s+INFORMATICS)?)(?:$|[^A-Z0-9])"
)
_EXPLICIT_2025_RE = re.compile(r"(?:2025|(?<![0-9])25)(?:$|[^0-9])")
_EXPLICIT_OLD_RE = re.compile(
    r"(?:^|[^A-Z0-9])OLD(?:$|[^A-Z0-9])|(?:20(?:1\d|2[0-4])|(?<![0-9])(?:1\d|2[0-4]))(?:$|[^0-9])"
)

_SUMMARY_SQL = """
SELECT
    s.curriculum,
    s.program,
    s.department,
    s.created_at AS data_as_of,
    g.term_id AS current_term,
    g.cum_gpa,
    COALESCE(g.cum_earned, 0::numeric) AS credits_earned,
    COALESCE(g.cum_attempted, 0::numeric) AS cum_attempted,
    COALESCE(ip.in_progress_credits, 0::numeric) AS credits_in_progress,
    ft.first_term_order
FROM students s
LEFT JOIN LATERAL (
    SELECT vt.term_id, vt.cum_gpa, vt.cum_earned, vt.cum_attempted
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
LEFT JOIN LATERAL (
    SELECT MIN(tm.term_order) AS first_term_order
    FROM enrollments e
    JOIN terms tm ON tm.term_id = e.term_id
    WHERE e.student_id = s.student_id
) ft ON TRUE
WHERE s.student_id = $1
""".format(in_progress=in_progress_credit_sql("e"))

_TERMS_SQL = """
SELECT
    g.term_id,
    t.season,
    t.term_order,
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
    v.enrollment_id,
    v.term_id,
    v.term_order,
    v.course_id,
    v.course_code,
    v.course_title,
    v.sub_type,
    v.credits,
    v.grade
FROM v_transcript v
WHERE v.student_id = $1
ORDER BY v.term_order, v.course_code, v.sub_type, v.enrollment_id
"""


@dataclass(frozen=True)
class DashboardTermRecord:
    """One chronological term row loaded from ``v_term_gpa`` and ``terms``."""

    term_id: str
    year: int
    season: str
    term_order: int
    term_gpa: Optional[Decimal]
    cum_gpa: Optional[Decimal]
    attempted: Decimal
    earned: Decimal
    graded_rows: int
    in_progress_credits: Decimal


@dataclass(frozen=True)
class DashboardEnrollmentRow:
    """One enrollment attempt row loaded from ``v_transcript``."""

    enrollment_id: int
    term_id: str
    term_order: int
    course_id: int
    course_code: str
    course_title: Optional[str]
    sub_type: str
    credits: Decimal
    grade: Optional[str]


@dataclass(frozen=True)
class StudentDashboardSnapshot:
    """Consistent snapshot of everything needed to render the student dashboard."""

    curriculum: Optional[str]
    program: Optional[str]
    department: Optional[str]
    current_term: Optional[str]
    cum_gpa: Optional[Decimal]
    credits_earned: Decimal
    cum_attempted: Decimal
    credits_in_progress: Decimal
    data_as_of: datetime
    data_source: DataSourceName
    gpa_basis: GpaBasisName
    terms: tuple[DashboardTermRecord, ...]
    enrollments: tuple[DashboardEnrollmentRow, ...]
    degree_audit: Optional[DegreeAudit]
    degree_progress_unavailable_reason: Optional[str]


@runtime_checkable
class StudentRecordsRepository(Protocol):
    """Repository boundary for student academic dashboard records."""

    async def get_dashboard_snapshot(
        self, student_id: str
    ) -> Optional[StudentDashboardSnapshot]:
        """Return a consistent dashboard snapshot, or ``None`` if student not found."""
        ...


def _is_unsupported_plan_curriculum(
    curriculum: Optional[str], program: Optional[str]
) -> bool:
    for value in (curriculum, program):
        if value and _UNSUPPORTED_PLAN_CURRICULA_RE.search(value.strip().upper()):
            return True
    return False


def _resolve_bylaw_era(
    curriculum: Optional[str],
    program: Optional[str],
    first_term_order: Optional[int],
) -> Optional[Literal["2025", "old"]]:
    """Infer whether a student belongs to the 2025 New Bylaws or Old Bylaws.

    Explicit curriculum suffixes take precedence (e.g., ``CS25`` -> ``"2025"``,
    ``CS-OLD`` -> ``"old"``). Unversioned curricula fall back to the student's
    earliest enrollment term (``>= 2025FALL`` -> ``"2025"``; earlier -> ``"old"``).
    """
    for value in (curriculum, program):
        if not value or not value.strip():
            continue
        cleaned = value.strip().upper()
        if _EXPLICIT_2025_RE.search(cleaned):
            return "2025"
        if _EXPLICIT_OLD_RE.search(cleaned):
            return "old"

    if first_term_order is None:
        return None
    return "2025" if first_term_order >= _NEW_BYLAWS_START_TERM_ORDER else "old"


class PostgresStudentRecordsRepository:
    """PostgreSQL implementation backed by imported student tables and views."""

    def __init__(self, db: Any) -> None:
        # ``db`` may be an asyncpg.Connection (runtime get_db) or asyncpg.Pool (tests).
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

    async def _resolve_confirmed_plan(
        self,
        conn: Any,
        *,
        curriculum: Optional[str],
        program: Optional[str],
        department: Optional[str],
        first_term_order: Optional[int],
    ) -> tuple[Optional[tuple[str, str, str]], Optional[str]]:
        """Resolve ``(program_code, track, catalog_year)`` or ``(None, reason)``."""
        if _is_unsupported_plan_curriculum(curriculum, program):
            return (
                None,
                "No confirmed degree plan is loaded for Artificial Intelligence "
                "or Biomedical Informatics curricula.",
            )

        era = _resolve_bylaw_era(curriculum, program, first_term_order)
        if era is None:
            return (
                None,
                "No confirmed degree plan can be matched because the student has "
                "no enrollment history to determine bylaws cohort.",
            )

        candidates = _candidate_program_codes(curriculum, program, department)
        if not candidates:
            return (
                None,
                "Student profile has no declared curriculum or program.",
            )

        era_predicate = (
            "dp.catalog_year LIKE '2025%'"
            if era == "2025"
            else "dp.catalog_year NOT LIKE '2025%'"
        )
        plan_rows = await conn.fetch(
            f"""
            SELECT
                p.code AS program_code,
                dp.track,
                dp.catalog_year
            FROM programs p
            JOIN degree_plans dp ON dp.program_id = p.program_id
            WHERE (UPPER(p.code) = ANY($1::text[]) OR UPPER(p.name) = ANY($1::text[]))
              AND {era_predicate}
              AND EXISTS (
                  SELECT 1 FROM degree_requirements dr WHERE dr.plan_id = dp.plan_id
              )
            ORDER BY
                LEAST(
                    COALESCE(array_position($1::text[], UPPER(p.code)), 9999),
                    COALESCE(array_position($1::text[], UPPER(p.name)), 9999)
                ),
                dp.catalog_year DESC,
                dp.track,
                dp.plan_id DESC
            """,
            candidates,
        )
        if not plan_rows:
            if era == "old":
                return (
                    None,
                    "No confirmed degree plan is loaded for pre-2025 (Old Bylaws) cohorts.",
                )
            return (
                None,
                f"No confirmed degree plan is loaded for curriculum "
                f"{(curriculum or program or 'unknown')!r}.",
            )

        # Restrict to the top-ranked (program_code, catalog_year) cohort.
        top_program = str(plan_rows[0]["program_code"])
        top_year = str(plan_rows[0]["catalog_year"])
        same_plan_rows = [
            r
            for r in plan_rows
            if str(r["program_code"]) == top_program
            and str(r["catalog_year"]) == top_year
        ]
        if len(same_plan_rows) == 1:
            r = same_plan_rows[0]
            return (
                str(r["program_code"]),
                str(r["track"]),
                str(r["catalog_year"]),
            ), None

        for r in same_plan_rows:
            if str(r["track"]).lower() == "general":
                return (
                    str(r["program_code"]),
                    str(r["track"]),
                    str(r["catalog_year"]),
                ), None

        return (
            None,
            f"Multiple specialization tracks exist for {top_program} ({top_year}) "
            "and no track is declared for this student.",
        )

    async def get_dashboard_snapshot(
        self, student_id: str
    ) -> Optional[StudentDashboardSnapshot]:
        """Fetch the full dashboard snapshot in one read-only REPEATABLE READ transaction."""
        numeric_id = int(student_id)
        async with self._snapshot() as conn:
            head = await conn.fetchrow(_SUMMARY_SQL, numeric_id)
            if head is None:
                return None

            term_rows = await conn.fetch(_TERMS_SQL, numeric_id)
            enrollment_rows = await conn.fetch(_ROWS_SQL, numeric_id)

            curriculum = head["curriculum"] or head["program"]
            program = head["program"]
            department = head["department"]
            first_term_order = (
                int(head["first_term_order"])
                if head["first_term_order"] is not None
                else None
            )

            plan_match, unavailable_reason = await self._resolve_confirmed_plan(
                conn,
                curriculum=curriculum,
                program=program,
                department=department,
                first_term_order=first_term_order,
            )
            audit: Optional[DegreeAudit] = None
            if plan_match is not None:
                prog_code, track, catalog_year = plan_match
                audit = await load_audit(
                    conn,
                    numeric_id,
                    prog_code,
                    track=track,
                    catalog_year=catalog_year,
                )
                if audit is None:
                    unavailable_reason = (
                        f"Degree plan {prog_code} ({catalog_year}) could not be loaded."
                    )

        data_source: DataSourceName = (
            "synthetic_demo"
            if _SYNTHETIC_MIN_ID <= numeric_id <= _SYNTHETIC_MAX_ID
            else "demo_anonymized"
        )

        terms = tuple(
            DashboardTermRecord(
                term_id=str(r["term_id"]),
                year=int(r["year"]),
                season=str(r["season"]),
                term_order=int(r["term_order"]),
                term_gpa=r["term_gpa"],
                cum_gpa=r["cum_gpa"],
                attempted=Decimal(r["attempted"]),
                earned=Decimal(r["earned"]),
                graded_rows=int(r["graded_rows"]),
                in_progress_credits=Decimal(r["in_progress_credits"]),
            )
            for r in term_rows
        )
        enrollments = tuple(
            DashboardEnrollmentRow(
                enrollment_id=int(r["enrollment_id"]),
                term_id=str(r["term_id"]),
                term_order=int(r["term_order"]),
                course_id=int(r["course_id"]),
                course_code=str(r["course_code"]),
                course_title=r["course_title"],
                sub_type=str(r["sub_type"]),
                credits=Decimal(r["credits"]),
                grade=r["grade"],
            )
            for r in enrollment_rows
        )

        return StudentDashboardSnapshot(
            curriculum=curriculum,
            program=program,
            department=department,
            current_term=head["current_term"],
            cum_gpa=head["cum_gpa"],
            credits_earned=Decimal(head["credits_earned"]),
            cum_attempted=Decimal(head["cum_attempted"]),
            credits_in_progress=Decimal(head["credits_in_progress"]),
            data_as_of=head["data_as_of"],
            data_source=data_source,
            gpa_basis="provisional",
            terms=terms,
            enrollments=enrollments,
            degree_audit=audit,
            degree_progress_unavailable_reason=unavailable_reason,
        )
