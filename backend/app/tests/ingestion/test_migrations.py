"""Tests for the migration runner in ``app.ingestion.store``.

The first group is pure: it checks which files are still pending, that an edited,
removed or out-of-order file is rejected, and that line endings do not change a
checksum. The integration tests need Postgres (``settings.DATABASE_URL``): they
apply the real ``scripts/migrations`` (0001-0006 plus 0008) and ``scripts/repeatable``
(R001-R002) files, verify that nothing runs again on a second run, verify that
tampering with a recorded checksum raises ``MigrationError``, and check that
chat and transcript tables coexist without duplicate table definitions.
"""

from __future__ import annotations

import re

import pytest
import pytest_asyncio

from app.core.config import settings
from app.ingestion.store import (
    _MIGRATIONS_DIR,
    _REPEATABLE_DIR,
    MigrationError,
    apply_migration,
    create_pool,
    migrate_database,
    pending_migrations,
    script_checksum,
)

A = ("0001_a.sql", "CREATE TABLE a (id int)")
B = ("0002_b.sql", "CREATE TABLE b (id int)")
C = ("0003_c.sql", "CREATE TABLE c (id int)")


def applied(*scripts):
    return {name: script_checksum(sql) for name, sql in scripts}


def test_everything_is_pending_on_an_empty_database():
    assert pending_migrations([A, B], {}) == [A, B]


def test_only_new_files_are_pending():
    assert pending_migrations([A, B, C], applied(A, B)) == [C]


def test_nothing_pending_when_all_applied():
    assert pending_migrations([A, B], applied(A, B)) == []


def test_editing_an_applied_file_is_rejected():
    edited = (A[0], A[1] + " -- changed")
    with pytest.raises(MigrationError, match="edited after it was applied"):
        pending_migrations([edited, B], applied(A))


def test_removed_applied_file_is_rejected():
    with pytest.raises(MigrationError, match="missing from disk"):
        pending_migrations([A], applied(A, B))


def test_new_file_sorting_before_an_applied_one_is_rejected():
    with pytest.raises(MigrationError, match="sort before"):
        pending_migrations([A, B, C], applied(A, C))


@pytest.mark.parametrize("name", ["1_a.sql", "0001-a.sql", "0001_A.sql", "0001_a.txt"])
def test_malformed_names_are_rejected(name):
    with pytest.raises(MigrationError, match="migration names"):
        pending_migrations([(name, "SELECT 1")], {})


def test_checksum_ignores_line_endings():
    assert script_checksum("a\r\nb\r\n") == script_checksum("a\nb\n")
    assert script_checksum("a") != script_checksum("b")


def test_real_files_follow_the_naming_rule():
    names = sorted(p.name for p in _MIGRATIONS_DIR.glob("*.sql"))
    assert names == [
        "0001_campus_knowledge.sql",
        "0002_catalog.sql",
        "0003_prerequisites.sql",
        "0004_degree_plans.sql",
        "0005_student_records.sql",
        "0006_chat_persistence.sql",
        "0007_transcript_uploads.sql",
        "0008_chunk_pages.sql",
        "0009_term_order_calendar_year.sql",
        "0011_degree_audit_article_and_plan_map.sql",
        "0012_knowledge_source_type.sql",
        "0013_user_student_link.sql",
    ]
    assert all(re.match(r"^\d{4}_[a-z0-9_]+\.sql$", n) for n in names)
    numbers = [int(n[:4]) for n in names]
    assert numbers == sorted(numbers)
    assert len(numbers) == len(set(numbers))
    repeatables = sorted(p.name for p in _REPEATABLE_DIR.glob("R*.sql"))
    assert repeatables == ["R001_grade_scale.sql", "R002_views.sql"]


def test_no_duplicate_table_definitions_across_migrations():
    create_table_re = re.compile(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z0-9_]+)",
        re.IGNORECASE,
    )
    seen: dict[str, str] = {}
    for path in sorted(_MIGRATIONS_DIR.glob("*.sql")):
        for match in create_table_re.finditer(path.read_text(encoding="utf-8")):
            table = match.group(1).lower()
            assert (
                table not in seen
            ), f"Table {table!r} defined in both {seen[table]} and {path.name}"
            seen[table] = path.name


# --------------------------------------------------------------------------- #
# Integration (needs Postgres with the pgvector extension)
# --------------------------------------------------------------------------- #
@pytest_asyncio.fixture
async def pool():
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)  # also works on an empty database
    p = await create_pool(settings.DATABASE_URL)
    try:
        yield p
    finally:
        await p.close()


@pytest.mark.asyncio
async def test_second_run_applies_nothing_and_records_every_file(pool) -> None:
    await apply_migration(pool)
    assert await apply_migration(pool) == []
    recorded = [
        r["filename"]
        for r in await pool.fetch(
            "SELECT filename FROM schema_migrations ORDER BY filename"
        )
    ]
    assert set(recorded) == {p.name for p in _MIGRATIONS_DIR.glob("*.sql")}


@pytest.mark.asyncio
async def test_repeatable_scripts_seed_grades_and_create_views(pool) -> None:
    await apply_migration(pool)
    assert (
        await pool.fetchval("SELECT is_passing FROM grade_scale WHERE grade = 'F'")
        is False
    )
    assert (
        await pool.fetchval("SELECT is_passing FROM grade_scale WHERE grade = 'A'")
        is True
    )
    views = {
        r["viewname"]
        for r in await pool.fetch(
            "SELECT viewname FROM pg_views WHERE schemaname = 'public'"
        )
    }
    assert {"v_transcript", "v_term_gpa", "v_completed_courses"} <= views


@pytest.mark.asyncio
async def test_tampered_checksum_in_schema_migrations_raises_migration_error(
    pool,
) -> None:
    original = await pool.fetchval(
        "SELECT checksum FROM schema_migrations "
        "WHERE filename = '0006_chat_persistence.sql'"
    )
    assert original is not None
    try:
        await pool.execute(
            "UPDATE schema_migrations SET checksum = 'tampered' "
            "WHERE filename = '0006_chat_persistence.sql'"
        )
        with pytest.raises(MigrationError, match="edited after it was applied"):
            await apply_migration(pool)
    finally:
        await pool.execute(
            "UPDATE schema_migrations SET checksum = $1 "
            "WHERE filename = '0006_chat_persistence.sql'",
            original,
        )


@pytest.mark.asyncio
async def test_chat_and_transcript_tables_coexist(pool) -> None:
    rows = await pool.fetch("""
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_type = 'BASE TABLE'
        """)
    tables = {r["table_name"] for r in rows}
    expected_chat = {"users", "chat_sessions", "chat_messages", "message_feedback"}
    expected_transcript = {
        "students",
        "terms",
        "enrollments",
        "test_scores",
        "term_summaries",
    }
    assert expected_chat <= tables
    assert expected_transcript <= tables
