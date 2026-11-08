"""Prerequisite eligibility over AND-of-OR groups and non-course conditions.

OVERVIEW
--------
Answers one question: "can this student register for course X, given what they
have completed?" The rule for a course is stored in the database as groups of
edges (tables ``prerequisite_groups`` and ``course_prerequisites``) plus at most
one row of non-course conditions (``course_prerequisite_conditions``), written
by ``app.ingestion.load_academic_plan``. This module loads those rows and
evaluates them.

The evaluation is pure (no database, no I/O), so it can be unit-tested with
plain dicts. Only the ``load_*`` and ``check_*`` functions touch the database.

THE RULE MODEL (conjunctive normal form)
----------------------------------------
A course is eligible when EVERY group has at least one satisfied edge and every
condition is met.

    * group = one set of alternatives -> OR between its edges
    * course rule = all of its groups -> AND between groups

Example: "CSC 410 needs CSC 310 AND (CSC 320 OR CSC 330)" is stored as

    group 1: [CSC 310]
    group 2: [CSC 320, CSC 330]

An edge is satisfied when:

    * the course is in ``completed`` and meets the edge's ``min_grade`` (if any)
    * or the edge type is 'corequisite' and the course is in ``concurrent``
      (taken in the same term). 'corequisite' means "completed OR concurrent",
      which is how "or concurrent" in the bylaws is stored.

Grade thresholds use ``grade_scale.quality_points``. An ungraded result (for
example a pass/fail grade with no points) can never satisfy a ``min_grade``.

NON-COURSE CONDITIONS
---------------------
``course_prerequisite_conditions`` holds three kinds of condition:

    * ``min_standing``   Freshman / Sophomore / Junior / Senior
    * ``min_credits``    completed credit hours (for example 87 for CSC 493)
    * non-course text    "High School certificate or equivalent", "instructor
                         permission", etc.

Standing and completed credits are checked against the student's cumulative
earned credits. A non-course alternative can be an ALTERNATIVE to a course edge
("MATH 120 or High School certificate") or the ONLY requirement (a cell with no
course code). Since the transcript cannot prove a high-school certificate or an
instructor signature, those cases are returned as ``review_conditions`` and the
result is not eligible until a human/waiver flow resolves them. A non-course
alternative is ignored when the course edge it alternates with is satisfied.

DATA TYPES
----------
    PrereqEdge       one edge: group_id, requires_course_id, type, min_grade
    PrereqCondition  the condition row of one course
    CourseRule       course_id, all edges and the condition row
    Eligibility      result: eligible flag, unmet groups, unmet conditions and
                     conditions that need manual review

COURSE IDENTIFIERS
------------------
Edges and completed courses use ``courses.course_id``, not a code spelling. That
way a prerequisite written as CSC 205 is satisfied by an attempt stored as
CSCI 205, and MATH 211I satisfies MATH 211.

FUNCTION GUIDE
--------------
Pure evaluation
    _meets_grade          does the earned grade reach ``min_grade``?
    edge_satisfied        is one edge satisfied by ``completed`` / ``concurrent``?
    standing_for_credits  completed credits -> Freshman / Sophomore / Junior / Senior
    is_eligible           check all edges and conditions of one course

Database loaders (asyncpg)
    load_course_id        resolve a course code (or alias) to ``courses.course_id``
    load_edges            all edges of one course; accepts a course_id or a code
    load_conditions       the condition row of one course, or None
    load_rule             edges and conditions in one call
    load_grade_points     ``{grade: quality_points}`` from ``grade_scale``
    load_completed        ``{course_id: best passing grade}`` of one student
    load_completed_credits cumulative earned credits used for standing
    check_eligibility     load everything for one student/course and evaluate

TYPICAL USE
-----------
    result = await check_eligibility(pool, "CSC 493", student_id)
    if result.needs_review:
        print("manual review:", result.review_conditions)
    elif not result.eligible:
        print("unmet groups:", result.unmet_groups)
        print("unmet conditions:", result.unmet_conditions)

A known course with no edges and no conditions is eligible. An unknown code
raises :class:`UnknownCourseError`; it is never treated as "no prerequisites".
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.services.course_codes import normalize_course_code

STANDING_ORDER = {"Freshman": 1, "Sophomore": 2, "Junior": 3, "Senior": 4}
# (name, minimum completed credits), highest first.
STANDING_MIN_CREDITS = (
    ("Senior", 96),
    ("Junior", 62),
    ("Sophomore", 27),
    ("Freshman", 0),
)


class UnknownCourseError(LookupError):
    """A course code could not be resolved through ``course_codes``."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"course code {code!r} is not in the catalog")


@dataclass(frozen=True)
class PrereqEdge:
    group_id: int
    requires_course_id: int
    type: str  # 'prerequisite' | 'corequisite'
    min_grade: str | None = None


@dataclass(frozen=True)
class PrereqCondition:
    min_standing: str | None = None
    min_credits: int | None = None
    non_course_alternative: str | None = None
    non_course_text: str | None = None


@dataclass(frozen=True)
class CourseRule:
    course_id: int
    edges: tuple[PrereqEdge, ...] = ()
    conditions: PrereqCondition | None = None


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    unmet_groups: tuple[int, ...] = ()
    unmet_conditions: tuple[str, ...] = ()
    review_conditions: tuple[str, ...] = ()

    @property
    def needs_review(self) -> bool:
        """True when a condition cannot be decided from transcript data."""
        return bool(self.review_conditions)


def _meets_grade(
    grade: str | None, min_grade: str | None, points: Mapping[str, Decimal | None]
) -> bool:
    if min_grade is None:
        return True
    need = points.get(min_grade)
    have = points.get(grade) if grade is not None else None
    # Ungraded results (e.g. pass/fail) cannot satisfy a grade threshold.
    return need is not None and have is not None and have >= need


def edge_satisfied(
    edge: PrereqEdge,
    completed: Mapping[int, str | None],
    concurrent: Collection[int],
    points: Mapping[str, Decimal | None],
) -> bool:
    course_id = edge.requires_course_id
    if course_id in completed:
        return _meets_grade(completed[course_id], edge.min_grade, points)
    return edge.type == "corequisite" and course_id in concurrent


def standing_for_credits(credits: Decimal | int | float) -> str:
    """Return the standing implied by completed credits.

    The bylaws table is: 0-26 Freshman, 27-61 Sophomore, 62-95 Junior, 96+
    Senior. ``credits`` is cumulative earned credit, not attempted credit.
    """
    value = Decimal(credits)
    for name, minimum in STANDING_MIN_CREDITS:
        if value >= minimum:
            return name
    return "Freshman"


def _standing_name(value: str | None) -> str | None:
    if value is None:
        return None
    wanted = value.strip().lower()
    for name in STANDING_ORDER:
        if wanted == name.lower():
            return name
    return None


def _condition_result(
    conditions: PrereqCondition | None,
    *,
    has_groups: bool,
    unmet_groups: tuple[int, ...],
    completed_credits: Decimal | int | float | None,
    standing: str | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(unmet_conditions, review_conditions)`` for one course."""
    if conditions is None:
        return (), ()

    unmet: list[str] = []
    review: list[str] = []

    if conditions.min_standing:
        target = _standing_name(conditions.min_standing)
        actual = _standing_name(standing)
        if target is None:
            review.append(
                f"standing condition {conditions.min_standing!r} is not recognised"
            )
        else:
            if actual is None:
                if completed_credits is None:
                    review.append(
                        f"standing {conditions.min_standing}: completed credits unknown"
                    )
                else:
                    actual = standing_for_credits(completed_credits)
            if actual is not None and STANDING_ORDER[actual] < STANDING_ORDER[target]:
                unmet.append(f"standing {conditions.min_standing}")

    if conditions.min_credits is not None:
        if completed_credits is None:
            review.append(
                f"credits {conditions.min_credits}: completed credits unknown"
            )
        elif Decimal(completed_credits) < conditions.min_credits:
            unmet.append(f"credits {conditions.min_credits}")

    alternatives = [
        text
        for text in (conditions.non_course_text, conditions.non_course_alternative)
        if text
    ]
    if alternatives:
        alternative = "; ".join(alternatives)
        if not has_groups:
            # The non-course route is the whole rule; it cannot be proven here.
            review.append(f"non-course requirement: {alternative}")
        elif unmet_groups:
            # A course edge and the non-course route are alternatives. The edge
            # failed, so the non-course route needs a human decision.
            review.append(f"non-course alternative: {alternative}")

    return tuple(unmet), tuple(review)


def is_eligible(
    edges: Iterable[PrereqEdge],
    completed: Mapping[int, str | None],
    concurrent: Collection[int] = (),
    points: Mapping[str, Decimal | None] | None = None,
    *,
    conditions: PrereqCondition | None = None,
    completed_credits: Decimal | int | float | None = None,
    standing: str | None = None,
) -> Eligibility:
    """Check one course's rule.

    Args:
        edges: All edges of the course (every group).
        completed: Passed courses only, mapped from course_id to the grade earned.
        concurrent: Course ids taken in the same term (count for corequisites).
        points: ``grade_scale`` quality points, needed only for ``min_grade``.
        conditions: The course's non-course condition row, if any.
        completed_credits: Cumulative earned credits, used for standing and
            credit-hour conditions. ``None`` means unknown and triggers review.
        standing: Explicit standing. When omitted it is derived from
            ``completed_credits``.

    A course with no edges and no conditions is eligible. A non-course
    alternative that cannot be proven from the transcript is returned in
    ``review_conditions`` and does not count as eligible.
    """
    groups: dict[int, list[PrereqEdge]] = defaultdict(list)
    for edge in edges:
        groups[edge.group_id].append(edge)
    unmet_groups = tuple(
        gid
        for gid, members in sorted(groups.items())
        if not any(
            edge_satisfied(e, completed, concurrent, points or {}) for e in members
        )
    )
    unmet_conditions, review_conditions = _condition_result(
        conditions,
        has_groups=bool(groups),
        unmet_groups=unmet_groups,
        completed_credits=completed_credits,
        standing=standing,
    )
    eligible = not unmet_groups and not unmet_conditions and not review_conditions
    return Eligibility(
        eligible=eligible,
        unmet_groups=unmet_groups,
        unmet_conditions=unmet_conditions,
        review_conditions=review_conditions,
    )


# --------------------------------------------------------------------------- #
# asyncpg loaders
# --------------------------------------------------------------------------- #
async def load_course_id(pool: Any, course_code: str) -> int | None:
    """Resolve a normalized code (including an alias row) to its course id."""
    return await pool.fetchval(
        "SELECT course_id FROM course_codes WHERE code = $1",
        normalize_course_code(course_code),
    )


async def _resolve_or_raise(pool: Any, course: int | str) -> int:
    if isinstance(course, str):
        resolved = await load_course_id(pool, course)
        if resolved is None:
            raise UnknownCourseError(course)
        return resolved
    return course


async def _edges_for_course_id(pool: Any, course_id: int) -> list[PrereqEdge]:
    rows = await pool.fetch(
        """
        SELECT group_id, requires_course_id, type, min_grade
        FROM course_prerequisites
        WHERE course_id = $1
        ORDER BY group_id, requires_course_id
        """,
        course_id,
    )
    return [
        PrereqEdge(r["group_id"], r["requires_course_id"], r["type"], r["min_grade"])
        for r in rows
    ]


async def load_edges(pool: Any, course: int | str) -> list[PrereqEdge]:
    """Load every edge of one course.

    ``course`` may be a ``courses.course_id`` or a course code. A code is looked
    up in ``course_codes``, so any alias of the course works. An unknown code
    raises :class:`UnknownCourseError`; it is never treated as "no rule".
    """
    return await _edges_for_course_id(pool, await _resolve_or_raise(pool, course))


async def _conditions_for_course_id(
    pool: Any, course_id: int
) -> PrereqCondition | None:
    row = await pool.fetchrow(
        """
        SELECT min_standing, min_credits, non_course_alternative, non_course_text
        FROM course_prerequisite_conditions
        WHERE course_id = $1
        """,
        course_id,
    )
    if row is None:
        return None
    return PrereqCondition(
        min_standing=row["min_standing"],
        min_credits=row["min_credits"],
        non_course_alternative=row["non_course_alternative"],
        non_course_text=row["non_course_text"],
    )


async def load_conditions(pool: Any, course: int | str) -> PrereqCondition | None:
    """Load the condition row of one course, or ``None`` when it has none."""
    course_id = await _resolve_or_raise(pool, course)
    return await _conditions_for_course_id(pool, course_id)


async def load_rule(pool: Any, course: int | str) -> CourseRule:
    """Load the complete rule of one course in one call."""
    course_id = await _resolve_or_raise(pool, course)
    return CourseRule(
        course_id=course_id,
        edges=tuple(await _edges_for_course_id(pool, course_id)),
        conditions=await _conditions_for_course_id(pool, course_id),
    )


async def load_grade_points(pool: Any) -> dict[str, Decimal | None]:
    rows = await pool.fetch("SELECT grade, quality_points FROM grade_scale")
    return {r["grade"]: r["quality_points"] for r in rows}


async def load_completed(pool: Any, student_id: int) -> dict[int, str | None]:
    """Courses the student has passed, mapped from course_id to the best grade.

    Reads ``v_completed_courses``, so any passing component counts (including a
    lab- or tutorial-only course). A pass without a letter grade (P, TR) maps to
    that course, which has no quality points and so can never meet a ``min_grade``.
    Because the view groups by course_id, an attempt under an alias code
    (CSCI 205) satisfies the course written as CSC 205.
    """
    rows = await pool.fetch(
        "SELECT course_id, grade FROM v_completed_courses WHERE student_id = $1",
        student_id,
    )
    return {r["course_id"]: r["grade"] for r in rows}


async def load_completed_credits(pool: Any, student_id: int) -> Decimal:
    """Cumulative earned credits as of the student's latest term.

    Uses ``v_term_gpa.cum_earned``, which applies repeat replacement and includes
    transfer credit. Returns 0 for a student with no transcript rows.
    """
    value = await pool.fetchval(
        "SELECT v.cum_earned FROM v_term_gpa v "
        "JOIN terms t ON t.term_id = v.term_id "
        "WHERE v.student_id = $1 ORDER BY t.term_order DESC LIMIT 1",
        student_id,
    )
    return Decimal(value) if value is not None else Decimal(0)


async def check_eligibility(
    pool: Any,
    course: int | str,
    student_id: int,
    *,
    concurrent: Collection[int] = (),
    standing: str | None = None,
    completed_credits: Decimal | int | float | None = None,
) -> Eligibility:
    """Load one student's data and evaluate one course's full rule.

    ``completed_credits`` is looked up from ``v_term_gpa`` when not supplied.
    An unknown course code raises :class:`UnknownCourseError`.
    """
    rule = await load_rule(pool, course)
    completed = await load_completed(pool, student_id)
    points = await load_grade_points(pool)
    if completed_credits is None:
        completed_credits = await load_completed_credits(pool, student_id)
    return is_eligible(
        rule.edges,
        completed,
        concurrent,
        points,
        conditions=rule.conditions,
        completed_credits=completed_credits,
        standing=standing,
    )
