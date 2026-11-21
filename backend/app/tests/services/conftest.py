"""Shared fixtures for retrieval service and embedding client tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest
import pytest_asyncio

from app.core.config import settings
from app.ingestion.store import KnowledgeStore, create_pool, migrate_database


@pytest_asyncio.fixture(scope="session")
async def migrated_db() -> None:
    """Idempotent session-scoped fixture applying pgvector + SQL migrations in order."""
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)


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
