"""Liveness / readiness probes and embedder warm-up (Task 1.7).

Every test drives the real lifespan with a controlled fake loader: the
"model load" blocks on a ``threading.Event`` the test owns, and can be told to
fail. Nothing is downloaded and no real model is loaded.
"""

from __future__ import annotations

import asyncio
import functools
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.core.config import settings
from app.db import session as db_session
from app.main import create_app
from app.services.embedding_client import LocalQueryEmbedder, warmup_with_retry

LIVE = "/api/v1/health/live"
READY = "/api/v1/health/ready"
LEGACY = "/api/v1/health"


class _Transaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Conn:
    """Records every SQL statement; answers like an empty database."""

    def __init__(self, fail: BaseException | None = None) -> None:
        self.fail = fail
        self.queries: list[str] = []

    def _run(self, query: str) -> None:
        self.queries.append(query)
        if self.fail is not None:
            raise self.fail

    async def fetchval(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> Any:
        self._run(query)
        return 1

    async def fetchrow(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> Any:
        self._run(query)
        return None

    async def fetch(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> list[Any]:
        self._run(query)
        return []

    async def execute(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> str:
        self._run(query)
        return "OK"

    def transaction(self) -> _Transaction:
        return _Transaction()


class _Acquire:
    """Like asyncpg's ``PoolAcquireContext``: usable with ``await`` and ``async with``."""

    def __init__(self, pool: _Pool) -> None:
        self._pool = pool
        self._conn: _Conn | None = None

    def __await__(self) -> Any:
        return self._pool._acquire().__await__()

    async def __aenter__(self) -> _Conn:
        self._conn = await self._pool._acquire()
        return self._conn

    async def __aexit__(self, *exc: object) -> None:
        if self._conn is not None:
            await self._pool.release(self._conn)


class _Pool:
    def __init__(self) -> None:
        self.acquire_error: BaseException | None = None
        self.conn = _Conn()
        self.closed = False

    def acquire(self) -> _Acquire:
        return _Acquire(self)

    async def _acquire(self) -> _Conn:
        if self.acquire_error is not None:
            raise self.acquire_error
        return self.conn

    async def release(self, conn: _Conn) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


class _StubModel:
    dim = settings.EMBEDDING_DIM

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * self.dim for _ in texts]


class ControlledLoader:
    """Embedder factory whose load the test can block, fail, and count."""

    def __init__(self, *, blocked: bool = False, fail_times: int = 0) -> None:
        self.gate = threading.Event()
        if not blocked:
            self.gate.set()
        self.fail_times = fail_times
        self.calls = 0
        self._lock = threading.Lock()

    def __call__(self) -> _StubModel:
        with self._lock:
            self.calls += 1
            call = self.calls
        if not self.gate.wait(timeout=10):
            raise TimeoutError("test never released the loader")
        if call <= self.fail_times:
            raise OSError("simulated download failure: secret-token-xyz")
        return _StubModel()


@pytest.fixture
def fake_pool(monkeypatch: pytest.MonkeyPatch) -> _Pool:
    fake = _Pool()

    async def _create_pool(**kwargs: Any) -> _Pool:
        return fake

    monkeypatch.setattr(db_session.asyncpg, "create_pool", _create_pool)
    return fake


def _use_loader(monkeypatch: pytest.MonkeyPatch, loader: ControlledLoader) -> None:
    embedder = LocalQueryEmbedder(embedder_factory=loader)
    monkeypatch.setattr(app_main, "get_embedder", lambda: embedder)


def _wait_for(
    client: TestClient,
    path: str,
    predicate: Callable[[Any], bool],
    timeout: float = 5.0,
) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        response = client.get(path)
        if predicate(response):
            return response
        if time.monotonic() > deadline:
            raise AssertionError(f"{path} never matched; last={response.json()}")
        time.sleep(0.01)


@pytest.fixture
def gates() -> Iterator[list[threading.Event]]:
    """Set every gate at teardown so no thread is left waiting on one."""
    events: list[threading.Event] = []
    yield events
    for event in events:
        event.set()


def test_live_200_and_ready_503_while_warmup_blocked(
    monkeypatch: pytest.MonkeyPatch,
    fake_pool: _Pool,
    gates: list[threading.Event],
) -> None:
    loader = ControlledLoader(blocked=True)
    gates.append(loader.gate)
    _use_loader(monkeypatch, loader)

    with TestClient(create_app()) as client:
        live = client.get(LIVE)
        assert live.status_code == 200
        assert live.json()["status"] == "alive"

        ready = client.get(READY)
        assert ready.status_code == 503
        assert ready.json()["status"] == "not_ready"
        assert ready.json()["checks"] == {
            "embedder": "warming_up",
            "database": "ok",
        }
        # Legacy endpoint keeps its database-only behaviour.
        assert client.get(LEGACY).status_code == 200

        loader.gate.set()
        ready = _wait_for(client, READY, lambda r: r.status_code == 200)
        assert ready.json()["checks"]["embedder"] == "ready"
        assert client.get(LIVE).status_code == 200
    assert loader.calls == 1


def test_ready_200_after_warmup_with_working_database(
    monkeypatch: pytest.MonkeyPatch, fake_pool: _Pool
) -> None:
    loader = ControlledLoader()
    _use_loader(monkeypatch, loader)

    with TestClient(create_app()) as client:
        ready = _wait_for(client, READY, lambda r: r.status_code == 200)
        assert ready.json() == {
            "status": "ready",
            "service": settings.SERVICE_NAME,
            "checks": {"embedder": "ready", "database": "ok"},
        }
        assert ready.headers["cache-control"] == "no-store"


def test_database_failure_makes_ready_503_and_live_stays_200(
    monkeypatch: pytest.MonkeyPatch, fake_pool: _Pool
) -> None:
    _use_loader(monkeypatch, ControlledLoader())

    with TestClient(create_app()) as client:
        _wait_for(client, READY, lambda r: r.status_code == 200)

        fake_pool.acquire_error = OSError("connect to postgres://user:pw@db failed")
        ready = client.get(READY)
        assert ready.status_code == 503
        assert ready.json()["checks"] == {
            "embedder": "ready",
            "database": "unavailable",
        }
        assert "postgres://" not in ready.text
        assert client.get(LIVE).status_code == 200

        fake_pool.acquire_error = None
        fake_pool.conn.fail = TimeoutError()
        assert client.get(READY).status_code == 503
        assert client.get(LIVE).status_code == 200


def test_slow_database_is_cut_off_by_short_timeout(
    monkeypatch: pytest.MonkeyPatch, fake_pool: _Pool
) -> None:
    from app.api.v1 import health

    _use_loader(monkeypatch, ControlledLoader())
    monkeypatch.setattr(health, "READY_DB_TIMEOUT_SECONDS", 0.05)

    async def _hang(query: str, timeout: float | None = None) -> int:
        await asyncio.sleep(30)
        return 1

    with TestClient(create_app()) as client:
        _wait_for(client, READY, lambda r: r.status_code == 200)
        monkeypatch.setattr(fake_pool.conn, "fetchval", _hang)
        started = time.monotonic()
        ready = client.get(READY)
        assert ready.status_code == 503
        assert ready.json()["checks"]["database"] == "unavailable"
        assert time.monotonic() - started < 5


def test_failed_warmup_is_retried_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
    fake_pool: _Pool,
    gates: list[threading.Event],
) -> None:
    loader = ControlledLoader(fail_times=1)
    _use_loader(monkeypatch, loader)

    # Hold the backoff sleep until the test has seen the "failed" state.
    retry_gate = threading.Event()
    gates.append(retry_gate)
    delays: list[float] = []

    async def _sleep(delay: float) -> None:
        delays.append(delay)
        await asyncio.to_thread(retry_gate.wait, 10)

    monkeypatch.setattr(
        app_main,
        "warmup_with_retry",
        functools.partial(warmup_with_retry, sleep=_sleep),
    )

    with TestClient(create_app()) as client:
        failed = _wait_for(
            client, READY, lambda r: r.json()["checks"]["embedder"] == "failed"
        )
        assert failed.status_code == 503
        assert "secret-token-xyz" not in failed.text
        assert client.get(LIVE).status_code == 200

        retry_gate.set()
        _wait_for(client, READY, lambda r: r.status_code == 200)
    assert loader.calls == 2
    assert delays == [1.0]


def test_early_embedding_request_gets_503_without_second_load(
    monkeypatch: pytest.MonkeyPatch,
    fake_pool: _Pool,
    gates: list[threading.Event],
) -> None:
    monkeypatch.setattr(settings, "ROUTER_MODE", "passthrough")
    loader = ControlledLoader(blocked=True)
    gates.append(loader.gate)
    _use_loader(monkeypatch, loader)

    with TestClient(create_app()) as client:
        _wait_for(client, READY, lambda r: loader.calls == 1)
        fake_pool.conn.queries.clear()  # keep only SQL from the chat requests
        for _ in range(3):
            response = client.post(
                "/api/v1/chat", json={"message": "What are the graduation rules?"}
            )
            assert response.status_code == 503
            assert response.json() == {
                "error": {
                    "code": "embedder_not_ready",
                    "message": "The embedding model is still loading. "
                    "Please retry shortly.",
                }
            }
        assert loader.calls == 1
        # Rejected before persistence: no chat session (or any other row) written.
        assert not [q for q in fake_pool.conn.queries if "chat_sessions" in q]
        assert fake_pool.conn.queries == []

        loader.gate.set()
        _wait_for(client, READY, lambda r: r.status_code == 200)
    assert loader.calls == 1


def test_shutdown_during_blocked_warmup_is_clean(
    monkeypatch: pytest.MonkeyPatch,
    fake_pool: _Pool,
    gates: list[threading.Event],
) -> None:
    loader = ControlledLoader(blocked=True)
    gates.append(loader.gate)
    _use_loader(monkeypatch, loader)
    application = create_app()

    with TestClient(application) as client:
        _wait_for(client, READY, lambda r: loader.calls == 1)
        task = application.state.embedder_warmup_task
        started = time.monotonic()
    # Leaving the block cancels the task without waiting for the blocked load.
    assert time.monotonic() - started < 5
    assert task.cancelled()
    assert application.state.embedder is None
    assert fake_pool.closed is True
