"""Schema tests for prerequisite groups and degree requirements (need Postgres).

OVERVIEW
--------
Checks that the tables from ``0002_academic_core.sql`` and
``0003_prereq_conditions.sql`` can represent real prerequisite rules and degree
requirements, and that their constraints reject bad data. Prerequisite rules are
read back through ``app.services.eligibility`` (``load_edges``,
``load_grade_points``, ``is_eligible``), so storage and evaluation are tested
together.

WARNING
-------
The ``pool`` fixture runs ``TRUNCATE grade_scale, courses, programs ... CASCADE``
on ``settings.DATABASE_URL`` before each test. Point it at a disposable test
database, never at one holding loaded data.

FIXTURES AND HELPERS
--------------------
    pool         connects, applies migrations, truncates, seeds COURSES and
                 GRADES (P has no quality points, like a pass/fail result)
    add_rule     inserts groups and edges: ``[[(requires, type, min_grade), ...]]``,
                 one inner list per group
    check        loads edges and grade points, then calls ``is_eligible``

RULE SHAPES (one test each)
---------------------------
    AND            CSCI 310 needs CSCI 201 AND MATH 201 (two groups)
    OR             CSCI 320 needs CSCI 201 OR CSCI 202 (one group, two edges)
    mixed          CSCI 410 needs CSCI 310 AND (CSCI 320 OR CSCI 330)
    min_grade      grade D fails a C threshold, and P can never satisfy one
    corequisite    counts when completed or when taken in the same term

CONSTRAINT TESTS
----------------
Self reference is rejected, an edge must belong to its group's course (composite
foreign key), and edge types are limited to prerequisite and corequisite.

DEGREE REQUIREMENT TESTS
------------------------
Core, elective and free credit categories sum to the plan total, pattern rows
cover placeholder electives (any CSCI 400-level course), and requirement checks
reject a choose_n rule without choose_n, an unknown category, and a max below
the min.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal

import asyncpg
import pytest
import pytest_asyncio

from app.services.prereq_eligibility import is_eligible, load_edges, load_grade_points
from app.core.config import settings
from app.ingestion.store import apply_migration, create_pool

pytestmark = pytest.mark.asyncio

COURSES = [
    ("CSCI 101", "Intro to Programming", 3),
    ("CSCI 102", "Data Structures", 3),
    ("CSCI 201", "Algorithms", 3),
    ("CSCI 202", "Discrete Structures", 3),
    ("MATH 201", "Linear Algebra", 3),
    ("CSCI 310", "AND demo course", 3),
    ("CSCI 320", "OR demo course", 3),
    ("CSCI 330", "Mixed helper", 3),
    ("CSCI 340", "Min grade demo", 3),
    ("CSCI 350", "Corequisite demo", 3),
    ("CSCI 351", "Corequisite lab", 1),
    ("CSCI 410", "Mixed demo course", 3),
    ("CSCI 451", "Digital Image Processing", 3),
    ("CSCI 452", "3D Computer Graphics", 3),
]
GRADES = [("A", 4), ("B", 3), ("C", 2), ("D", 1), ("F", 0), ("P", None)]


@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    p = await create_pool(settings.DATABASE_URL)
    await apply_migration(p)
    await p.execute("TRUNCATE grade_scale, courses, programs RESTART IDENTITY CASCADE")
    for code, title, credits in COURSES:
        await p.execute(
            "INSERT INTO courses (course_code, title, default_credits) VALUES ($1, $2, $3)",
            code,
            title,
            Decimal(credits),
        )
    for grade, qp in GRADES:
        await p.execute(
            "INSERT INTO grade_scale (grade, quality_points) VALUES ($1, $2)",
            grade,
            None if qp is None else Decimal(qp),
        )
    yield p
    await p.close()


async def add_rule(pool: asyncpg.Pool, course: str, groups: list[list[tuple]]) -> None:
    """groups = [[(requires, type, min_grade), ...], ...] - one inner list per group."""
    for members in groups:
        gid = await pool.fetchval(
            "INSERT INTO prerequisite_groups (course_code) VALUES ($1) RETURNING group_id",
            course,
        )
        for requires, kind, min_grade in members:
            await pool.execute(
                "INSERT INTO course_prerequisites "
                "(group_id, course_code, requires_course_code, type, min_grade) "
                "VALUES ($1, $2, $3, $4, $5)",
                gid,
                course,
                requires,
                kind,
                min_grade,
            )


async def check(pool, course, completed, concurrent=()):
    edges = await load_edges(pool, course)
    points = await load_grade_points(pool)
    return is_eligible(edges, completed, concurrent, points)


# --------------------------------------------------------------------------- #
# AND fixture: CSCI 310 requires CSCI 201 AND MATH 201 (two groups)
# --------------------------------------------------------------------------- #
async def test_and_requires_every_group(pool) -> None:
    await add_rule(
        pool,
        "CSCI 310",
        [
            [("CSCI 201", "prerequisite", None)],
            [("MATH 201", "prerequisite", None)],
        ],
    )
    assert not (await check(pool, "CSCI 310", {})).eligible
    one = await check(pool, "CSCI 310", {"CSCI 201": "A"})
    assert not one.eligible and len(one.unmet_groups) == 1
    assert (await check(pool, "CSCI 310", {"CSCI 201": "A", "MATH 201": "B"})).eligible


# --------------------------------------------------------------------------- #
# OR fixture: CSCI 320 requires CSCI 201 OR CSCI 202 (one group, two edges)
# --------------------------------------------------------------------------- #
async def test_or_accepts_any_alternative(pool) -> None:
    await add_rule(
        pool,
        "CSCI 320",
        [
            [
                ("CSCI 201", "prerequisite", None),
                ("CSCI 202", "prerequisite", None),
            ]
        ],
    )
    assert not (await check(pool, "CSCI 320", {})).eligible
    assert (await check(pool, "CSCI 320", {"CSCI 201": "C"})).eligible
    assert (await check(pool, "CSCI 320", {"CSCI 202": "C"})).eligible


# --------------------------------------------------------------------------- #
# Mixed fixture: CSCI 410 requires CSCI 310 AND (CSCI 320 OR CSCI 330)
# --------------------------------------------------------------------------- #
async def test_mixed_and_of_or(pool) -> None:
    await add_rule(
        pool,
        "CSCI 410",
        [
            [("CSCI 310", "prerequisite", None)],
            [("CSCI 320", "prerequisite", None), ("CSCI 330", "prerequisite", None)],
        ],
    )
    assert not (await check(pool, "CSCI 410", {"CSCI 310": "A"})).eligible
    assert not (await check(pool, "CSCI 410", {"CSCI 320": "A"})).eligible
    assert (await check(pool, "CSCI 410", {"CSCI 310": "A", "CSCI 330": "D"})).eligible


async def test_min_grade_threshold(pool) -> None:
    await add_rule(pool, "CSCI 340", [[("CSCI 201", "prerequisite", "C")]])
    assert not (await check(pool, "CSCI 340", {"CSCI 201": "D"})).eligible
    assert (await check(pool, "CSCI 340", {"CSCI 201": "C"})).eligible
    assert not (await check(pool, "CSCI 340", {"CSCI 201": "P"})).eligible


async def test_corequisite_counts_when_concurrent(pool) -> None:
    await add_rule(pool, "CSCI 350", [[("CSCI 351", "corequisite", None)]])
    assert not (await check(pool, "CSCI 350", {})).eligible
    assert (await check(pool, "CSCI 350", {}, concurrent={"CSCI 351"})).eligible
    assert (await check(pool, "CSCI 350", {"CSCI 351": "B"})).eligible


# --------------------------------------------------------------------------- #
# Constraint tests
# --------------------------------------------------------------------------- #
async def test_self_reference_rejected(pool) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await add_rule(pool, "CSCI 310", [[("CSCI 310", "prerequisite", None)]])


async def test_edge_must_belong_to_its_groups_course(pool) -> None:
    gid = await pool.fetchval(
        "INSERT INTO prerequisite_groups (course_code) VALUES ('CSCI 310') RETURNING group_id"
    )
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await pool.execute(
            "INSERT INTO course_prerequisites "
            "(group_id, course_code, requires_course_code, type) "
            "VALUES ($1, 'CSCI 320', 'CSCI 201', 'prerequisite')",
            gid,
        )


async def test_invalid_type_rejected(pool) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await add_rule(pool, "CSCI 310", [[("CSCI 201", "recommended", None)]])


# --------------------------------------------------------------------------- #
# Credit-category fixture: core + elective + free
# --------------------------------------------------------------------------- #
async def _make_plan(pool) -> int:
    pid = await pool.fetchval(
        "INSERT INTO programs (code, name) VALUES ('CS', 'Computer Science') RETURNING program_id"
    )
    return await pool.fetchval(
        "INSERT INTO degree_plans (program_id, track, catalog_year, total_credits) "
        "VALUES ($1, 'media_informatics', '2024-2025', 18) RETURNING plan_id",
        pid,
    )


async def _requirement(
    pool, plan_id, category, name, rule_type, credits, choose_n=None
) -> int:
    return await pool.fetchval(
        "INSERT INTO degree_requirements "
        "(plan_id, category, name, rule_type, min_credits, choose_n) "
        "VALUES ($1, $2, $3, $4, $5, $6) RETURNING requirement_id",
        plan_id,
        category,
        name,
        rule_type,
        Decimal(credits),
        choose_n,
    )


async def test_core_elective_free_are_representable(pool) -> None:
    plan = await _make_plan(pool)
    core = await _requirement(pool, plan, "core", "Program core", "all_of", 9)
    for code in ("CSCI 101", "CSCI 102", "CSCI 201"):
        await pool.execute(
            "INSERT INTO degree_requirement_courses VALUES ($1, $2)", core, code
        )
    elective = await _requirement(
        pool, plan, "elective", "Track electives", "choose_credits", 6
    )
    for code in ("CSCI 451", "CSCI 452"):
        await pool.execute(
            "INSERT INTO degree_requirement_courses VALUES ($1, $2)", elective, code
        )
    free = await _requirement(pool, plan, "free", "Free electives", "any_course", 3)

    rows = await pool.fetch(
        "SELECT category, sum(min_credits) AS credits FROM degree_requirements "
        "WHERE plan_id = $1 GROUP BY category",
        plan,
    )
    assert {r["category"]: r["credits"] for r in rows} == {
        "core": 9,
        "elective": 6,
        "free": 3,
    }
    total = await pool.fetchval(
        "SELECT sum(min_credits) FROM degree_requirements WHERE plan_id = $1", plan
    )
    assert total == await pool.fetchval(
        "SELECT total_credits FROM degree_plans WHERE plan_id = $1", plan
    )
    # Free electives carry no course list and no patterns.
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM degree_requirement_courses WHERE requirement_id = $1",
            free,
        )
        == 0
    )


async def test_pattern_rule_for_placeholder_electives(pool) -> None:
    plan = await _make_plan(pool)
    req = await _requirement(pool, plan, "elective", "Any CSCI 4xx", "any_course", 3)
    await pool.execute(
        "INSERT INTO degree_requirement_patterns (requirement_id, subject_prefix, min_level, max_level) "
        "VALUES ($1, 'CSCI', 400, 499)",
        req,
    )
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM degree_requirement_patterns WHERE requirement_id = $1",
            req,
        )
        == 1
    )


async def test_requirement_constraints(pool) -> None:
    plan = await _make_plan(pool)
    with pytest.raises(asyncpg.CheckViolationError):  # choose_n rule without choose_n
        await _requirement(pool, plan, "elective", "bad", "choose_n", 6)
    with pytest.raises(asyncpg.CheckViolationError):  # unknown category
        await _requirement(pool, plan, "bogus", "bad", "all_of", 3)
    with pytest.raises(asyncpg.CheckViolationError):  # max below min
        await pool.execute(
            "INSERT INTO degree_requirements "
            "(plan_id, category, name, rule_type, min_credits, max_credits) "
            "VALUES ($1, 'core', 'bad', 'all_of', 6, 3)",
            plan,
        )
