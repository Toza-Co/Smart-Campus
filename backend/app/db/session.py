"""Shared asyncpg connection pool and the ``get_db`` request dependency.

The pool is created exactly once in the FastAPI lifespan (see ``app.main``) and
stored on ``app.state.db_pool``. Request handlers never create pools; they
borrow a connection through :func:`get_db`, which always returns it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator

import asyncpg
from fastapi import Request

from app.core.config import settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)

# Errors that mean "the database cannot be reached / used right now".
DB_UNAVAILABLE_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    asyncio.TimeoutError,
    asyncpg.PostgresError,
    asyncpg.InterfaceError,
)


class DatabaseUnavailableError(AppError):
    """Raised when the database pool is missing or the database is unreachable."""

    status_code = 503
    code = "service_unavailable"
    message = "Database is unavailable."


def _asyncpg_dsn(dsn: str) -> str:
    """Strip the SQLAlchemy ``+asyncpg`` dialect tag, which asyncpg rejects."""
    return dsn.replace("postgresql+asyncpg://", "postgresql://", 1)


async def create_db_pool() -> Any:
    """Create the single shared pool sized from settings.

    ``DB_POOL_SIZE`` connections are kept open; up to ``DB_MAX_OVERFLOW``
    extra connections may be opened under load.
    """
    if not settings.DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    pool = await asyncpg.create_pool(
        dsn=_asyncpg_dsn(settings.DATABASE_URL),
        min_size=settings.DB_POOL_SIZE,
        max_size=settings.DB_POOL_SIZE + settings.DB_MAX_OVERFLOW,
    )
    logger.info(
        "Database pool created (pool_size=%d, max_overflow=%d)",
        settings.DB_POOL_SIZE,
        settings.DB_MAX_OVERFLOW,
    )
    return pool


async def close_db_pool(pool: Any) -> None:
    """Gracefully close the shared pool."""
    if pool is not None:
        await pool.close()
        logger.info("Database pool closed")


def get_pool(request: Request) -> Any:
    """Return the shared pool from app state (never creates one)."""
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        raise DatabaseUnavailableError()
    return pool


async def get_db(request: Request) -> AsyncIterator[Any]:
    """Yield a pooled connection and always release it back to the pool."""
    pool = get_pool(request)
    try:
        conn = await pool.acquire()
    except DB_UNAVAILABLE_ERRORS as exc:
        raise DatabaseUnavailableError() from exc
    try:
        yield conn
    finally:
        await pool.release(conn)
