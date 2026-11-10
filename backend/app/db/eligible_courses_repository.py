"""Bulk-loading repository for ``GET /api/v1/students/me/eligible-courses``.

Loads all catalog courses, prerequisite groups/edges/conditions, degree plan
membership, and student transcript state in a constant number of SQL queries
(O(1) queries with respect to catalog size).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple

import asyncpg

from app.services.degree_audit import RequirementPattern, identity_prefix
from app.services.prereq_eligibility import PrereqCondition, PrereqEdge


@dataclass(frozen=True)
class CatalogCourseRow:
    """Single catalog course row loaded in bulk."""

    course_id: int
    canonical_code: str
    title: Optional[str]
    credits: Decimal
    is_stub: bool


@dataclass(frozen=True)
class BulkEligibilitySnapshot:
    """Complete snapshot needed to evaluate course eligibility in memory."""

    student_curriculum: Optional[str]
    completed: Dict[int, Optional[str]]
    completed_credits: Optional[Decimal]
    in_progress_ids: Set[int]
    failed_ids: Set[int]
    grade_points: Dict[str, Decimal]
    catalog: Tuple[CatalogCourseRow, ...]
    code_by_id: Dict[int, str]
    edges_by_course: Dict[int, Tuple[PrereqEdge, ...]]
    conditions_by_course: Dict[int, PrereqCondition]
    plan_available: bool
    plan_course_ids: Set[int]
    placement_gated_ids: Set[int]
    plan_patterns: Tuple[RequirementPattern, ...]


def _candidate_program_codes(
    curriculum: Optional[str],
    program: Optional[str],
    department: Optional[str],
) -> List[str]:
    """Derive candidate ``programs.code`` values from student profile fields."""
    candidates: List[str] = []
    for raw in (program, curriculum, department):
        if not raw or not raw.strip():
            continue
        cleaned = raw.strip().upper()
        if cleaned not in candidates:
            candidates.append(cleaned)
        year_suffix_match = re.match(r"^([A-Z]+)[-_]?\d+$", cleaned)
        if year_suffix_match:
            prefix = year_suffix_match.group(1)
            if prefix not in candidates:
                candidates.append(prefix)
    return candidates


class EligibleCoursesRepository:
    """Fetches catalog, prerequisite graph, plan, and student state in bulk."""

    def __init__(self, db: Any) -> None:
        self._db = db

    async def load_snapshot(self, student_id: str) -> Optional[BulkEligibilitySnapshot]:
        """Load the full eligibility snapshot in a constant number of queries.

        Returns ``None`` if the student does not exist in ``students``.
        """
        numeric_id = int(student_id)
        conn = self._db
        if True:
            # Query 1: Student profile + latest cumulative earned credits
            student_row: Optional[asyncpg.Record] = await conn.fetchrow(
                """
                SELECT
                    s.student_id,
                    s.curriculum,
                    s.program,
                    s.department,
                    COALESCE(g.cum_earned, 0::numeric) AS completed_credits
                FROM students s
                LEFT JOIN LATERAL (
                    SELECT vt.cum_earned
                    FROM v_term_gpa vt
                    JOIN terms tm ON tm.term_id = vt.term_id
                    WHERE vt.student_id = s.student_id
                    ORDER BY tm.term_order DESC
                    LIMIT 1
                ) g ON TRUE
                WHERE s.student_id = $1
                """,
                numeric_id,
            )
            if student_row is None:
                return None

            # Query 2: Student enrollments + completed courses in one query over v_transcript
            transcript_rows = await conn.fetch(
                """
                SELECT
                    course_id,
                    grade,
                    is_in_progress,
                    is_passing,
                    counts_in_gpa,
                    grade_points,
                    term_order
                FROM v_transcript
                WHERE student_id = $1
                ORDER BY course_id,
                         grade_points DESC NULLS LAST,
                         term_order DESC
                """,
                numeric_id,
            )

            # Query 3: Grade scale quality points
            grade_rows = await conn.fetch(
                "SELECT grade, quality_points FROM grade_scale WHERE quality_points IS NOT NULL"
            )

            # Query 4: Full course catalog
            catalog_rows = await conn.fetch("""
                SELECT course_id, canonical_code, title, default_credits, is_stub
                FROM courses
                ORDER BY canonical_code
                """)

            # Query 5: All prerequisite groups and edges across the catalog
            edge_rows = await conn.fetch("""
                SELECT
                    pg.course_id,
                    pg.group_id,
                    cp.requires_course_id,
                    cp.type,
                    cp.min_grade
                FROM prerequisite_groups pg
                LEFT JOIN course_prerequisites cp
                  ON cp.group_id = pg.group_id
                ORDER BY pg.course_id, pg.group_id, cp.requires_course_id
                """)

            # Query 6: All non-course prerequisite conditions across the catalog
            condition_rows = await conn.fetch("""
                SELECT
                    course_id,
                    min_standing,
                    min_credits,
                    non_course_alternative,
                    non_course_text
                FROM course_prerequisite_conditions
                ORDER BY course_id
                """)

            # Query 7: Degree plan courses and patterns for the student's program
            candidates = _candidate_program_codes(
                student_row["curriculum"],
                student_row["program"],
                student_row["department"],
            )
            plan_available = False
            plan_course_ids: Set[int] = set()
            placement_gated_ids: Set[int] = set()
            plan_patterns: List[RequirementPattern] = []

            if candidates:
                plan_row = await conn.fetchrow(
                    """
                    SELECT dp.plan_id
                    FROM programs p
                    JOIN degree_plans dp ON dp.program_id = p.program_id
                    WHERE UPPER(p.code) = ANY($1::text[])
                    ORDER BY array_position($1::text[], UPPER(p.code)),
                             dp.catalog_year DESC,
                             dp.track,
                             dp.plan_id DESC
                    LIMIT 1
                    """,
                    candidates,
                )
                if plan_row is not None:
                    plan_available = True
                    plan_id = int(plan_row["plan_id"])
                    req_course_rows = await conn.fetch(
                        """
                        SELECT drc.course_id, drc.placement_gated
                        FROM degree_requirement_courses drc
                        JOIN degree_requirements dr
                          ON dr.requirement_id = drc.requirement_id
                        WHERE dr.plan_id = $1
                        """,
                        plan_id,
                    )
                    for r in req_course_rows:
                        cid = int(r["course_id"])
                        plan_course_ids.add(cid)
                        if r["placement_gated"]:
                            placement_gated_ids.add(cid)

                    pattern_rows = await conn.fetch(
                        """
                        SELECT drp.subject_prefix, drp.min_level, drp.max_level
                        FROM degree_requirement_patterns drp
                        JOIN degree_requirements dr
                          ON dr.requirement_id = drp.requirement_id
                        WHERE dr.plan_id = $1
                        """,
                        plan_id,
                    )
                    for r in pattern_rows:
                        plan_patterns.append(
                            RequirementPattern(
                                subject_prefix=identity_prefix(r["subject_prefix"]),
                                min_level=r["min_level"],
                                max_level=r["max_level"],
                            )
                        )

        completed: Dict[int, Optional[str]] = {}
        in_progress_ids: Set[int] = set()
        failed_attempts: Set[int] = set()

        for row in transcript_rows:
            cid = int(row["course_id"])
            if row["is_in_progress"]:
                in_progress_ids.add(cid)
            elif row["is_passing"]:
                if cid not in completed:
                    completed[cid] = row["grade"]
            elif row["counts_in_gpa"] and not row["is_passing"]:
                failed_attempts.add(cid)

        failed_ids = failed_attempts - completed.keys()
        grade_points = {
            str(r["grade"]): Decimal(r["quality_points"]) for r in grade_rows
        }

        catalog: List[CatalogCourseRow] = []
        code_by_id: Dict[int, str] = {}
        for row in catalog_rows:
            cid = int(row["course_id"])
            code = str(row["canonical_code"])
            code_by_id[cid] = code
            raw_title: Optional[str] = row["title"]
            normalized_title: Optional[str] = None
            if raw_title and raw_title.strip():
                stripped = raw_title.strip()
                if not (bool(row["is_stub"]) and stripped == code):
                    normalized_title = stripped
            catalog.append(
                CatalogCourseRow(
                    course_id=cid,
                    canonical_code=code,
                    title=normalized_title,
                    credits=Decimal(row["default_credits"]),
                    is_stub=bool(row["is_stub"]),
                )
            )

        edges_list_by_course: Dict[int, List[PrereqEdge]] = {}
        for row in edge_rows:
            if row["requires_course_id"] is None:
                continue
            cid = int(row["course_id"])
            edges_list_by_course.setdefault(cid, []).append(
                PrereqEdge(
                    group_id=int(row["group_id"]),
                    requires_course_id=int(row["requires_course_id"]),
                    type=str(row["type"]),
                    min_grade=row["min_grade"],
                )
            )

        conditions_by_course: Dict[int, PrereqCondition] = {}
        for row in condition_rows:
            cid = int(row["course_id"])
            conditions_by_course[cid] = PrereqCondition(
                min_standing=row["min_standing"],
                min_credits=(
                    int(row["min_credits"]) if row["min_credits"] is not None else None
                ),
                non_course_alternative=row["non_course_alternative"],
                non_course_text=row["non_course_text"],
            )

        return BulkEligibilitySnapshot(
            student_curriculum=student_row["curriculum"] or student_row["program"],
            completed=completed,
            completed_credits=Decimal(student_row["completed_credits"]),
            in_progress_ids=in_progress_ids,
            failed_ids=failed_ids,
            grade_points=grade_points,
            catalog=tuple(catalog),
            code_by_id=code_by_id,
            edges_by_course={k: tuple(v) for k, v in edges_list_by_course.items()},
            conditions_by_course=conditions_by_course,
            plan_available=plan_available,
            plan_course_ids=plan_course_ids,
            placement_gated_ids=placement_gated_ids,
            plan_patterns=tuple(plan_patterns),
        )
