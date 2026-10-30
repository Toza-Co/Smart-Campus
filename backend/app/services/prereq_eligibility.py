"""Prerequisite eligibility over AND-of-OR groups.

OVERVIEW
--------
Answers one question: "can this student register for course X, given what they
have completed?" The rule for a course is stored in the database as groups of
edges (tables ``prerequisite_groups`` and ``course_prerequisites``, written by
``app.ingestion.load_academic``). This module loads those edges and evaluates
them.

The evaluation is pure (no database, no I/O), so it can be unit-tested with
plain dicts. Only the two ``load_*`` functions touch the database.

THE RULE MODEL (conjunctive normal form)
----F------------------------------------
A course is eligible when EVERY group has at least one satisfied edge.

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

NOT CHECKED HERE
----------------
Conditions that are not course edges (class standing, minimum completed credit
hours, "High School certificate" alternatives) live in
``course_prerequisite_conditions`` and are not enforced by this module.

DATA TYPES
----------
    PrereqEdge    one edge: group_id, requires_course_code, type, min_grade
    Eligibility   result: ``eligible`` flag and ``unmet_groups`` (group ids that
                  have no satisfied edge, so callers can explain what is missing)

FUNCTION GUIDE
--------------
Pure evaluation
    _meets_grade     does the earned grade reach ``min_grade``? (no threshold
                     means always true)
    edge_satisfied   is one edge satisfied by ``completed`` / ``concurrent``?
    is_eligible      check all edges of one course and return an ``Eligibility``

Database loaders (asyncpg)
    load_edges         all edges of one course, ordered by group and course code
    load_grade_points  ``{grade: quality_points}`` from ``grade_scale``

TYPICAL USE
-----------
    edges = await load_edges(pool, "CSC 321")
    points = await load_grade_points(pool)
    result = is_eligible(
        edges,
        completed={"CSC 221": "B"},     # passed courses -> grade earned
        concurrent={"CSC 204"},         # courses taken this term
        points=points,                  # only needed when an edge has min_grade
    )
    if not result.eligible:
        print("unmet groups:", result.unmet_groups)

A course with no edges has no groups, so it is always eligible.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class PrereqEdge:
    group_id: int
    requires_course_code: str
    type: str  # 'prerequisite' | 'corequisite'
    min_grade: str | None = None


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    unmet_groups: tuple[int, ...] = ()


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
    completed: Mapping[str, str | None],
    concurrent: Collection[str],
    points: Mapping[str, Decimal | None],
) -> bool:
    code = edge.requires_course_code
    if code in completed:
        return _meets_grade(completed[code], edge.min_grade, points)
    return edge.type == "corequisite" and code in concurrent


def is_eligible(
    edges: Iterable[PrereqEdge],
    completed: Mapping[str, str | None],
    concurrent: Collection[str] = (),
    points: Mapping[str, Decimal | None] | None = None,
) -> Eligibility:
    """Check one course's rule.

    Args:
        edges: All edges of the course (every group).
        completed: Passed courses only, mapped to the grade earned.
        concurrent: Courses taken in the same term (count for corequisites).
        points: ``grade_scale`` quality points, needed only for ``min_grade``.
    """
    groups: dict[int, list[PrereqEdge]] = defaultdict(list)
    for edge in edges:
        groups[edge.group_id].append(edge)
    unmet = tuple(
        gid
        for gid, members in sorted(groups.items())
        if not any(
            edge_satisfied(e, completed, concurrent, points or {}) for e in members
        )
    )
    return Eligibility(eligible=not unmet, unmet_groups=unmet)


# --------------------------------------------------------------------------- #
# asyncpg loaders
# --------------------------------------------------------------------------- #
async def load_edges(pool: Any, course_code: str) -> list[PrereqEdge]:
    rows = await pool.fetch(
        """
        SELECT group_id, requires_course_code, type, min_grade
        FROM course_prerequisites
        WHERE course_code = $1
        ORDER BY group_id, requires_course_code
        """,
        course_code,
    )
    return [
        PrereqEdge(r["group_id"], r["requires_course_code"], r["type"], r["min_grade"])
        for r in rows
    ]


async def load_grade_points(pool: Any) -> dict[str, Decimal | None]:
    rows = await pool.fetch("SELECT grade, quality_points FROM grade_scale")
    return {r["grade"]: r["quality_points"] for r in rows}
