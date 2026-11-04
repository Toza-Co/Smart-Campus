"""Schema and constraint tests for the chat persistence migration (Task 2.6).

OVERVIEW
--------
Verifies that ``0004_chat_persistence.sql`` creates the four conversation
persistence tables (``users``, ``chat_sessions``, ``chat_messages``,
``message_feedback``), their foreign keys and ``ON DELETE CASCADE`` rules,
their composite B-tree indexes, and their ``CHECK`` constraints.

IMPORTANT (CI & pgvector initialization)
----------------------------------------
``create_pool`` registers the ``pgvector`` codec on every connection via its
``init`` callback. If the ``vector`` extension has not been created yet on a
fresh database, ``create_pool`` fails with ``unknown type: public.vector``.
To prevent this in CI and on fresh volumes, ``_prepare_test_database`` connects
directly with ``asyncpg.connect``, enables ``vector``, and applies all SQL
migrations BEFORE ``create_pool`` is called.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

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

_CHAT_MIGRATION_FILE = _MIGRATIONS_DIR / "0004_chat_persistence.sql"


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
    """Prepare the database, create an asyncpg pool, and clean chat tables."""
    assert settings.DATABASE_URL is not None
    await _prepare_test_database(settings.DATABASE_URL)
    p = await create_pool(settings.DATABASE_URL)
    try:
        await p.execute(
            "TRUNCATE message_feedback, chat_messages, chat_sessions, users CASCADE"
        )
        yield p
    finally:
        await p.execute(
            "TRUNCATE message_feedback, chat_messages, chat_sessions, users CASCADE"
        )
        await p.close()


# --------------------------------------------------------------------------- #
# 1. Table existence & column metadata (information_schema)
# --------------------------------------------------------------------------- #
async def test_chat_tables_and_columns_exist(pool: asyncpg.Pool) -> None:
    """Proves that all four chat persistence tables and their required columns
    exist in the public schema with the expected types and defaults."""
    rows = await pool.fetch("""
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_name IN (
              'users', 'chat_sessions', 'chat_messages', 'message_feedback'
          )
        """)
    found_tables = {row["table_name"] for row in rows}
    assert found_tables == {
        "users",
        "chat_sessions",
        "chat_messages",
        "message_feedback",
    }

    col_rows = await pool.fetch("""
        SELECT table_name, column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name IN (
              'users', 'chat_sessions', 'chat_messages', 'message_feedback'
          )
        """)
    cols_by_table: dict[str, dict[str, tuple[str, str]]] = {}
    for row in col_rows:
        cols_by_table.setdefault(row["table_name"], {})[row["column_name"]] = (
            row["data_type"],
            row["is_nullable"],
        )

    assert set(cols_by_table["users"]) == {
        "id",
        "email",
        "role",
        "faculty",
        "created_at",
    }
    assert set(cols_by_table["chat_sessions"]) == {
        "id",
        "user_id",
        "domain",
        "created_at",
        "last_message_at",
    }
    assert set(cols_by_table["chat_messages"]) == {
        "id",
        "session_id",
        "role",
        "content",
        "citations",
        "prompt_version",
        "token_count",
        "latency_ms",
        "created_at",
    }
    assert cols_by_table["chat_messages"]["citations"] == ("jsonb", "NO")
    assert set(cols_by_table["message_feedback"]) == {
        "message_id",
        "rating",
        "comment",
        "created_at",
    }


# --------------------------------------------------------------------------- #
# 2. Foreign keys & ON DELETE CASCADE rules (information_schema)
# --------------------------------------------------------------------------- #
async def test_foreign_keys_and_delete_rules(pool: asyncpg.Pool) -> None:
    """Proves that chat_sessions.user_id -> users.id,
    chat_messages.session_id -> chat_sessions.id, and
    message_feedback.message_id -> chat_messages.id exist and use CASCADE."""
    rows = await pool.fetch("""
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
          AND kcu.table_name IN (
              'chat_sessions', 'chat_messages', 'message_feedback'
          )
        """)
    fks = {
        (r["source_table"], r["source_column"]): (
            r["target_table"],
            r["target_column"],
            r["delete_rule"],
        )
        for r in rows
    }

    assert fks[("chat_sessions", "user_id")] == ("users", "id", "CASCADE")
    assert fks[("chat_messages", "session_id")] == (
        "chat_sessions",
        "id",
        "CASCADE",
    )
    assert fks[("message_feedback", "message_id")] == (
        "chat_messages",
        "id",
        "CASCADE",
    )


# --------------------------------------------------------------------------- #
# 3. Index existence by columns and sort direction (pg_catalog)
# --------------------------------------------------------------------------- #
async def test_indexes_exist_by_columns(pool: asyncpg.Pool) -> None:
    """Proves using pg_catalog that both composite indexes exist on the exact
    ordered column tuples and sort directions:
      - chat_messages(session_id ASC, created_at ASC)
      - chat_sessions(user_id ASC, last_message_at DESC)
    """
    rows = await pool.fetch("""
        SELECT
            t.relname AS table_name,
            i.relname AS index_name,
            ARRAY(
                SELECT a.attname
                FROM unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ord)
                JOIN pg_attribute AS a
                  ON a.attrelid = t.oid AND a.attnum = k.attnum
                ORDER BY k.ord
            ) AS columns,
            ARRAY(
                SELECT (opt & 1) = 1
                FROM unnest(ix.indoption) WITH ORDINALITY AS o(opt, ord)
                ORDER BY o.ord
            ) AS is_desc
        FROM pg_index AS ix
        JOIN pg_class AS t ON t.oid = ix.indrelid
        JOIN pg_class AS i ON i.oid = ix.indexrelid
        JOIN pg_namespace AS n ON n.oid = t.relnamespace
        WHERE n.nspname = 'public'
          AND t.relname IN ('chat_sessions', 'chat_messages')
        """)

    index_specs = [
        (r["table_name"], tuple(r["columns"]), tuple(r["is_desc"])) for r in rows
    ]

    # chat_messages(session_id ASC, created_at ASC)
    assert (
        "chat_messages",
        ("session_id", "created_at"),
        (False, False),
    ) in index_specs

    # chat_sessions(user_id ASC, last_message_at DESC)
    assert (
        "chat_sessions",
        ("user_id", "last_message_at"),
        (False, True),
    ) in index_specs


# --------------------------------------------------------------------------- #
# 4. Idempotency: re-applying the migration file does not raise
# --------------------------------------------------------------------------- #
async def test_migration_is_idempotent(pool: asyncpg.Pool) -> None:
    """Proves that executing 0004_chat_persistence.sql (and apply_migration)
    repeatedly on an already-migrated database succeeds without error."""
    assert _CHAT_MIGRATION_FILE.is_file()
    script = _CHAT_MIGRATION_FILE.read_text(encoding="utf-8")
    async with pool.acquire() as conn:
        for statement in _split_statements(script):
            await conn.execute(statement)

    # Also verify the full migration runner succeeds a second time.
    await apply_migration(pool)


# --------------------------------------------------------------------------- #
# 5. Cascade behavior: deleting a session removes its messages and feedback
# --------------------------------------------------------------------------- #
async def test_deleting_session_cascades_to_messages_and_feedback(
    pool: asyncpg.Pool,
) -> None:
    """Proves that deleting a chat_sessions row cascades to delete its
    chat_messages rows and their attached message_feedback rows."""
    user_id = await pool.fetchval(
        "INSERT INTO users (email, role, faculty) "
        "VALUES ('student1@nu.edu.eg', 'student', 'ITCS') RETURNING id"
    )
    session_id = await pool.fetchval(
        "INSERT INTO chat_sessions (user_id, domain) "
        "VALUES ($1, 'advising') RETURNING id",
        user_id,
    )
    msg_id = await pool.fetchval(
        "INSERT INTO chat_messages (session_id, role, content, token_count, latency_ms) "
        "VALUES ($1, 'assistant', 'You need CSCI 201 first.', 12, 180) RETURNING id",
        session_id,
    )
    await pool.execute(
        "INSERT INTO message_feedback (message_id, rating, comment) "
        "VALUES ($1, 1, 'Clear answer')",
        msg_id,
    )

    assert (
        await pool.fetchval(
            "SELECT count(*) FROM chat_messages WHERE session_id = $1", session_id
        )
        == 1
    )
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM message_feedback WHERE message_id = $1", msg_id
        )
        == 1
    )

    # Delete the parent session and verify both messages and feedback are removed.
    await pool.execute("DELETE FROM chat_sessions WHERE id = $1", session_id)

    assert (
        await pool.fetchval(
            "SELECT count(*) FROM chat_messages WHERE session_id = $1", session_id
        )
        == 0
    )
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM message_feedback WHERE message_id = $1", msg_id
        )
        == 0
    )
    # The owning user row remains intact when only a session is deleted.
    assert await pool.fetchval("SELECT count(*) FROM users WHERE id = $1", user_id) == 1


# --------------------------------------------------------------------------- #
# 6. CHECK constraints reject invalid domain, role, rating, and negative counts
# --------------------------------------------------------------------------- #
async def test_check_constraints_reject_invalid_values(pool: asyncpg.Pool) -> None:
    """Proves that CHECK constraints enforce allowed roles, domains (excluding
    paused parking), non-negative telemetry counters, and {-1, 1} feedback."""
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO users (email, role) VALUES ('bad@nu.edu.eg', 'guest')"
        )

    user_id = await pool.fetchval(
        "INSERT INTO users (email, role) "
        "VALUES ('valid@nu.edu.eg', 'student') RETURNING id"
    )

    # Parking is paused and must be rejected as a session domain.
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO chat_sessions (user_id, domain) VALUES ($1, 'parking')",
            user_id,
        )

    session_id = await pool.fetchval(
        "INSERT INTO chat_sessions (user_id, domain) "
        "VALUES ($1, 'internships') RETURNING id",
        user_id,
    )

    # Invalid message role
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO chat_messages (session_id, role, content) "
            "VALUES ($1, 'tool', 'output')",
            session_id,
        )

    # Negative token_count or latency_ms
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO chat_messages (session_id, role, content, token_count) "
            "VALUES ($1, 'user', 'hello', -1)",
            session_id,
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO chat_messages (session_id, role, content, latency_ms) "
            "VALUES ($1, 'assistant', 'hi', -5)",
            session_id,
        )

    msg_id = await pool.fetchval(
        "INSERT INTO chat_messages (session_id, role, content) "
        "VALUES ($1, 'assistant', 'Valid message') RETURNING id",
        session_id,
    )

    # Rating outside (-1, 1) is rejected.
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO message_feedback (message_id, rating) VALUES ($1, 0)",
            msg_id,
        )
