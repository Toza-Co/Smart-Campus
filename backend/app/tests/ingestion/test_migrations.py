"""Tests for the migration runner in ``app.ingestion.store``.

The first group is pure: it checks which files are still pending, that an edited,
removed or out-of-order file is rejected, and that line endings do not change a
checksum. The last two tests need Postgres (``settings.DATABASE_URL``): they apply
the real ``scripts/migrations`` and ``scripts/repeatable`` files twice and check
that nothing runs again.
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


def test_real_files_follow_the_naming_rule_and_have_no_gaps():
    names = sorted(p.name for p in _MIGRATIONS_DIR.glob("*.sql"))
    assert names, "no migrations found"
    assert all(re.match(r"^\d{4}_[a-z0-9_]+\.sql$", n) for n in names)
    assert [int(n[:4]) for n in names] == list(range(1, len(names) + 1))
    assert sorted(p.name for p in _REPEATABLE_DIR.glob("R*.sql"))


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
    recorded = {r["filename"] for r in await pool.fetch("SELECT filename FROM schema_migrations")}
    assert recorded == {p.name for p in _MIGRATIONS_DIR.glob("*.sql")}


@pytest.mark.asyncio
async def test_repeatable_scripts_seed_grades_and_create_views(pool) -> None:
    await apply_migration(pool)
    assert await pool.fetchval("SELECT is_passing FROM grade_scale WHERE grade = 'F'") is False
    assert await pool.fetchval("SELECT is_passing FROM grade_scale WHERE grade = 'A'") is True
    views = {
        r["viewname"]
        for r in await pool.fetch("SELECT viewname FROM pg_views WHERE schemaname = 'public'")
    }
    assert {"v_transcript", "v_term_gpa", "v_completed_courses"} <= views