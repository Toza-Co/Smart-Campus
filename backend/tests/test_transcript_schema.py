"""Schema and constraint tests for the transcript migration (Task 2.12).

OVERVIEW
--------
Verifies that ``0005_transcript.sql`` creates the five student transcript tables
(``students``, ``terms``, ``enrollments``, ``test_scores``, ``term_summaries``)
and the two views (``v_transcript``, ``v_term_gpa``), reuses ``courses`` and
``grade_scale`` from ``0002_academic_core.sql``, enforces composite primary
keys, foreign keys, ``ON DELETE CASCADE`` rules, ``CHECK`` constraints, and
indexes, and computes accurate transcript and GPA projections.

IMPORTANT (CI & pgvector initialization)
----------------------------------------
``_prepare_test_database`` connects directly with ``asyncpg.connect``, enables
``vector``, and applies all SQL migrations BEFORE ``create_pool`` is called.
If no PostgreSQL database is reachable, the fixture skips cleanly.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import asyncpg
import pytest
import pytest_asyncio

from app.core.config import settings
from app.ingestion.store import (
    _MIGRATIONS_DIR,
    _candidate_dsns,
    _split_statements,
    apply_migration,
    create_pool,
)

pytestmark = pytest.mark.asyncio

_TRANSCRIPT_MIGRATION_FILE = _MIGRATIONS_DIR / "0005_transcript.sql"

COURSES = [
    ("CSCI 101", "Intro to Programming", "Lecture", 3),
    ("CSCI 102", "Data Structures", "Lecture", 3),
    ("CSCI 201", "Algorithms", "Lecture", 3),
    ("CSCI 202", "Seminar (Pass/Fail)", "Lecture", 3),
    ("MATH 201", "Linear Algebra", "Lecture", 3),
    ("ENGL 101", "Academic English", "Lecture", 3),
]

# (grade, quality_points, counts_in_gpa)
GRADES = [
    ("A", Decimal("4.00"), True),
    ("B", Decimal("3.00"), True),
    ("C", Decimal("2.00"), True),
    ("D", Decimal("1.00"), True),
    ("F", Decimal("0.00"), True),
    ("P", None, False),
    ("TR", None, False),
]

TERMS = [
    ("2023FALL", "2023-2024", "Fall", 1),
    ("2024SPRING", "2023-2024", "Spring", 2),
]


async def _prepare_test_database(dsn: str) -> None:
    """Enable pgvector and apply all SQL migrations before creating a pool."""
    last_err: Exception | None = None
    conn: asyncpg.Connection | None = None
    for cand in _candidate_dsns(dsn):
        try:
            conn = await asyncpg.connect(cand, timeout=3.0)
            break
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as err:
            last_err = err
            continue

    if conn is None:
        if last_err is not None:
            raise last_err
        raise RuntimeError(f"Could not connect to any candidate DSN for {dsn}")

    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        for migration_file in sorted(_MIGRATIONS_DIR.glob("*.sql")):
            script = migration_file.read_text(encoding="utf-8")
            for statement in _split_statements(script):
                await conn.execute(statement)
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    """Prepare the database, create an asyncpg pool, and seed catalog/terms."""
    if not settings.DATABASE_URL:
        pytest.skip("DATABASE_URL is not configured")
    try:
        await _prepare_test_database(settings.DATABASE_URL)
        p = await create_pool(settings.DATABASE_URL)
    except (
        OSError,
        asyncpg.PostgresError,
        asyncpg.InterfaceError,
        RuntimeError,
    ) as err:
        pytest.skip(f"PostgreSQL database is not reachable: {err}")

    try:
        await p.execute(
            "TRUNCATE students, terms, enrollments, test_scores, term_summaries, "
            "grade_scale, courses, programs RESTART IDENTITY CASCADE"
        )
        for code, title, sub_type, credits in COURSES:
            await p.execute(
                "INSERT INTO courses (course_code, title, sub_type, default_credits) "
                "VALUES ($1, $2, $3, $4)",
                code,
                title,
                sub_type,
                Decimal(credits),
            )
        for grade, qp, counts_in_gpa in GRADES:
            await p.execute(
                "INSERT INTO grade_scale (grade, quality_points, counts_in_gpa) "
                "VALUES ($1, $2, $3)",
                grade,
                qp,
                counts_in_gpa,
            )
        for term_id, academic_year, season, term_order in TERMS:
            await p.execute(
                "INSERT INTO terms (term_id, academic_year, season, term_order) "
                "VALUES ($1, $2, $3, $4)",
                term_id,
                academic_year,
                season,
                term_order,
            )
        yield p
    finally:
        await p.execute(
            "TRUNCATE students, terms, enrollments, test_scores, term_summaries "
            "RESTART IDENTITY CASCADE"
        )
        await p.close()


# --------------------------------------------------------------------------- #
# 1. Idempotency: all migrations apply cleanly twice in a row
# --------------------------------------------------------------------------- #
async def test_migrations_apply_cleanly_twice(pool: asyncpg.Pool) -> None:
    """Proves that executing 0005_transcript.sql and the full apply_migration
    runner twice in a row on an already-migrated database does not raise."""
    assert _TRANSCRIPT_MIGRATION_FILE.is_file()
    script = _TRANSCRIPT_MIGRATION_FILE.read_text(encoding="utf-8")
    async with pool.acquire() as conn:
        for _ in range(2):
            for statement in _split_statements(script):
                await conn.execute(statement)

    await apply_migration(pool)
    await apply_migration(pool)


# --------------------------------------------------------------------------- #
# 2. Catalog metadata: tables, views, PKs, FKs/CASCADE, CHECKs, and indexes
# --------------------------------------------------------------------------- #
async def test_tables_pks_fks_checks_and_indexes_exist(pool: asyncpg.Pool) -> None:
    """Proves via information_schema and pg_catalog that all expected tables,
    views, composite PKs, FKs with ON DELETE CASCADE, CHECK constraints, and
    indexes exist."""
    # Tables and views in information_schema.tables
    table_rows = await pool.fetch("""
        SELECT table_name, table_type
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_name IN (
              'students', 'terms', 'enrollments', 'test_scores',
              'term_summaries', 'v_transcript', 'v_term_gpa'
          )
        """)
    found = {r["table_name"]: r["table_type"] for r in table_rows}
    assert found == {
        "students": "BASE TABLE",
        "terms": "BASE TABLE",
        "enrollments": "BASE TABLE",
        "test_scores": "BASE TABLE",
        "term_summaries": "BASE TABLE",
        "v_transcript": "VIEW",
        "v_term_gpa": "VIEW",
    }

    # Composite PK on term_summaries(student_id, term_id)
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

    # Foreign keys and ON DELETE CASCADE rules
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
    assert fks[("enrollments", "course_code")][:2] == ("courses", "course_code")
    assert fks[("enrollments", "grade")][:2] == ("grade_scale", "grade")
    assert fks[("test_scores", "student_id")] == ("students", "student_id", "CASCADE")
    assert fks[("term_summaries", "student_id")] == (
        "students",
        "student_id",
        "CASCADE",
    )
    assert fks[("term_summaries", "term_id")][:2] == ("terms", "term_id")

    # Indexes on enrollments(student_id, term_id) and enrollments(course_code)
    idx_rows = await pool.fetch("""
        SELECT
            t.relname AS table_name,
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

    # CHECK constraints exist on terms, enrollments, test_scores, term_summaries
    check_rows = await pool.fetch("""
        SELECT DISTINCT t.relname AS table_name
        FROM pg_constraint AS c
        JOIN pg_class AS t ON t.oid = c.conrelid
        JOIN pg_namespace AS n ON n.oid = t.relnamespace
        WHERE n.nspname = 'public'
          AND c.contype = 'c'
          AND t.relname IN ('terms', 'enrollments', 'test_scores', 'term_summaries')
        """)
    assert {r["table_name"] for r in check_rows} == {
        "terms",
        "enrollments",
        "test_scores",
        "term_summaries",
    }


# --------------------------------------------------------------------------- #
# 3. Two students can each have a term_summaries row for the same term
# --------------------------------------------------------------------------- #
async def test_two_students_can_have_term_summaries_for_same_term(
    pool: asyncpg.Pool,
) -> None:
    """Proves that PRIMARY KEY (student_id, term_id) allows two students to
    store summaries for the same term while rejecting duplicate pairs."""
    await pool.execute(
        "INSERT INTO students (student_id, full_name, program, major) VALUES "
        "(1001, 'Student One', 'ITCS', 'CS'), "
        "(1002, 'Student Two', 'ITCS', 'CS')"
    )
    await pool.execute(
        "INSERT INTO term_summaries (student_id, term_id, attempted_credits, "
        "earned_credits, gpa_credits, quality_points, term_gpa, cum_gpa) VALUES "
        "(1001, '2023FALL', 15, 15, 15, 60, 4.00, 4.00), "
        "(1002, '2023FALL', 12, 12, 12, 36, 3.00, 3.00)"
    )

    count = await pool.fetchval(
        "SELECT count(*) FROM term_summaries WHERE term_id = '2023FALL'"
    )
    assert count == 2

    with pytest.raises(asyncpg.UniqueViolationError):
        await pool.execute(
            "INSERT INTO term_summaries (student_id, term_id) VALUES (1001, '2023FALL')"
        )


# --------------------------------------------------------------------------- #
# 4. Unknown grade or course is rejected with an FK violation
# --------------------------------------------------------------------------- #
async def test_unknown_grade_or_course_rejected(pool: asyncpg.Pool) -> None:
    """Proves that enrollments foreign keys to courses and grade_scale reject
    unknown course codes and unknown letter grades."""
    await pool.execute(
        "INSERT INTO students (student_id, full_name) VALUES (1001, 'Student One')"
    )

    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_code, sub_type, grade, credits_attempted) "
            "VALUES (1001, '2023FALL', 'UNKNOWN 999', 'Lecture', 'A', 3)"
        )

    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_code, sub_type, grade, credits_attempted) "
            "VALUES (1001, '2023FALL', 'CSCI 101', 'Lecture', 'Z+', 3)"
        )


# --------------------------------------------------------------------------- #
# 5. Deleting a student cascades to enrollments, test_scores, and term_summaries
# --------------------------------------------------------------------------- #
async def test_deleting_student_cascades_to_children(pool: asyncpg.Pool) -> None:
    """Proves that deleting a students row cascades to remove its enrollments,
    test_scores, and term_summaries rows."""
    await pool.execute(
        "INSERT INTO students (student_id, full_name) VALUES (1001, 'Student One')"
    )
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_code, sub_type, grade, credits_attempted, "
        "credits_earned, quality_points) "
        "VALUES (1001, '2023FALL', 'CSCI 101', 'Lecture', 'A', 3, 3, 12)"
    )
    await pool.execute(
        "INSERT INTO test_scores (student_id, test_name, test_date, score) "
        "VALUES (1001, 'English Placement', $1, 90.00)",
        date(2023, 9, 1),
    )
    await pool.execute(
        "INSERT INTO term_summaries (student_id, term_id, attempted_credits) "
        "VALUES (1001, '2023FALL', 3)"
    )

    await pool.execute("DELETE FROM students WHERE student_id = 1001")

    for table in ("enrollments", "test_scores", "term_summaries"):
        remaining = await pool.fetchval(
            f"SELECT count(*) FROM {table} WHERE student_id = 1001"
        )
        assert remaining == 0


# --------------------------------------------------------------------------- #
# 6. v_term_gpa calculation: 2 terms, mixed grades, counts_in_gpa=FALSE, transfer
# --------------------------------------------------------------------------- #
async def test_v_term_gpa_computes_term_and_cumulative_gpa(pool: asyncpg.Pool) -> None:
    """Proves that v_term_gpa computes accurate term and cumulative GPA over
    2 terms with mixed grades, a pass/fail grade (counts_in_gpa = FALSE), and
    a transfer course (is_transfer = TRUE)."""
    await pool.execute(
        "INSERT INTO students (student_id, full_name) VALUES (1001, 'Student One')"
    )

    # Term 1 (2023FALL, term_order=1):
    # - CSCI 101: A (3 attempted, 3 earned, 12.0 QP, counts_in_gpa=TRUE)
    # - MATH 201: B (3 attempted, 3 earned,  9.0 QP, counts_in_gpa=TRUE)
    # - ENGL 101: Transfer course (0 attempted, 3 earned, 0 QP, is_transfer=TRUE)
    # Term 1: attempted=6, earned=9, gpa_credits=6, qp=21, transfer=3,
    #         term_gpa = 21 / 6 = 3.50, cum_gpa = 3.50
    await pool.execute("""
        INSERT INTO enrollments
            (student_id, term_id, course_code, sub_type, grade,
             credits_attempted, credits_earned, quality_points, is_transfer)
        VALUES
            (1001, '2023FALL', 'CSCI 101', 'Lecture', 'A',  3, 3, 12, FALSE),
            (1001, '2023FALL', 'MATH 201', 'Lecture', 'B',  3, 3,  9, FALSE),
            (1001, '2023FALL', 'ENGL 101', 'Lecture', 'TR', 0, 3,  0, TRUE)
        """)

    # Term 2 (2024SPRING, term_order=2):
    # - CSCI 102: A (3 attempted, 3 earned, 12.0 QP, counts_in_gpa=TRUE)
    # - CSCI 201: C (3 attempted, 3 earned,  6.0 QP, counts_in_gpa=TRUE)
    # - CSCI 202: P (3 attempted, 3 earned,  0.0 QP, counts_in_gpa=FALSE)
    # Term 2: attempted=9, earned=9, gpa_credits=6, qp=18, transfer=0,
    #         term_gpa = 18 / 6 = 3.00
    # Cumulative: cum_attempted=15, cum_earned=18, cum_gpa_credits=12,
    #             cum_qp=39, cum_transfer=3, cum_gpa = 39 / 12 = 3.25
    await pool.execute("""
        INSERT INTO enrollments
            (student_id, term_id, course_code, sub_type, grade,
             credits_attempted, credits_earned, quality_points, is_transfer)
        VALUES
            (1001, '2024SPRING', 'CSCI 102', 'Lecture', 'A', 3, 3, 12, FALSE),
            (1001, '2024SPRING', 'CSCI 201', 'Lecture', 'C', 3, 3,  6, FALSE),
            (1001, '2024SPRING', 'CSCI 202', 'Lecture', 'P', 3, 3,  0, FALSE)
        """)

    rows = await pool.fetch(
        "SELECT * FROM v_term_gpa WHERE student_id = 1001 ORDER BY term_id"
    )
    assert len(rows) == 2

    fall, spring = rows[0], rows[1]
    assert fall["term_id"] == "2023FALL"
    assert fall["attempted"] == Decimal("6.00")
    assert fall["earned"] == Decimal("9.00")
    assert fall["gpa_credits"] == Decimal("6.00")
    assert fall["qp"] == Decimal("21.00")
    assert fall["transfer"] == Decimal("3.00")
    assert fall["term_gpa"] == Decimal("3.50")
    assert fall["cum_attempted"] == Decimal("6.00")
    assert fall["cum_earned"] == Decimal("9.00")
    assert fall["cum_gpa_credits"] == Decimal("6.00")
    assert fall["cum_qp"] == Decimal("21.00")
    assert fall["cum_transfer"] == Decimal("3.00")
    assert fall["cum_gpa"] == Decimal("3.50")

    assert spring["term_id"] == "2024SPRING"
    assert spring["attempted"] == Decimal("9.00")
    assert spring["earned"] == Decimal("9.00")
    assert spring["gpa_credits"] == Decimal("6.00")
    assert spring["qp"] == Decimal("18.00")
    assert spring["transfer"] == Decimal("0.00")
    assert spring["term_gpa"] == Decimal("3.00")
    assert spring["cum_attempted"] == Decimal("15.00")
    assert spring["cum_earned"] == Decimal("18.00")
    assert spring["cum_gpa_credits"] == Decimal("12.00")
    assert spring["cum_qp"] == Decimal("39.00")
    assert spring["cum_transfer"] == Decimal("3.00")
    assert spring["cum_gpa"] == Decimal("3.25")


# --------------------------------------------------------------------------- #
# 7. v_transcript returns student_id and term_order
# --------------------------------------------------------------------------- #
async def test_v_transcript_returns_student_id_and_term_order(
    pool: asyncpg.Pool,
) -> None:
    """Proves that v_transcript exposes student_id and term_order so callers
    can filter by student and sort chronologically."""
    await pool.execute(
        "INSERT INTO students (student_id, full_name) VALUES (1001, 'Student One')"
    )
    await pool.execute("""
        INSERT INTO enrollments
            (student_id, term_id, course_code, sub_type, grade,
             credits_attempted, credits_earned, quality_points, is_transfer)
        VALUES
            (1001, '2024SPRING', 'CSCI 102', 'Lecture', 'B', 3, 3,  9, FALSE),
            (1001, '2023FALL',   'CSCI 101', 'Lecture', 'A', 3, 3, 12, FALSE)
        """)

    rows = await pool.fetch(
        "SELECT student_id, term_id, term_order, course_code, course_title, "
        "grade, grade_qp_per_credit, counts_in_gpa "
        "FROM v_transcript WHERE student_id = $1 ORDER BY term_order, course_code",
        1001,
    )
    assert len(rows) == 2
    assert rows[0]["student_id"] == 1001
    assert rows[0]["term_id"] == "2023FALL"
    assert rows[0]["term_order"] == 1
    assert rows[0]["course_code"] == "CSCI 101"
    assert rows[0]["course_title"] == "Intro to Programming"
    assert rows[0]["grade_qp_per_credit"] == Decimal("4.00")
    assert rows[0]["counts_in_gpa"] is True

    assert rows[1]["student_id"] == 1001
    assert rows[1]["term_id"] == "2024SPRING"
    assert rows[1]["term_order"] == 2
    assert rows[1]["course_code"] == "CSCI 102"


# --------------------------------------------------------------------------- #
# 8. Uniqueness & CHECK constraints: retakes allowed across terms, bad values fail
# --------------------------------------------------------------------------- #
async def test_retakes_and_check_constraints(pool: asyncpg.Pool) -> None:
    """Proves that UNIQUE (student_id, term_id, course_code, sub_type) permits
    Lecture + Tutorial in the same term and retakes in later terms, while
    rejecting duplicate same-term components and negative credits/scores."""
    await pool.execute(
        "INSERT INTO students (student_id, full_name) VALUES (1001, 'Student One')"
    )

    # Lecture + Tutorial in 2023FALL and retake of Lecture in 2024SPRING succeed.
    await pool.execute("""
        INSERT INTO enrollments
            (student_id, term_id, course_code, sub_type, grade, credits_attempted)
        VALUES
            (1001, '2023FALL',   'CSCI 101', 'Lecture',  'F',  3),
            (1001, '2023FALL',   'CSCI 101', 'Tutorial', NULL, 0),
            (1001, '2024SPRING', 'CSCI 101', 'Lecture',  'B',  3)
        """)

    # Duplicate same-term same-sub_type enrollment is rejected.
    with pytest.raises(asyncpg.UniqueViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_code, sub_type, grade, credits_attempted) "
            "VALUES (1001, '2023FALL', 'CSCI 101', 'Lecture', 'A', 3)"
        )

    # Negative credits, quality points, or test scores are rejected by CHECK.
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_code, sub_type, credits_attempted) "
            "VALUES (1001, '2024SPRING', 'CSCI 102', 'Lecture', -3)"
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_code, sub_type, quality_points) "
            "VALUES (1001, '2024SPRING', 'CSCI 102', 'Lecture', -1)"
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO test_scores (student_id, test_name, score) "
            "VALUES (1001, 'Placement', -5)"
        )
