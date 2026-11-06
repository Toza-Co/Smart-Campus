"""Degree-audit evaluation: pure rules and the database loader.

The pure tests build the requirement tree by hand. The integration test uses the
real migrations and inserts a tiny plan, so it also covers the SQL in
``app.services.degree_audit``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal

import asyncpg
import pytest
import pytest_asyncio

from app.core.config import settings
from app.ingestion.store import create_pool, migrate_database
from app.services.degree_audit import (
    CompletedCourse,
    Requirement,
    RequirementCourse,
    RequirementPattern,
    evaluate_audit,
    load_audit,
)

def course(
    course_id: int,
    code: str,
    credits: int = 3,
    *,
    grade: str | None = "A",
    stub: bool = False,
    identities: tuple[str, ...] = (),
) -> CompletedCourse:
    return CompletedCourse(
        course_id=course_id,
        code=code,
        grade=grade,
        credits=Decimal(credits),
        is_stub=stub,
        identities=identities or (code,),
    )


def listed(course_id: int, code: str, credits: int = 3, gated: bool = False):
    return RequirementCourse(
        course_id=course_id,
        code=code,
        title=code,
        credits=Decimal(credits),
        placement_gated=gated,
    )


def audit(requirements: list[Requirement], completed: list[CompletedCourse], total=0):
    return evaluate_audit(
        requirements,
        completed,
        student_id=1,
        program_code="CS",
        track="general",
        catalog_year="2025-2026",
        total_required=Decimal(total),
    )


def test_all_of_requires_every_listed_course() -> None:
    req = Requirement(
        1,
        "Core",
        "all_of",
        "core",
        Decimal(9),
        courses=[listed(1, "CSC 101"), listed(2, "CSC 102"), listed(3, "CSC 103")],
    )
    result = audit([req], [course(1, "CSC 101"), course(2, "CSC 102")])
    node = result.requirements[0]
    assert node.status == "unmet"
    assert node.missing_courses == ["CSC 103"]
    assert node.earned_credits == Decimal(6)
    assert [(c.course_id, c.code) for c in result.unused_courses] == []


def test_choose_credits_stops_at_the_required_total_and_reports_unused() -> None:
    req = Requirement(
        1,
        "Electives",
        "choose_credits",
        "elective",
        Decimal(6),
        courses=[listed(1, "CSC 201"), listed(2, "CSC 202"), listed(3, "CSC 203")],
    )
    result = audit(
        [req],
        [course(1, "CSC 201"), course(2, "CSC 202"), course(3, "CSC 203")],
    )
    node = result.requirements[0]
    assert node.status == "satisfied"
    assert node.earned_credits == Decimal(6)
    assert [c.course_id for c in node.used_courses] == [1, 2]
    assert [c.course_id for c in result.unused_courses] == [3]


def test_choose_n_counts_courses_not_credits() -> None:
    req = Requirement(
        1,
        "Pick two",
        "choose_n",
        "elective",
        Decimal(0),
        choose_n=2,
        courses=[listed(1, "CSC 201"), listed(2, "CSC 202")],
    )
    result = audit([req], [course(1, "CSC 201", 4), course(2, "CSC 202", 1)])
    assert result.requirements[0].status == "satisfied"
    assert result.requirements[0].earned_credits == Decimal(5)


def test_pattern_matches_identity_spelling_and_level() -> None:
    req = Requirement(
        1,
        "300-level CSC",
        "any_course",
        "elective",
        Decimal(3),
        patterns=[RequirementPattern("CSC", 300, 399)],
    )
    # Stored under the registrar spelling CSCI, and one below the level.
    result = audit(
        [req],
        [
            course(1, "CSCI 301", identities=("CSCI 301", "CSC 301")),
            course(2, "CSC 201"),
        ],
    )
    assert result.requirements[0].status == "satisfied"
    assert [c.course_id for c in result.requirements[0].used_courses] == [1]
    assert [c.course_id for c in result.unused_courses] == [2]


def test_pattern_matches_program_variant_identity() -> None:
    req = Requirement(
        1,
        "Math",
        "any_course",
        "elective",
        Decimal(3),
        patterns=[RequirementPattern("MATH", 200, 299)],
    )
    result = audit(
        [req],
        [course(1, "MATH 211I", identities=("MATH 211", "MATH 211I"))],
    )
    assert result.requirements[0].status == "satisfied"


def test_nested_pools_use_children_and_do_not_double_count_the_parent() -> None:
    child_one = Requirement(
        2,
        "Pool 1",
        "choose_credits",
        "elective",
        Decimal(3),
        parent_id=1,
        courses=[listed(1, "CSC 201")],
    )
    child_two = Requirement(
        3,
        "Pool 2",
        "choose_credits",
        "elective",
        Decimal(3),
        parent_id=1,
        courses=[listed(2, "CSC 202")],
    )
    parent = Requirement(
        1,
        "Select 6",
        "choose_credits",
        "elective",
        Decimal(6),
        courses=[listed(1, "CSC 201"), listed(2, "CSC 202")],
        children=[child_one, child_two],
    )
    result = audit(
        [parent], [course(1, "CSC 201"), course(2, "CSC 202")], total=6
    )
    node = result.requirements[0]
    assert node.status == "satisfied"
    assert node.earned_credits == Decimal(6)
    assert [c.requirement_id for c in node.children] == [2, 3]
    assert len(node.used_courses) == 2
    assert result.total_earned == Decimal(6)


def test_placement_gated_missing_course_needs_review_not_unmet() -> None:
    req = Requirement(
        1,
        "English",
        "all_of",
        "core",
        Decimal(3),
        courses=[listed(1, "ENGL 001", credits=0, gated=True)],
    )
    result = audit([req], [])
    node = result.requirements[0]
    assert node.status == "review"
    assert node.review_courses == ["ENGL 001"]
    assert node.missing_courses == []
    assert result.status == "review"


def test_completed_course_is_counted_once_across_requirements() -> None:
    first = Requirement(
        1, "First", "all_of", "core", Decimal(3), courses=[listed(1, "CSC 101")]
    )
    second = Requirement(
        2, "Second", "all_of", "core", Decimal(3), courses=[listed(1, "CSC 101")]
    )
    result = audit([first, second], [course(1, "CSC 101")])
    assert [r.status for r in result.requirements] == ["satisfied", "satisfied"]
    assert any("already counted" in note for note in result.requirements[1].notes)
    assert result.total_earned == Decimal(3)  # not 6


def test_stub_completed_course_produces_a_warning() -> None:
    req = Requirement(
        1, "Core", "all_of", "core", Decimal(3), courses=[listed(1, "PHYS 101")]
    )
    result = audit([req], [course(1, "PHYS 101", stub=True)])
    assert result.requirements[0].status == "satisfied"
    assert any("stub course" in warning for warning in result.warnings)


# --------------------------------------------------------------------------- #
# Database loader
# --------------------------------------------------------------------------- #
@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    p = await create_pool(settings.DATABASE_URL)
    await p.execute(
        "TRUNCATE programs, courses, students, terms, enrollments "
        "RESTART IDENTITY CASCADE"
    )
    yield p
    await p.close()


async def _course(pool: asyncpg.Pool, code: str, *, credits: int = 3) -> int:
    course_id = await pool.fetchval(
        "INSERT INTO courses (canonical_code, title, default_credits) "
        "VALUES ($1, $1, $2) RETURNING course_id",
        code,
        Decimal(credits),
    )
    await pool.execute(
        "INSERT INTO course_codes (code, course_id, is_primary) VALUES ($1, $2, TRUE)",
        code,
        course_id,
    )
    return course_id


@pytest.mark.asyncio
async def test_load_audit_reads_the_tree_patterns_and_transcript(pool) -> None:
    csc_301 = await _course(pool, "CSC 301")
    math_211 = await _course(pool, "MATH 211")
    # The transcript spelling is an alias of CSC 301; identity matching has to
    # see through it.
    await pool.execute(
        "INSERT INTO course_codes (code, course_id, is_primary) "
        "VALUES ('CSCI 301', $1, FALSE)",
        csc_301,
    )
    await pool.execute("INSERT INTO students (student_id) VALUES (1)")
    await pool.execute(
        "INSERT INTO terms (term_id, academic_year, season, term_order) "
        "VALUES ('2024FALL', '2024-2025', 'FALL', 20241)"
    )
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (1, '2024FALL', $1, 'CSCI 301', 'LECT', '01', 3, 'A')",
        csc_301,
    )

    program_id = await pool.fetchval(
        "INSERT INTO programs (code, name) VALUES ('CS', 'Computer Science') "
        "RETURNING program_id"
    )
    plan_id = await pool.fetchval(
        "INSERT INTO degree_plans "
        "(program_id, track, catalog_year, total_credits) "
        "VALUES ($1, 'general', '2025-2026', 6) RETURNING plan_id",
        program_id,
    )
    core = await pool.fetchval(
        "INSERT INTO degree_requirements "
        "(plan_id, category, name, rule_type, min_credits) "
        "VALUES ($1, 'core', 'Math', 'all_of', 3) RETURNING requirement_id",
        plan_id,
    )
    await pool.execute(
        "INSERT INTO degree_requirement_courses "
        "(requirement_id, course_id, placement_gated) VALUES ($1, $2, FALSE)",
        core,
        math_211,
    )
    pattern_req = await pool.fetchval(
        "INSERT INTO degree_requirements "
        "(plan_id, category, name, rule_type, min_credits) "
        "VALUES ($1, 'elective', 'CSC 3xx', 'any_course', 3) "
        "RETURNING requirement_id",
        plan_id,
    )
    await pool.execute(
        "INSERT INTO degree_requirement_patterns "
        "(requirement_id, subject_prefix, min_level, max_level) "
        "VALUES ($1, 'CSC', 300, 399)",
        pattern_req,
    )

    result = await load_audit(pool, 1, "CS")
    assert result is not None
    assert [r.name for r in result.requirements] == ["Math", "CSC 3xx"]
    # MATH 211 is missing, but the pattern requirement consumed CSCI 301.
    assert result.requirements[0].status == "unmet"
    assert result.requirements[1].status == "satisfied"
    assert result.total_earned == Decimal(3)
    assert result.status == "partial"


@pytest.mark.asyncio
async def test_load_audit_rejects_unknown_student_and_program(pool) -> None:
    await pool.execute("INSERT INTO students (student_id) VALUES (1)")
    assert await load_audit(pool, 99, "CS") is None
    assert await load_audit(pool, 1, "NOPE") is None
