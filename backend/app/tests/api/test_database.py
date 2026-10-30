"""Tests for the shared database pool, get_db, and the DB-backed health check."""

from __future__ import annotations

from typing import Any, AsyncIterator

import asyncpg
import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db import session as db_session
from app.db.session import get_db
from app.main import create_app

_SERVICE_UNAVAILABLE = {
    "error": {
        "code": "service_unavailable",
        "message": "Database is unavailable.",
    }
}


class FakeConnection:
    """Minimal stand-in for an asyncpg connection."""

    def __init__(self, fail: BaseException | None = None) -> None:
        self.fail = fail

    async def fetchval(self, query: str, timeout: float | None = None) -> int:
        if self.fail is not None:
            raise self.fail
        return 1


class FakePool:
    """Minimal stand-in for an asyncpg pool that records its usage."""

    def __init__(
        self,
        conn: FakeConnection | None = None,
        acquire_error: BaseException | None = None,
    ) -> None:
        self.conn = conn or FakeConnection()
        self.acquire_error = acquire_error
        self.acquired = 0
        self.released = 0
        self.closed = False

    async def acquire(self) -> FakeConnection:
        if self.acquire_error is not None:
            raise self.acquire_error
        self.acquired += 1
        return self.conn

    async def release(self, conn: FakeConnection) -> None:
        self.released += 1

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_create_pool(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace asyncpg.create_pool so the lifespan builds a FakePool."""
    state: dict[str, Any] = {"calls": [], "pool": FakePool()}

    async def _create_pool(**kwargs: Any) -> FakePool:
        state["calls"].append(kwargs)
        pool: FakePool = state["pool"]
        return pool

    monkeypatch.setattr(db_session.asyncpg, "create_pool", _create_pool)
    return state


def _app_with_pool(pool: FakePool | None) -> FastAPI:
    """Build an app whose state already holds ``pool`` (lifespan not run)."""
    application = create_app()
    application.state.db_pool = pool
    return application


def test_lifespan_creates_one_pool_from_settings_and_closes_it(
    fake_create_pool: dict[str, Any],
) -> None:
    """The pool is created once at startup (sized from settings) and closed."""
    application = create_app()

    with TestClient(application) as client:
        for _ in range(3):
            assert client.get("/api/v1/health").status_code == 200
        pool = fake_create_pool["pool"]
        assert application.state.db_pool is pool

    # Exactly one pool for the whole app lifetime, never one per request.
    assert len(fake_create_pool["calls"]) == 1
    kwargs = fake_create_pool["calls"][0]
    assert kwargs["min_size"] == settings.DB_POOL_SIZE
    assert kwargs["max_size"] == settings.DB_POOL_SIZE + settings.DB_MAX_OVERFLOW
    assert kwargs["dsn"].startswith("postgresql://")
    assert pool.closed is True
    assert application.state.db_pool is None


def test_health_returns_200_when_database_answers() -> None:
    """Health runs SELECT 1 on a pooled connection and releases it."""
    pool = FakePool()
    response = TestClient(_app_with_pool(pool)).get("/api/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
    assert pool.acquired == 1
    assert pool.released == 1


def test_health_returns_503_when_database_unreachable() -> None:
    """Connection refused while acquiring -> 503 with the unified error body."""
    pool = FakePool(acquire_error=ConnectionRefusedError("connection refused"))
    response = TestClient(_app_with_pool(pool)).get("/api/v1/health")

    assert response.status_code == 503
    assert response.json() == _SERVICE_UNAVAILABLE


def test_health_returns_503_when_query_fails() -> None:
    """A failing SELECT 1 -> 503, and the connection is still released."""
    pool = FakePool(conn=FakeConnection(fail=TimeoutError("query timed out")))
    response = TestClient(_app_with_pool(pool)).get("/api/v1/health")

    assert response.status_code == 503
    assert response.json() == _SERVICE_UNAVAILABLE
    assert pool.released == 1


def test_health_returns_503_when_pool_missing() -> None:
    """No pool on app state (startup did not create one) -> 503."""
    response = TestClient(_app_with_pool(None)).get("/api/v1/health")

    assert response.status_code == 503
    assert response.json() == _SERVICE_UNAVAILABLE


@pytest.mark.asyncio
async def test_health_returns_503_with_real_pool_to_unreachable_database() -> None:
    """A real asyncpg pool pointed at a closed port -> 503 (no fakes)."""
    pool = await asyncpg.create_pool(
        dsn="postgresql://user:pass@127.0.0.1:1/nodb",
        min_size=0,
        max_size=1,
        timeout=2,
    )
    application = create_app()
    application.state.db_pool = pool
    try:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            response = await client.get("/api/v1/health")
    finally:
        await pool.close()

    assert response.status_code == 503
    assert response.json() == _SERVICE_UNAVAILABLE


def test_get_db_releases_connection_when_handler_raises() -> None:
    """get_db returns the connection to the pool even if the handler fails."""
    pool = FakePool()
    application = _app_with_pool(pool)

    @application.get("/api/v1/_test/db-boom")
    async def _boom(conn: Any = Depends(get_db)) -> dict[str, str]:
        raise RuntimeError("handler failed")

    client = TestClient(application, raise_server_exceptions=False)
    response = client.get("/api/v1/_test/db-boom")

    assert response.status_code == 500
    assert pool.acquired == 1
    assert pool.released == 1


@pytest.mark.asyncio
async def test_get_db_yields_and_releases_connection() -> None:
    """Driving the dependency directly: acquire on entry, release on close."""
    pool = FakePool()
    application = _app_with_pool(pool)

    class _Req:
        app = application

    gen: AsyncIterator[Any] = get_db(_Req())  # type: ignore[arg-type]
    conn = await gen.__anext__()
    assert conn is pool.conn
    assert pool.released == 0
    await gen.aclose()  # type: ignore[attr-defined]
    assert pool.released == 1
