"""Shared fixtures for retrieval service and embedding client tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio

from app.core.config import settings
from app.ingestion.store import (
    KnowledgeStore,
    _candidate_dsns,
    _split_statements,
    create_pool,
)

_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "scripts" / "migrations"


async def _bootstrap_migrations(dsn: str) -> None:
    """Connect without the pgvector codec, create the extension, and run migrations."""
    last_err: Exception | None = None
    conn: asyncpg.Connection | None = None
    for candidate in _candidate_dsns(dsn):
        try:
            conn = await asyncpg.connect(candidate, timeout=3.0)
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
        for migration_path in sorted(_MIGRATIONS_DIR.glob("*.sql")):
            script = migration_path.read_text(encoding="utf-8")
            for statement in _split_statements(script):
                await conn.execute(statement)
    finally:
        await conn.close()


@pytest_asyncio.fixture(scope="session")
async def migrated_db() -> None:
    """Idempotent session-scoped fixture applying pgvector + SQL migrations in order."""
    assert settings.DATABASE_URL is not None
    await _bootstrap_migrations(settings.DATABASE_URL)


@pytest_asyncio.fixture
async def db_pool(migrated_db: None) -> AsyncIterator[asyncpg.Pool]:
    """Yield a real asyncpg pool with the pgvector codec registered."""
    assert settings.DATABASE_URL is not None
    pool = await create_pool(settings.DATABASE_URL)
    try:
        await pool.execute("TRUNCATE campus_knowledge")
        yield pool
    finally:
        await pool.execute("TRUNCATE campus_knowledge")
        await pool.close()


@pytest.fixture
def store(db_pool: asyncpg.Pool) -> KnowledgeStore:
    """Yield a KnowledgeStore backed by the real pgvector pool."""
    return KnowledgeStore(db_pool)
