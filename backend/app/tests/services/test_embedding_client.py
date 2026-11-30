"""Unit tests for the async query embedding client (no real model loaded)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator

import pytest

from app.core.config import settings
from app.services.embedding_client import (
    WARMUP_PROBE_TEXT,
    EmbedderNotReadyError,
    FakeQueryEmbedder,
    LocalQueryEmbedder,
    QueryEmbedder,
    get_embedder,
    prepare_query_text,
    validate_embedding_vector,
    warmup_with_retry,
)


@pytest.fixture(autouse=True)
def _clear_embedder_singleton() -> Iterator[None]:
    """Ensure every test starts and ends with a clean get_embedder() cache."""
    get_embedder.cache_clear()
    yield
    get_embedder.cache_clear()


class _StubSyncEmbedder:
    """Thread-recording synchronous stub satisfying the ingestion Embedder protocol."""

    def __init__(
        self,
        *,
        dim: int,
        vector_override: list[float] | None = None,
        sleep_sec: float = 0.0,
    ) -> None:
        self.dim = dim
        self._vector_override = vector_override
        self._sleep_sec = sleep_sec
        self.init_thread_id: int = threading.get_ident()
        self.embed_thread_ids: list[int] = []
        self.calls: list[list[str]] = []
        self.active_calls: int = 0
        self.max_concurrent_calls: int = 0
        self._counter_lock = threading.Lock()

    def embed(self, texts: list[str]) -> list[list[float]]:
        with self._counter_lock:
            self.active_calls += 1
            if self.active_calls > self.max_concurrent_calls:
                self.max_concurrent_calls = self.active_calls
            self.embed_thread_ids.append(threading.get_ident())
            self.calls.append(list(texts))
        try:
            if self._sleep_sec > 0:
                time.sleep(self._sleep_sec)
            vec = (
                self._vector_override
                if self._vector_override is not None
                else [0.25] * self.dim
            )
            return [list(vec) for _ in texts]
        finally:
            with self._counter_lock:
                self.active_calls -= 1


@pytest.mark.asyncio
async def test_local_embedder_runs_off_event_loop_thread() -> None:
    event_loop_thread = threading.get_ident()
    created: list[_StubSyncEmbedder] = []

    def _factory() -> _StubSyncEmbedder:
        stub = _StubSyncEmbedder(dim=settings.EMBEDDING_DIM)
        created.append(stub)
        return stub

    embedder = LocalQueryEmbedder(embedder_factory=_factory)
    await embedder.warmup()
    vec = await embedder.embed_query("  What are the graduation requirements?  ")

    assert len(vec) == settings.EMBEDDING_DIM
    assert len(created) == 1
    stub = created[0]
    assert stub.init_thread_id != event_loop_thread
    assert len(stub.embed_thread_ids) == 2
    assert event_loop_thread not in stub.embed_thread_ids
    assert stub.calls == [
        [WARMUP_PROBE_TEXT],
        ["What are the graduation requirements?"],
    ]


@pytest.mark.asyncio
async def test_local_embedder_warmup_is_idempotent_and_loads_once() -> None:
    load_count = 0

    def _factory() -> _StubSyncEmbedder:
        nonlocal load_count
        load_count += 1
        return _StubSyncEmbedder(dim=settings.EMBEDDING_DIM)

    embedder = LocalQueryEmbedder(embedder_factory=_factory)
    await embedder.warmup()
    await embedder.warmup()
    await embedder.embed_query("first query")
    await embedder.embed_query("second query")

    assert load_count == 1

    await embedder.aclose()
    await embedder.warmup()
    assert load_count == 2


@pytest.mark.asyncio
async def test_local_embedder_serializes_concurrent_calls() -> None:
    stub_holder: list[_StubSyncEmbedder] = []

    def _factory() -> _StubSyncEmbedder:
        stub = _StubSyncEmbedder(dim=settings.EMBEDDING_DIM, sleep_sec=0.03)
        stub_holder.append(stub)
        return stub

    embedder = LocalQueryEmbedder(embedder_factory=_factory)
    await embedder.warmup()
    results = await asyncio.gather(
        embedder.embed_query("query 1"),
        embedder.embed_query("query 2"),
        embedder.embed_query("query 3"),
        embedder.embed_query("query 4"),
    )

    assert len(results) == 4
    assert len(stub_holder) == 1
    stub = stub_holder[0]
    assert stub.max_concurrent_calls == 1
    assert len(stub.calls) == 5  # warm-up probe + 4 queries


@pytest.mark.asyncio
async def test_local_embedder_rejects_wrong_dimension_vector() -> None:
    def _bad_dim_factory() -> _StubSyncEmbedder:
        return _StubSyncEmbedder(
            dim=settings.EMBEDDING_DIM,
            vector_override=[0.1, 0.2, 0.3],
        )

    embedder = LocalQueryEmbedder(embedder_factory=_bad_dim_factory)
    # The warm-up probe validates the vector, so a bad model never becomes ready.
    with pytest.raises(ValueError, match="dimension"):
        await embedder.warmup()
    assert embedder.status == "failed"
    with pytest.raises(EmbedderNotReadyError):
        await embedder.embed_query("test query")


@pytest.mark.asyncio
async def test_local_embedder_rejects_non_finite_vector() -> None:
    bad_vec = [0.1] * settings.EMBEDDING_DIM
    bad_vec[5] = float("nan")

    embedder = LocalQueryEmbedder(
        embedder_factory=lambda: _StubSyncEmbedder(
            dim=settings.EMBEDDING_DIM, vector_override=bad_vec
        )
    )
    with pytest.raises(ValueError, match="non-finite"):
        await embedder.warmup()
    assert embedder.status == "failed"


def test_validate_embedding_vector_rejects_inf() -> None:
    vec = [0.0] * 4
    vec[2] = float("inf")
    with pytest.raises(ValueError, match="non-finite"):
        validate_embedding_vector(vec, 4)


def test_prepare_query_text_normalizes_arabic_and_rejects_empty() -> None:
    diacritized = "عُلُومُ   الحَاسِبِ ـ الآلِي"
    clean = "علوم الحاسب الآلي"
    assert prepare_query_text(diacritized) == clean

    with pytest.raises(ValueError, match="empty"):
        prepare_query_text("   \u0640\u064b\u064f   ")


def test_get_embedder_singleton_and_backend_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "EMBEDDING_BACKEND", "fake")
    first = get_embedder()
    second = get_embedder()
    assert first is second
    assert isinstance(first, FakeQueryEmbedder)
    assert isinstance(first, QueryEmbedder)

    get_embedder.cache_clear()
    monkeypatch.setattr(settings, "EMBEDDING_BACKEND", "local")
    local_first = get_embedder()
    local_second = get_embedder()
    assert local_first is local_second
    assert isinstance(local_first, LocalQueryEmbedder)


# --------------------------------------------------------------------------- #
# Task 1.7: warm-up state, single-flight load, retry with capped backoff
# --------------------------------------------------------------------------- #
class _GatedFactory:
    """Factory whose load blocks on an event and can fail the first N calls."""

    def __init__(self, *, fail_times: int = 0, blocked: bool = False) -> None:
        self.gate = threading.Event()
        if not blocked:
            self.gate.set()
        self.fail_times = fail_times
        self.calls = 0

    def __call__(self) -> _StubSyncEmbedder:
        self.calls += 1
        call = self.calls
        assert self.gate.wait(timeout=10)
        if call <= self.fail_times:
            raise OSError("simulated load failure")
        return _StubSyncEmbedder(dim=settings.EMBEDDING_DIM)


async def _wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition never became true"
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_embed_query_before_warmup_raises_503_and_never_loads() -> None:
    factory = _GatedFactory()
    embedder = LocalQueryEmbedder(embedder_factory=factory)

    assert embedder.status == "warming_up"
    with pytest.raises(EmbedderNotReadyError) as excinfo:
        await embedder.embed_query("graduation requirements")
    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "embedder_not_ready"
    assert factory.calls == 0


@pytest.mark.asyncio
async def test_early_request_during_load_gets_503_and_does_not_reload() -> None:
    factory = _GatedFactory(blocked=True)
    embedder = LocalQueryEmbedder(embedder_factory=factory)
    try:
        warm = asyncio.create_task(embedder.warmup())
        await _wait_until(lambda: factory.calls == 1)

        for _ in range(3):
            with pytest.raises(EmbedderNotReadyError):
                await embedder.embed_query("early query")
        # A second warm-up caller joins the in-flight load instead of starting one.
        second = asyncio.create_task(embedder.warmup())
        await asyncio.sleep(0.05)
        assert factory.calls == 1
        assert embedder.status == "warming_up"

        factory.gate.set()
        await asyncio.gather(warm, second)
    finally:
        factory.gate.set()

    assert factory.calls == 1
    assert embedder.status == "ready"
    assert len(await embedder.embed_query("after warm-up")) == settings.EMBEDDING_DIM


@pytest.mark.asyncio
async def test_failed_warmup_can_be_retried_and_recover() -> None:
    factory = _GatedFactory(fail_times=2)
    embedder = LocalQueryEmbedder(embedder_factory=factory)
    delays: list[float] = []
    statuses: list[str] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)
        statuses.append(embedder.status)

    await warmup_with_retry(embedder, sleep=_fake_sleep)

    assert factory.calls == 3
    assert delays == [1.0, 2.0]
    assert statuses == ["failed", "failed"]
    assert embedder.status == "ready"


@pytest.mark.asyncio
async def test_warmup_retry_backoff_is_capped_at_60_seconds() -> None:
    factory = _GatedFactory(fail_times=9)
    embedder = LocalQueryEmbedder(embedder_factory=factory)
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    await warmup_with_retry(embedder, sleep=_fake_sleep)

    assert delays == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 60.0]
    assert embedder.status == "ready"


@pytest.mark.asyncio
async def test_cancelled_warmup_discards_late_result() -> None:
    factory = _GatedFactory(blocked=True)
    embedder = LocalQueryEmbedder(embedder_factory=factory)
    task = asyncio.create_task(warmup_with_retry(embedder))
    try:
        await _wait_until(lambda: factory.calls == 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        # The load thread finishes after cancellation; its model must be dropped.
        factory.gate.set()
    await asyncio.sleep(0.1)
    assert embedder.status == "warming_up"
    with pytest.raises(EmbedderNotReadyError):
        await embedder.embed_query("after shutdown")


def test_fake_query_embedder_reports_ready() -> None:
    assert FakeQueryEmbedder().status == "ready"
