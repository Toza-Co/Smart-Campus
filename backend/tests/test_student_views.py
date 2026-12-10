"""End-to-end check of the transcript views, repeated courses and eligibility.

Needs Postgres (a ``*_test`` database, see conftest.py). Loads a tiny hand-made
record and compares the views with figures worked out by hand.

Student 1 takes CSC 101 three times and MATH 121 once (all 3 credits, grades from
the seeded 4.0 scale: A 4, B 3, C 2, F 0):

    2023FALL  CSC 101 F    MATH 121 A
    2024SPRG  CSC 101 C    (calendar order: Spring 2024 is after Fall 2023)
    2024FALL  CSC 101 B    (plus a 0-credit lab row without a grade)

Only the latest attempt counts in the GPA, so:

    term GPA   2023FALL (0*3 + 4*3) / 6 = 2.00   2024SPRG 2.00   2024FALL 3.00
    cum GPA    2023FALL 2.00 (F still counts)
               2024SPRG (4*3 + 2*3) / 6 = 3.00 (C replaced F)
               2024FALL (4*3 + 3*3) / 6 = 3.50 (B replaced C)
    cum earned 2024FALL 6 (MATH + one pass of CSC 101, not three attempts)
    cum attempted 2024FALL 12 (every attempt)

Student 2 fails ENG 001 and then withdraws: the W does not replace the F.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import asyncpg
import pytest
import pytest_asyncio

from app.core.config import settings
from app.ingestion.load_student_records import term_for
from app.ingestion.store import create_pool, migrate_database
from app.services.prereq_eligibility import (
    PrereqEdge,
    is_eligible,
    load_completed,
    load_course_id,
    load_grade_points,
)

pytestmark = pytest.mark.asyncio

ROWS = [
    # student, year, season, course, sub_type, credits, grade
    (1, 2023, "FALL", "CSC 101", "LECT", 3, "F"),
    (1, 2023, "FALL", "MATH 121", "LECT", 3, "A"),
    (1, 2024, "SPRG", "CSC 101", "LECT", 3, "C"),
    (1, 2024, "FALL", "CSC 101", "LECT", 3, "B"),
    (1, 2024, "FALL", "CSC 101", "LAB", 0, None),
    (2, 2023, "FALL", "ENG 001", "LECT", 3, "F"),
    (2, 2024, "SPRG", "ENG 001", "LECT", 3, "W"),
]


@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    p = await create_pool(settings.DATABASE_URL)
    await p.execute(
        "TRUNCATE enrollments, students, terms, courses RESTART IDENTITY CASCADE"
    )
    course_ids: dict[str, int] = {}
    for code in ("CSC 101", "MATH 121", "ENG 001"):
        course_id = await p.fetchval(
            "INSERT INTO courses (canonical_code, title) VALUES ($1, $1) "
            "RETURNING course_id",
            code,
        )
        course_ids[code] = course_id
        await p.execute(
            "INSERT INTO course_codes (code, course_id, is_primary) "
            "VALUES ($1, $2, TRUE)",
            code,
            course_id,
        )
    for sid in (1, 2):
        await p.execute("INSERT INTO students (student_id) VALUES ($1)", sid)
    seen: set[str] = set()
    for _sid, year, season, *_ in ROWS:
        term = term_for(year, season)
        if term.term_id not in seen:
            seen.add(term.term_id)
            await p.execute(
                "INSERT INTO terms (term_id, academic_year, season, term_order) "
                "VALUES ($1, $2, $3, $4)",
                term.term_id,
                term.academic_year,
                term.season,
                term.term_order,
            )
    for sid, year, season, course, sub, credits, grade in ROWS:
        await p.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_id, course_code, sub_type, section, "
            " credits, grade) "
            "VALUES ($1, $2, $3, $4, $5, '01', $6, $7)",
            sid,
            term_for(year, season).term_id,
            course_ids[course],
            course,
            sub,
            Decimal(credits),
            grade,
        )
    yield p
    await p.close()


async def gpa(pool, student, term):
    return await pool.fetchrow(
        "SELECT * FROM v_term_gpa WHERE student_id = $1 AND term_id = $2", student, term
    )


async def test_every_attempt_is_stored(pool) -> None:
    n = await pool.fetchval(
        "SELECT count(*) FROM enrollments "
        "WHERE student_id = 1 AND course_code = 'CSC 101'"
    )
    assert n == 4  # three lectures and one lab


async def test_only_the_latest_attempt_counts_for_gpa(pool) -> None:
    rows = await pool.fetch(
        "SELECT term_id, grade, counts_for_gpa FROM v_transcript "
        "WHERE student_id = 1 AND course_code = 'CSC 101' AND sub_type = 'LECT' "
        "ORDER BY term_order"
    )
    assert [(r["grade"], r["counts_for_gpa"]) for r in rows] == [
        ("F", False),
        ("C", False),
        ("B", True),
    ]


async def test_term_gpa_is_as_it_was_that_term(pool) -> None:
    assert (await gpa(pool, 1, "2023FALL"))["term_gpa"] == Decimal("2.00")
    assert (await gpa(pool, 1, "2024SPRG"))["term_gpa"] == Decimal("2.00")
    assert (await gpa(pool, 1, "2024FALL"))["term_gpa"] == Decimal("3.00")


async def test_cumulative_gpa_replaces_attempts_as_of_each_term(pool) -> None:
    assert (await gpa(pool, 1, "2023FALL"))["cum_gpa"] == Decimal("2.00")
    assert (await gpa(pool, 1, "2024SPRG"))["cum_gpa"] == Decimal("3.00")
    assert (await gpa(pool, 1, "2024FALL"))["cum_gpa"] == Decimal("3.50")


async def test_cumulative_credits(pool) -> None:
    last = await gpa(pool, 1, "2024FALL")
    assert last["cum_attempted"] == Decimal("12")  # every attempt
    assert last["cum_earned"] == Decimal("6")  # a repeated pass is earned once


async def test_withdrawal_does_not_replace_a_failing_grade(pool) -> None:
    assert (await gpa(pool, 2, "2024SPRG"))["cum_gpa"] == Decimal("0.00")


async def test_transfer_credits_are_earned_but_not_attempted(pool) -> None:
    term = term_for(2025, "FALL")
    await pool.execute(
        "INSERT INTO terms (term_id, academic_year, season, term_order) "
        "VALUES ($1, $2, $3, $4)",
        term.term_id,
        term.academic_year,
        term.season,
        term.term_order,
    )
    math = await load_course_id(pool, "MATH 121")
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (1, $1, $2, 'MATH 121', 'LECT', '01', 3, 'TR')",
        term.term_id,
        math,
    )
    row = await gpa(pool, 1, term.term_id)
    assert row["attempted"] == Decimal("0")
    assert row["earned"] == Decimal("3")
    assert row["transfer"] == Decimal("3")
    assert row["cum_attempted"] == Decimal("12")  # transfer adds no attempts
    assert row["cum_earned"] == Decimal("9")  # previous 6 + transfer 3


async def test_completed_courses_feed_the_eligibility_check(pool) -> None:
    csc = await load_course_id(pool, "CSC 101")
    math = await load_course_id(pool, "MATH 121")
    assert csc is not None and math is not None
    completed = await load_completed(pool, 1)
    assert completed == {csc: "B", math: "A"}
    assert await load_completed(pool, 2) == {}
    points = await load_grade_points(pool)
    ok = is_eligible(
        [PrereqEdge(1, csc, "prerequisite", "C")], completed, points=points
    )
    assert ok.eligible
    # student 2 only failed and withdrew, so the prerequisite is unmet
    no = is_eligible(
        [PrereqEdge(1, csc, "prerequisite")], await load_completed(pool, 2)
    )
    assert not no.eligible and no.unmet_groups == (1,)


async def test_two_sections_in_one_term_replace_each_other(pool) -> None:
    csc = await load_course_id(pool, "CSC 101")
    # Student 1 already has section 01 (B) in 2024FALL. A second section in the
    # same term must not count twice.
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (1, '2024FALL', $1, 'CSC 101', 'LECT', '06', 3, 'A')",
        csc,
    )
    row = await gpa(pool, 1, "2024FALL")
    assert row["term_gpa"] == Decimal("4.00")  # only section 06 counts
    assert row["attempted"] == Decimal("6")  # both sections are attempts
    assert row["earned"] == Decimal("3")
    assert row["cum_attempted"] == Decimal("15")
    assert row["cum_earned"] == Decimal("6")

    rows = await pool.fetch(
        "SELECT section, counts_for_gpa FROM v_transcript "
        "WHERE student_id = 1 AND course_id = $1 AND sub_type = 'LECT' "
        "AND term_id = '2024FALL' ORDER BY section",
        csc,
    )
    assert [(r["section"], r["counts_for_gpa"]) for r in rows] == [
        ("01", False),
        ("06", True),
    ]

    # The course total must not double just because two sections were attempted
    # in the same term.
    assert await pool.fetchval(
        "SELECT course_credits FROM v_completed_courses "
        "WHERE student_id = 1 AND course_id = $1",
        csc,
    ) == Decimal("3")


async def _new_course(pool, code: str, credits: int) -> int:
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


async def test_completed_courses_include_tutorial_and_component_credits(pool) -> None:
    tut = await _new_course(pool, "TUT 101", 2)
    mixed = await _new_course(pool, "LAB 101", 3)
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (1, '2024FALL', $1, 'TUT 101', 'TUT', '01', 2, 'A'), "
        "       (1, '2024FALL', $2, 'LAB 101', 'LECT', '01', 3, 'A'), "
        "       (1, '2024FALL', $2, 'LAB 101', 'LAB', '02', 1, 'A')",
        tut,
        mixed,
    )
    rows = {
        r["course_id"]: r["course_credits"]
        for r in await pool.fetch(
            "SELECT course_id, course_credits FROM v_completed_courses "
            "WHERE student_id = 1"
        )
    }
    # A tutorial-only course is a completed course, and components sum.
    assert rows[tut] == Decimal("2")
    assert rows[mixed] == Decimal("4")


async def test_same_term_components_all_count_for_gpa(pool) -> None:
    """A graded 0-credit lab must not replace the lecture in its own term."""
    course = await _new_course(pool, "CMP 101", 3)
    await pool.execute("INSERT INTO students (student_id) VALUES (3)")
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (3, '2024FALL', $1, 'CMP 101', 'LECT', '01', 3, 'A'), "
        "       (3, '2024FALL', $1, 'CMP 101', 'LAB', '01', 0, 'A')",
        course,
    )

    row = await gpa(pool, 3, "2024FALL")
    assert row["attempted"] == Decimal("3")
    assert row["earned"] == Decimal("3")
    assert row["gpa_credits"] == Decimal("3")
    assert row["term_gpa"] == Decimal("4.00")

    components = await pool.fetch(
        "SELECT sub_type, counts_for_gpa FROM v_transcript "
        "WHERE student_id = 3 AND course_id = $1 ORDER BY sub_type",
        course,
    )
    assert [(r["sub_type"], r["counts_for_gpa"]) for r in components] == [
        ("LAB", True),
        ("LECT", True),
    ]

    assert await pool.fetchval(
        "SELECT course_credits FROM v_completed_courses "
        "WHERE student_id = 3 AND course_id = $1",
        course,
    ) == Decimal("3")


async def test_same_term_credit_lab_adds_to_gpa_and_credits(pool) -> None:
    """A credit-bearing lab is part of the same-term course attempt."""
    course = await _new_course(pool, "CMP 106", 3)
    await pool.execute("INSERT INTO students (student_id) VALUES (3)")
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (3, '2024FALL', $1, 'CMP 106', 'LECT', '01', 3, 'A'), "
        "       (3, '2024FALL', $1, 'CMP 106', 'LAB', '01', 1, 'A')",
        course,
    )

    row = await gpa(pool, 3, "2024FALL")
    assert row["attempted"] == Decimal("4")
    assert row["earned"] == Decimal("4")
    assert row["gpa_credits"] == Decimal("4")
    assert row["term_gpa"] == Decimal("4.00")

    assert await pool.fetchval(
        "SELECT course_credits FROM v_completed_courses "
        "WHERE student_id = 3 AND course_id = $1",
        course,
    ) == Decimal("4")


async def test_component_only_retake_keeps_other_components(pool) -> None:
    """Retaking only the lab must not supersede the earlier lecture."""
    course = await _new_course(pool, "CMP 102", 3)
    await pool.execute("INSERT INTO students (student_id) VALUES (3)")
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (3, '2023FALL', $1, 'CMP 102', 'LECT', '01', 3, 'A'), "
        "       (3, '2023FALL', $1, 'CMP 102', 'LAB', '01', 1, 'A'), "
        "       (3, '2024FALL', $1, 'CMP 102', 'LAB', '01', 1, 'A')",
        course,
    )

    first = await gpa(pool, 3, "2023FALL")
    assert first["earned"] == Decimal("4")
    assert first["gpa_credits"] == Decimal("4")
    assert first["term_gpa"] == Decimal("4.00")

    last = await gpa(pool, 3, "2024FALL")
    assert last["cum_earned"] == Decimal("4")
    assert last["cum_gpa"] == Decimal("4.00")

    lecture = await pool.fetchrow(
        "SELECT superseded_at, counts_for_gpa FROM v_transcript "
        "WHERE student_id = 3 AND course_id = $1 AND sub_type = 'LECT'",
        course,
    )
    assert lecture["superseded_at"] is None
    assert lecture["counts_for_gpa"] is True

    labs = await pool.fetch(
        "SELECT term_id, counts_for_gpa FROM v_transcript "
        "WHERE student_id = 3 AND course_id = $1 AND sub_type = 'LAB' "
        "ORDER BY term_id",
        course,
    )
    assert [(r["term_id"], r["counts_for_gpa"]) for r in labs] == [
        ("2023FALL", False),
        ("2024FALL", True),
    ]

    assert await pool.fetchval(
        "SELECT course_credits FROM v_completed_courses "
        "WHERE student_id = 3 AND course_id = $1",
        course,
    ) == Decimal("4")


async def test_zero_credit_component_cannot_complete_a_failed_course(pool) -> None:
    """A passing tutorial must not complete a course whose lecture was failed."""
    course = await _new_course(pool, "CMP 103", 3)
    await pool.execute("INSERT INTO students (student_id) VALUES (3)")
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (3, '2023FALL', $1, 'CMP 103', 'LECT', '01', 3, 'F'), "
        "       (3, '2023FALL', $1, 'CMP 103', 'TUT', '01', 0, 'A')",
        course,
    )

    assert await pool.fetchval(
        "SELECT count(*) FROM v_completed_courses "
        "WHERE student_id = 3 AND course_id = $1",
        course,
    ) == 0
    assert course not in await load_completed(pool, 3)


async def test_completed_course_uses_credit_bearing_pass(pool) -> None:
    """An older 0-credit tutorial pass must not hide a later lecture pass."""
    course = await _new_course(pool, "CMP 104", 4)
    await pool.execute("INSERT INTO students (student_id) VALUES (3)")
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (3, '2023FALL', $1, 'CMP 104', 'TUT', '01', 0, 'A'), "
        "       (3, '2024FALL', $1, 'CMP 104', 'LECT', '01', 4, 'B-')",
        course,
    )

    row = await pool.fetchrow(
        "SELECT grade, term_id, course_credits FROM v_completed_courses "
        "WHERE student_id = 3 AND course_id = $1",
        course,
    )
    assert row["grade"] == "B-"
    assert row["term_id"] == "2024FALL"
    assert row["course_credits"] == Decimal("4")


async def test_zero_credit_only_course_still_counts_as_completed(pool) -> None:
    """A lab/tutorial-only course with no credit-bearing row is not lost."""
    course = await _new_course(pool, "CMP 105", 0)
    await pool.execute("INSERT INTO students (student_id) VALUES (3)")
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (3, '2023FALL', $1, 'CMP 105', 'LAB', '01', 0, 'A')",
        course,
    )

    row = await pool.fetchrow(
        "SELECT grade, course_credits FROM v_completed_courses "
        "WHERE student_id = 3 AND course_id = $1",
        course,
    )
    assert row["grade"] == "A"
    assert row["course_credits"] == Decimal("0")


async def test_transfer_flag_and_in_progress_are_derived(pool) -> None:
    math = await load_course_id(pool, "MATH 121")
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (1, '2023FALL', $1, 'MATH 121', 'LECT', '02', 3, 'TR'), "
        "       (1, '2023FALL', $1, 'MATH 121', 'LECT', '03', 3, NULL)",
        math,
    )
    rows = await pool.fetch(
        "SELECT section, is_transfer, is_in_progress FROM enrollments "
        "WHERE student_id = 1 AND course_id = $1 AND section IN ('02', '03') "
        "ORDER BY section",
        math,
    )
    assert [(r["section"], r["is_transfer"], r["is_in_progress"]) for r in rows] == [
        ("02", True, False),
        ("03", False, True),
    ]

    # Direct SQL cannot desynchronise the flag from the grade.
    await pool.execute(
        "UPDATE enrollments SET is_transfer = FALSE "
        "WHERE student_id = 1 AND course_id = $1 AND section = '02'",
        math,
    )
    assert await pool.fetchval(
        "SELECT is_transfer FROM enrollments "
        "WHERE student_id = 1 AND course_id = $1 AND section = '02'",
        math,
    )


# --------------------------------------------------------------------------- #
# Task 2.12 schema & constraint checks on 0005_student_records + R002_views
# --------------------------------------------------------------------------- #
async def test_student_records_schema_metadata(pool) -> None:
    """Proves via information_schema and pg_catalog that term_summaries has a
    composite (student_id, term_id) PK, child tables cascade on student delete,
    and enrollments has indexes on (student_id, term_id) and (course_code)."""
    pk_rows = await pool.fetch("""
        SELECT kcu.column_name
        FROM information_schema.table_constraints AS tc
        JOIN information_schema.key_column_usage AS kcu
          ON tc.constraint_name = kcu.constraint_name
         AND tc.table_schema = kcu.table_schema
        WHERE tc.table_schema = 'public'
          AND tc.table_name = 'term_summaries'
          AND tc.constraint_type = 'PRIMARY KEY'
        ORDER BY kcu.ordinal_position
        """)
    assert [r["column_name"] for r in pk_rows] == ["student_id", "term_id"]

    fk_rows = await pool.fetch("""
        SELECT
            kcu.table_name AS source_table,
            kcu.column_name AS source_column,
            ccu.table_name AS target_table,
            ccu.column_name AS target_column,
            rc.delete_rule AS delete_rule
        FROM information_schema.table_constraints AS tc
        JOIN information_schema.key_column_usage AS kcu
          ON tc.constraint_name = kcu.constraint_name
         AND tc.table_schema = kcu.table_schema
        JOIN information_schema.constraint_column_usage AS ccu
          ON ccu.constraint_name = tc.constraint_name
         AND ccu.table_schema = tc.table_schema
        JOIN information_schema.referential_constraints AS rc
          ON rc.constraint_name = tc.constraint_name
         AND rc.constraint_schema = tc.table_schema
        WHERE tc.constraint_type = 'FOREIGN KEY'
          AND tc.table_schema = 'public'
          AND kcu.table_name IN ('enrollments', 'test_scores', 'term_summaries')
        """)
    fks = {
        (r["source_table"], r["source_column"]): (
            r["target_table"],
            r["target_column"],
            r["delete_rule"],
        )
        for r in fk_rows
    }
    assert fks[("enrollments", "student_id")] == ("students", "student_id", "CASCADE")
    assert fks[("enrollments", "term_id")][:2] == ("terms", "term_id")
    assert fks[("enrollments", "course_id")][:2] == ("courses", "course_id")
    assert fks[("enrollments", "course_code")][:2] == ("course_codes", "code")
    assert fks[("enrollments", "grade")][:2] == ("grade_scale", "grade")
    assert fks[("test_scores", "student_id")] == ("students", "student_id", "CASCADE")
    assert fks[("term_summaries", "student_id")] == (
        "students",
        "student_id",
        "CASCADE",
    )
    assert fks[("term_summaries", "term_id")][:2] == ("terms", "term_id")

    idx_rows = await pool.fetch("""
        SELECT
            ARRAY(
                SELECT a.attname
                FROM unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ord)
                JOIN pg_attribute AS a
                  ON a.attrelid = t.oid AND a.attnum = k.attnum
                ORDER BY k.ord
            ) AS columns
        FROM pg_index AS ix
        JOIN pg_class AS t ON t.oid = ix.indrelid
        JOIN pg_namespace AS n ON n.oid = t.relnamespace
        WHERE n.nspname = 'public'
          AND t.relname = 'enrollments'
        """)
    enroll_index_cols = {tuple(r["columns"]) for r in idx_rows}
    assert ("student_id", "term_id") in enroll_index_cols
    assert ("course_code",) in enroll_index_cols


async def test_two_students_can_have_term_summaries_for_same_term(pool) -> None:
    """Proves that PRIMARY KEY (student_id, term_id) allows two students to
    store summaries for the same term while rejecting duplicate pairs."""
    await pool.execute(
        "INSERT INTO term_summaries (student_id, term_id, attempted_credits, "
        "earned_credits, gpa_credits, quality_points, term_gpa, cum_gpa) VALUES "
        "(1, '2023FALL', 6, 3, 6, 12, 2.00, 2.00), "
        "(2, '2023FALL', 3, 0, 3, 0, 0.00, 0.00)"
    )
    count = await pool.fetchval(
        "SELECT count(*) FROM term_summaries WHERE term_id = '2023FALL'"
    )
    assert count == 2

    with pytest.raises(asyncpg.UniqueViolationError):
        await pool.execute(
            "INSERT INTO term_summaries (student_id, term_id) VALUES (1, '2023FALL')"
        )


async def test_unknown_grade_or_course_rejected(pool) -> None:
    """Proves that enrollments foreign keys to courses, course_codes, and
    grade_scale reject unknown courses and unknown letter grades."""
    csc = await load_course_id(pool, "CSC 101")

    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_id, course_code, sub_type, section, "
            " credits, grade) "
            "VALUES (1, '2023FALL', 999999, 'UNKNOWN 999', 'LECT', '01', 3, 'A')"
        )

    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_id, course_code, sub_type, section, "
            " credits, grade) "
            "VALUES (1, '2023FALL', $1, 'CSC 101', 'LECT', '09', 3, 'Z+')",
            csc,
        )


async def test_deleting_student_cascades_to_children(pool) -> None:
    """Proves that deleting a students row cascades to remove its enrollments,
    test_scores, and term_summaries rows."""
    await pool.execute(
        "INSERT INTO test_scores (student_id, test_name, test_date, score) "
        "VALUES (1, 'English Placement', $1, 90.00)",
        date(2023, 9, 1),
    )
    await pool.execute(
        "INSERT INTO term_summaries (student_id, term_id, attempted_credits) "
        "VALUES (1, '2023FALL', 6)"
    )

    await pool.execute("DELETE FROM students WHERE student_id = 1")

    for table in ("enrollments", "test_scores", "term_summaries"):
        remaining = await pool.fetchval(
            f"SELECT count(*) FROM {table} WHERE student_id = 1"
        )
        assert remaining == 0


async def test_non_negative_check_constraints(pool) -> None:
    """Proves that negative credits, quality points, test scores, and term
    summary figures are rejected by CHECK constraints."""
    csc = await load_course_id(pool, "CSC 101")

    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_id, course_code, sub_type, section, "
            " credits) "
            "VALUES (1, '2023FALL', $1, 'CSC 101', 'LECT', '91', -3)",
            csc,
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_id, course_code, sub_type, section, "
            " credits, quality_points) "
            "VALUES (1, '2023FALL', $1, 'CSC 101', 'LECT', '92', 3, -1)",
            csc,
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO test_scores (student_id, test_name, score) "
            "VALUES (1, 'Placement', -5)"
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO term_summaries (student_id, term_id, attempted_credits) "
            "VALUES (1, '2023FALL', -3)"
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO term_summaries (student_id, term_id, term_gpa) "
            "VALUES (1, '2023FALL', -0.50)"
        )


async def test_non_gpa_grade_is_excluded_from_gpa_denominator_and_numerator(
    pool,
) -> None:
    """Proves that a pass/fail grade (P, counts_in_gpa = FALSE) adds to
    attempted and earned credits without changing gpa_credits, qp, or GPA."""
    sem = await _new_course(pool, "SEM 101", 3)
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, "
        " credits, grade) "
        "VALUES (1, '2024FALL', $1, 'SEM 101', 'LECT', '01', 3, 'P')",
        sem,
    )
    row = await gpa(pool, 1, "2024FALL")
    # 2024FALL had CSC 101 LECT (3 cr, B -> 9 QP) + LAB (0 cr, NULL) + SEM 101 (3 cr, P)
    assert row["attempted"] == Decimal("6")
    assert row["earned"] == Decimal("6")
    assert row["gpa_credits"] == Decimal("3")
    assert row["qp"] == Decimal("9.00")
    assert row["term_gpa"] == Decimal("3.00")
