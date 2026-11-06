"""Integration tests for course codes, aliases and course-id grouping (Postgres).

These tests use the real migrations and ``sync_courses`` so they cover the path
the ingestion loaders take: one ``courses`` row with several ``course_codes``
rows for spelling variants, program variants and explicit aliases.

WARNING
-------
The ``pool`` fixture truncates the catalog and transcript tables. Point it at a
disposable database whose name ends in ``_test`` (``TEST_DATABASE_URL``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal

import asyncpg
import pytest
import pytest_asyncio

from app.core.config import settings
from app.ingestion.store import create_pool, migrate_database
from app.services.course_registry import CourseSpec, alias_map, sync_courses
from app.services.prereq_eligibility import (
    is_eligible,
    load_completed,
    load_edges,
    load_grade_points,
)
from app.services.prereq_parser import normalize_code

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    p = await create_pool(settings.DATABASE_URL)
    await p.execute(
        "TRUNCATE enrollments, students, terms, grade_scale, courses, programs "
        "RESTART IDENTITY CASCADE"
    )
    for grade, points, passing in (
        ("A", 4, True),
        ("B", 3, True),
        ("C", 2, True),
        ("F", 0, False),
    ):
        await p.execute(
            "INSERT INTO grade_scale (grade, quality_points, is_passing) "
            "VALUES ($1, $2, $3)",
            grade,
            Decimal(points),
            passing,
        )
    yield p
    await p.close()


async def _codes(
    pool: asyncpg.Pool, course_id: int
) -> dict[str, tuple[bool, str | None]]:
    rows = await pool.fetch(
        "SELECT code, is_primary, program_code FROM course_codes "
        "WHERE course_id = $1 ORDER BY code",
        course_id,
    )
    return {r["code"]: (r["is_primary"], r["program_code"]) for r in rows}


async def test_csci_is_an_alias_of_csc(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        synced = await sync_courses(
            conn, [CourseSpec("CSCI 205", "Data Structures", Decimal("3"))]
        )

    course_id = synced.code_to_course_id["CSCI 205"]
    assert synced.code_to_course_id["CSC 205"] == course_id
    assert await pool.fetchval("SELECT count(*) FROM courses") == 1
    assert await _codes(pool, course_id) == {
        "CSC 205": (True, None),
        "CSCI 205": (False, None),
    }


async def test_program_variant_shares_the_base_course(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        synced = await sync_courses(
            conn, [CourseSpec("MATH 211I", "Linear Algebra", Decimal("3"))]
        )

    course_id = synced.code_to_course_id["MATH 211I"]
    assert synced.code_to_course_id["MATH 211"] == course_id
    assert await _codes(pool, course_id) == {
        "MATH 211": (True, None),
        "MATH 211I": (False, "AI"),
    }


async def test_explicit_alias_pairs_different_numbers(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        synced = await sync_courses(
            conn,
            [CourseSpec("HUMA 101", "Humanities", Decimal("3"))],
            alias_map(),
        )

    course_id = synced.code_to_course_id["HUMA 101"]
    assert synced.code_to_course_id["HUMA 001"] == course_id
    assert await _codes(pool, course_id) == {
        "HUMA 001": (True, None),
        "HUMA 101": (False, None),
    }


async def test_alias_spellings_satisfy_prerequisites(pool: asyncpg.Pool) -> None:
    # What the student actually registered under:
    passed_codes = [normalize_code("CSCI-205"), normalize_code("huma001/101")]
    assert passed_codes == ["CSCI 205", "HUMA 001"]

    async with pool.acquire() as conn:
        synced = await sync_courses(
            conn,
            [
                CourseSpec("CSCI 302", "Target course", Decimal("3")),
                CourseSpec("CSC 205", "Data Structures", Decimal("3")),
                CourseSpec("HUMA 001", "Humanities", Decimal("3")),
                *(CourseSpec(code, code, Decimal("3")) for code in passed_codes),
            ],
            alias_map(),
        )

        target_id = synced.code_to_course_id["CSCI 302"]
        csc_205 = synced.code_to_course_id["CSC 205"]
        huma_001 = synced.code_to_course_id["HUMA 001"]

        # CSCI 302 requires CSC 205 AND HUMA 001 (two groups).
        for requires in (csc_205, huma_001):
            group_id = await conn.fetchval(
                "INSERT INTO prerequisite_groups (course_id) VALUES ($1) "
                "RETURNING group_id",
                target_id,
            )
            await conn.execute(
                "INSERT INTO course_prerequisites "
                "(group_id, course_id, requires_course_id, type) "
                "VALUES ($1, $2, $3, 'prerequisite')",
                group_id,
                target_id,
                requires,
            )

    await pool.execute("INSERT INTO students (student_id) VALUES (1)")
    await pool.execute(
        "INSERT INTO terms (term_id, academic_year, season, term_order) "
        "VALUES ('2023FALL', '2023-2024', 'FALL', 20231)"
    )
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (1, '2023FALL', $1, 'CSCI 205', 'LECT', '01', 3, 'A'), "
        "       (1, '2023FALL', $2, 'HUMA 001', 'LECT', '01', 3, 'B')",
        csc_205,
        huma_001,
    )

    completed = await load_completed(pool, 1)
    assert completed == {csc_205: "A", huma_001: "B"}

    edges = await load_edges(pool, "CSCI302")  # alias of the target course
    result = is_eligible(edges, completed, points=await load_grade_points(pool))
    assert result.eligible
    assert result.unmet_groups == ()


async def test_existing_canonical_code_stays_primary_when_an_alias_arrives(
    pool: asyncpg.Pool,
) -> None:
    async with pool.acquire() as conn:
        first = await sync_courses(
            conn, [CourseSpec("AIS 331", "Data Mining", Decimal("3"))]
        )
        # The transcript writes the old/other cross-listed code first.
        second = await sync_courses(
            conn,
            [
                CourseSpec(
                    "CSCI467/AIS331",
                    "Data Mining (from enrollment export)",
                    Decimal("3"),
                    is_stub=True,
                )
            ],
        )

    course_id = first.code_to_course_id["AIS 331"]
    assert second.code_to_course_id["CSCI 467"] == course_id
    assert second.code_to_course_id["AIS 331"] == course_id
    assert second.stub_codes == []  # the course already existed
    assert await _codes(pool, course_id) == {
        "AIS 331": (True, None),
        "CSC 467": (False, None),
        "CSCI 467": (False, None),
    }
    row = await pool.fetchrow(
        "SELECT canonical_code FROM courses WHERE course_id = $1", course_id
    )
    assert row["canonical_code"] == "AIS 331"


async def test_repeated_attempts_under_aliases_group_by_course_id(
    pool: asyncpg.Pool,
) -> None:
    async with pool.acquire() as conn:
        synced = await sync_courses(
            conn, [CourseSpec("CSCI 205", "Data Structures", Decimal("3"))]
        )
    course_id = synced.code_to_course_id["CSC 205"]
    assert synced.code_to_course_id["CSCI 205"] == course_id

    await pool.execute("INSERT INTO students (student_id) VALUES (1)")
    await pool.execute(
        "INSERT INTO terms (term_id, academic_year, season, term_order) VALUES "
        "('2023FALL', '2023-2024', 'FALL', 20231), "
        "('2024FALL', '2024-2025', 'FALL', 20241)"
    )
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, credits, grade) VALUES "
        "(1, '2023FALL', $1, 'CSC 205', 'LECT', '01', 3, 'F'), "
        "(1, '2024FALL', $1, 'CSCI 205', 'LECT', '01', 3, 'B')",
        course_id,
    )

    attempts = await pool.fetch(
        "SELECT course_id, course_code, grade, counts_for_gpa FROM v_transcript "
        "WHERE student_id = 1 ORDER BY term_order"
    )
    assert [r["course_id"] for r in attempts] == [course_id, course_id]
    assert [(r["course_code"], r["grade"], r["counts_for_gpa"]) for r in attempts] == [
        ("CSC 205", "F", False),
        ("CSCI 205", "B", True),
    ]

    gpa = await pool.fetchrow(
        "SELECT * FROM v_term_gpa WHERE student_id = 1 AND term_id = '2024FALL'"
    )
    assert gpa["cum_gpa"] == Decimal("3.00")


# --------------------------------------------------------------------------- #
# Explicit merges, provenance and stub metadata
# --------------------------------------------------------------------------- #
async def test_codes_record_why_they_are_one_course(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await sync_courses(
            conn,
            [
                CourseSpec("CSCI 205", "Data Structures", Decimal("3")),
                CourseSpec("MATH 211I", "Linear Algebra", Decimal("3")),
                CourseSpec("CSCI207/ECEN204", "Cross listed", Decimal("3")),
                CourseSpec("HUMA 101", "Humanities", Decimal("3")),
            ],
            alias_map(),
        )

    rows = await pool.fetch(
        "SELECT left_code, right_code, kind FROM course_relations "
        "ORDER BY left_code, right_code"
    )
    kinds = {(r["left_code"], r["right_code"]): r["kind"] for r in rows}
    assert kinds[("CSC 205", "CSCI 205")] == "identity"
    assert kinds[("MATH 211", "MATH 211I")] == "program_variant"
    assert kinds[("CSC 207", "ECEN 204")] == "cross_list"
    assert kinds[("HUMA 001", "HUMA 101")] == "explicit_alias"


async def test_stub_flag_is_cleared_when_catalog_data_arrives(
    pool: asyncpg.Pool,
) -> None:
    async with pool.acquire() as conn:
        first = await sync_courses(
            conn,
            [
                CourseSpec(
                    "MATH 121", "MATH 121 (from transcript)", Decimal("3"), is_stub=True
                )
            ],
        )
        assert await pool.fetchval(
            "SELECT is_stub FROM courses WHERE course_id = $1",
            first.code_to_course_id["MATH 121"],
        )
        second = await sync_courses(
            conn, [CourseSpec("MATH 121", "Calculus I", Decimal("4"))]
        )

    course_id = second.code_to_course_id["MATH 121"]
    row = await pool.fetchrow(
        "SELECT title, default_credits, is_stub FROM courses WHERE course_id = $1",
        course_id,
    )
    assert second.created_codes == []  # the course already existed
    assert (row["title"], row["default_credits"], row["is_stub"]) == (
        "Calculus I",
        Decimal("4.00"),
        False,
    )


async def test_conflicting_catalog_specs_are_reported(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        synced = await sync_courses(
            conn,
            [
                CourseSpec("CSC 205", "Data Structures", Decimal("3")),
                CourseSpec("CSCI 205", "Algorithms", Decimal("4")),
            ],
        )
    assert synced.conflicts
    assert "conflicting catalog specs" in synced.conflicts[0]
    row = await pool.fetchrow(
        "SELECT title, default_credits FROM courses WHERE course_id = $1",
        synced.code_to_course_id["CSC 205"],
    )
    assert (row["title"], row["default_credits"]) == (
        "Data Structures",
        Decimal("3.00"),
    )


async def test_merge_repoints_every_reference_and_deletes_the_loser(
    pool: asyncpg.Pool,
) -> None:
    # Create two courses that are separate until an alias/slash says otherwise.
    async with pool.acquire() as conn:
        keep = await sync_courses(
            conn, [CourseSpec("HUMA 001", "Humanities", Decimal("3"))]
        )
        lose = await sync_courses(
            conn, [CourseSpec("HUMA 101", "Old Humanities", Decimal("3"))]
        )
        target = await sync_courses(
            conn, [CourseSpec("CSC 101", "Intro", Decimal("3"))]
        )

    keep_id = keep.code_to_course_id["HUMA 001"]
    lose_id = lose.code_to_course_id["HUMA 101"]
    target_id = target.code_to_course_id["CSC 101"]

    await pool.execute("INSERT INTO students (student_id) VALUES (1)")
    await pool.execute(
        "INSERT INTO terms (term_id, academic_year, season, term_order) "
        "VALUES ('2023FALL', '2023-2024', 'FALL', 20231)"
    )
    # One duplicate attempt (same student/term/component/section) and one row
    # that exists only on the losing course.
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (1, '2023FALL', $1, 'HUMA 001', 'LECT', '01', 3, 'A'), "
        "       (1, '2023FALL', $2, 'HUMA 101', 'LECT', '01', 3, 'B'), "
        "       (1, '2023FALL', $2, 'HUMA 101', 'LECT', '02', 3, 'C')",
        keep_id,
        lose_id,
    )
    # A group owned by the loser and an edge elsewhere that requires the loser.
    group_loser = await pool.fetchval(
        "INSERT INTO prerequisite_groups (course_id) VALUES ($1) RETURNING group_id",
        lose_id,
    )
    await pool.execute(
        "INSERT INTO course_prerequisites "
        "(group_id, course_id, requires_course_id, type) "
        "VALUES ($1, $2, $3, 'prerequisite')",
        group_loser,
        lose_id,
        keep_id,
    )
    group_target = await pool.fetchval(
        "INSERT INTO prerequisite_groups (course_id) VALUES ($1) RETURNING group_id",
        target_id,
    )
    await pool.execute(
        "INSERT INTO course_prerequisites "
        "(group_id, course_id, requires_course_id, type) "
        "VALUES ($1, $2, $3, 'prerequisite')",
        group_target,
        target_id,
        lose_id,
    )
    await pool.execute(
        "INSERT INTO course_prerequisite_conditions "
        "(course_id, min_credits) VALUES ($1, 12)",
        lose_id,
    )
    program_id = await pool.fetchval(
        "INSERT INTO programs (code, name) VALUES ('CS', 'Computer Science') "
        "RETURNING program_id"
    )
    plan_id = await pool.fetchval(
        "INSERT INTO degree_plans (program_id, track, catalog_year, total_credits) "
        "VALUES ($1, 'general', '2025-2026', 3) RETURNING plan_id",
        program_id,
    )
    req_id = await pool.fetchval(
        "INSERT INTO degree_requirements "
        "(plan_id, category, name, rule_type, min_credits) "
        "VALUES ($1, 'core', 'Humanities', 'all_of', 3) RETURNING requirement_id",
        plan_id,
    )
    await pool.execute(
        "INSERT INTO degree_requirement_courses "
        "(requirement_id, course_id) VALUES ($1, $2)",
        req_id,
        lose_id,
    )

    async with pool.acquire() as conn:
        merged = await sync_courses(
            conn,
            [
                CourseSpec("HUMA 001", "Humanities", Decimal("3")),
                CourseSpec("HUMA 101", "Humanities", Decimal("3")),
            ],
            alias_map(),
        )

    assert len(merged.merged) == 1
    survivor = merged.code_to_course_id["HUMA 001"]
    assert merged.code_to_course_id["HUMA 101"] == survivor
    assert survivor == keep_id

    assert await pool.fetchval("SELECT count(*) FROM courses") == 2  # keep + target
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM courses WHERE course_id = $1", lose_id
        )
        == 0
    )
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM enrollments WHERE course_id = $1", lose_id
        )
        == 0
    )
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM enrollments WHERE course_id = $1", survivor
        )
        == 2
    )  # duplicate removed, section 02 moved
    assert (
        await pool.fetchval(
            "SELECT course_id FROM prerequisite_groups WHERE group_id = $1",
            group_loser,
        )
        == survivor
    )
    assert (
        await pool.fetchval(
            "SELECT requires_course_id FROM course_prerequisites WHERE group_id = $1",
            group_target,
        )
        == survivor
    )
    assert (
        await pool.fetchval(
            "SELECT course_id FROM course_prerequisite_conditions WHERE course_id = $1",
            survivor,
        )
        == survivor
    )
    assert (
        await pool.fetchval(
            "SELECT course_id FROM degree_requirement_courses WHERE requirement_id = $1",
            req_id,
        )
        == survivor
    )


async def test_merge_prefers_a_real_catalog_course_over_a_stub(
    pool: asyncpg.Pool,
) -> None:
    async with pool.acquire() as conn:
        await sync_courses(
            conn,
            [
                CourseSpec(
                    "HUMA 101", "HUMA 101 (from transcript)", Decimal("3"), is_stub=True
                )
            ],
        )
        real = await sync_courses(
            conn, [CourseSpec("HUMA 001", "Humanities", Decimal("3"))]
        )
        merged = await sync_courses(
            conn,
            [
                CourseSpec("HUMA 001", "Humanities", Decimal("3")),
                CourseSpec("HUMA 101", "Humanities", Decimal("3")),
            ],
            alias_map(),
        )

    assert len(merged.merged) == 1
    survivor = merged.code_to_course_id["HUMA 001"]
    assert survivor == real.code_to_course_id["HUMA 001"]
    assert (
        await pool.fetchval(
            "SELECT is_stub FROM courses WHERE course_id = $1", survivor
        )
        is False
    )
