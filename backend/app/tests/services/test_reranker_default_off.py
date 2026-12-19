"""Re-ranker off by default, and never loaded or downloaded inside a request.

All tests use fakes: no real cross-encoder is constructed, loaded or downloaded.
"""

from __future__ import annotations

import sys
import threading
import time
import types
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.core.config import Settings, settings
from app.db import session as db_session
from app.db.chat_repository import InMemoryChatRepository
from app.llm.fake import FakeLLMClient
from app.main import create_app
from app.prompts.chat_placeholder import FALLBACK_NOT_FOUND_EN
from app.services import reranker as reranker_module
from app.services.chat.defaults import (
    DefaultContextRetriever,
    PassthroughRouter,
    PlaceholderPromptBuilder,
)
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import ChatTurnInput, RetrievalFilters, RoutingDecision
from app.services.reranker import (
    BGEReranker,
    NoOpReranker,
    RerankerNotReadyError,
    build_reranker,
    get_reranker,
)
from app.services.retrieval import RetrievedChunk, SearchResultWithTimings

READY = "/api/v1/health/ready"
DECISION = RoutingDecision(domain="advising", intent="advising", confidence=0.9)


def _chunk(i: int, score: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"doc.md#{i:04d}",
        content=f"synthetic passage {i}",
        source_file="doc.md",
        section=None,
        score=score,
        language="en",
        domain="advising",
        chunk_index=i,
    )


class _FakeSearch:
    """Applies ``min_score`` and ``top_k`` like :class:`RetrievalService`."""

    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        self.chunks = chunks
        self.calls: list[dict[str, Any]] = []

    async def search_with_timings(
        self, query: str, **kw: Any
    ) -> SearchResultWithTimings:
        self.calls.append(kw)
        min_score = kw.get("min_score")
        rows = [c for c in self.chunks if min_score is None or c.score >= min_score]
        return SearchResultWithTimings(
            chunks=rows[: kw.get("top_k") or 20], embed_ms=1.0, db_ms=1.0, total_ms=2.0
        )


class _FakeCrossEncoder:
    def __init__(self, scores: list[float]) -> None:
        self.scores = scores

    def predict(
        self, pairs: Any, batch_size: int = 32, show_progress_bar: bool = False
    ) -> list[float]:
        return self.scores[: len(pairs)]


class _CountingFactory:
    """Model factory that counts calls and can block on a gate."""

    def __init__(self, scores: list[float], *, blocked: bool = False) -> None:
        self.scores = scores
        self.calls = 0
        self.gate = threading.Event()
        if not blocked:
            self.gate.set()

    def __call__(self) -> _FakeCrossEncoder:
        self.calls += 1
        assert self.gate.wait(timeout=10), "test never released the gate"
        return _FakeCrossEncoder(self.scores)


class _Pool:
    async def acquire(self) -> Any:
        return self

    async def release(self, conn: Any) -> None:
        return None

    async def fetchval(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> int:
        return 1

    async def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _clean_reranker_singleton() -> Iterator[None]:
    get_reranker.cache_clear()
    yield
    get_reranker.cache_clear()


@pytest.fixture
def no_model_allowed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Any attempt to construct the real cross-encoder is recorded and fails."""
    attempts: list[str] = []

    def _forbidden(*args: Any, **kwargs: Any) -> Any:
        attempts.append("loader")
        raise AssertionError("cross-encoder constructed")

    class _ForbiddenCE:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            attempts.append("CrossEncoder")
            raise AssertionError("CrossEncoder constructed")

    monkeypatch.setattr(reranker_module, "_load_default_cross_encoder", _forbidden)
    fake_st = types.ModuleType("sentence_transformers")
    fake_st.CrossEncoder = _ForbiddenCE  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_st)
    return attempts


@pytest.fixture
def fake_pool(monkeypatch: pytest.MonkeyPatch) -> _Pool:
    pool = _Pool()

    async def _create_pool(**kwargs: Any) -> _Pool:
        return pool

    monkeypatch.setattr(db_session.asyncpg, "create_pool", _create_pool)
    return pool


def _wait_for(
    client: TestClient, predicate: Callable[[Any], bool], timeout: float = 5.0
) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        response = client.get(READY)
        if predicate(response):
            return response
        assert time.monotonic() < deadline, f"never matched: {response.json()}"
        time.sleep(0.01)


# --------------------------------------------------------------------------- #
# Default configuration: disabled, model never constructed, readiness unaffected
# --------------------------------------------------------------------------- #
def test_default_configuration_disables_reranker() -> None:
    assert Settings.model_fields["RERANKER_ENABLED"].default is False
    assert Settings.model_fields["RETRIEVAL_DENSE_MIN_SCORE"].default is None
    assert Settings.model_fields["RERANKER_CANDIDATE_TOP_K"].default == 5


def test_default_startup_never_constructs_model_and_readiness_skips_it(
    monkeypatch: pytest.MonkeyPatch, no_model_allowed: list[str], fake_pool: _Pool
) -> None:
    monkeypatch.setattr(
        settings, "RERANKER_ENABLED", Settings.model_fields["RERANKER_ENABLED"].default
    )
    monkeypatch.setattr(app_main, "get_reranker", get_reranker)  # real factory
    application = create_app()

    with TestClient(application) as client:
        ready = client.get(READY)
        assert ready.status_code == 200
        assert "reranker" not in ready.json()["checks"]
        assert isinstance(application.state.reranker, NoOpReranker)
        assert application.state.reranker_warmup_task is None

    assert isinstance(build_reranker(app_settings=settings), NoOpReranker)
    assert no_model_allowed == []


# --------------------------------------------------------------------------- #
# Disabled: dense results with the dense threshold; out-of-scope -> not_found
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_disabled_uses_dense_floor_not_reranker_threshold(
    no_model_allowed: list[str],
) -> None:
    cfg = settings.model_copy(
        update={
            "RERANKER_ENABLED": False,
            "RETRIEVAL_DENSE_MIN_SCORE": 0.5,
            "RERANKER_THRESHOLD": 0.9,  # a logit threshold: must not touch dense scores
            "CHAT_CONTEXT_CHUNKS": 5,
        }
    )
    search = _FakeSearch(
        [_chunk(i, s) for i, s in enumerate([0.8, 0.7, 0.6, 0.45, 0.3])]
    )
    retriever = DefaultContextRetriever(service=search, app_settings=cfg)  # type: ignore[arg-type]

    outcome = await retriever.retrieve_with_outcome(
        "credit hours", DECISION, RetrievalFilters()
    )

    assert search.calls[0]["min_score"] == 0.5
    assert search.calls[0]["top_k"] == 5
    assert outcome.status == "ok"
    assert [c.score for c in outcome.sources] == [0.8, 0.7, 0.6]
    assert outcome.threshold is None  # no re-ranker threshold applied
    assert no_model_allowed == []


@pytest.mark.asyncio
async def test_disabled_default_has_no_dense_floor() -> None:
    cfg = settings.model_copy(
        update={"RERANKER_ENABLED": False, "RETRIEVAL_DENSE_MIN_SCORE": None}
    )
    search = _FakeSearch([_chunk(0, 0.1)])
    retriever = DefaultContextRetriever(service=search, app_settings=cfg)  # type: ignore[arg-type]
    outcome = await retriever.retrieve_with_outcome("q", DECISION, RetrievalFilters())
    assert search.calls[0]["min_score"] is None
    assert outcome.status == "ok"


@pytest.mark.asyncio
async def test_disabled_out_of_scope_returns_explicit_not_found_without_llm(
    no_model_allowed: list[str],
) -> None:
    cfg = settings.model_copy(
        update={"RERANKER_ENABLED": False, "RETRIEVAL_DENSE_MIN_SCORE": 0.5}
    )
    search = _FakeSearch(
        [_chunk(i, 0.2) for i in range(5)]
    )  # all below the dense floor
    retriever = DefaultContextRetriever(service=search, app_settings=cfg)  # type: ignore[arg-type]
    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["MUST NOT BE GENERATED"])
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=retriever,
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=llm,
        repository=repo,
    )
    session = await repo.create_session(domain="advising")
    user = await repo.add_message(session.id, "user", "Who won the World Cup?")
    events = [
        ev
        async for ev in orchestrator.run(
            ChatTurnInput(
                session_id=session.id,
                user_message_id=user.id,
                message="Who won the World Cup?",
                hint_domain="advising",
            )
        )
    ]

    assert llm.calls == []
    assert retriever.last_outcome is not None
    assert retriever.last_outcome.to_response_dict() == {
        "status": "not_found",
        "answer": FALLBACK_NOT_FOUND_EN,
        "sources": [],
    }
    assert [ev.event for ev in events] == ["token", "citations", "done"]
    assert no_model_allowed == []


# --------------------------------------------------------------------------- #
# Enabled with a fake re-ranker: previous behaviour after warm-up
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_enabled_builds_bge_and_reranks_after_warmup() -> None:
    cfg = settings.model_copy(
        update={
            "RERANKER_ENABLED": True,
            "RERANKER_CANDIDATE_TOP_K": 20,
            "RERANKER_THRESHOLD": -1.5,
        }
    )
    scores = [-4.0] * 20
    scores[17], scores[3] = 5.0, 2.0
    factory = _CountingFactory(scores)
    built = build_reranker(app_settings=cfg, model_factory=factory)
    assert isinstance(built, BGEReranker)
    assert built.status == "warming_up"

    await built.warmup()
    assert built.status == "ready"
    search = _FakeSearch([_chunk(i, 0.9 - i * 0.01) for i in range(20)])
    retriever = DefaultContextRetriever(
        service=search,
        app_settings=cfg,
        reranker=built,
    )
    outcome = await retriever.retrieve_with_outcome("q", DECISION, RetrievalFilters())

    assert search.calls[0]["top_k"] == 20
    # The dense floor is never applied when re-ranking.
    assert search.calls[0]["min_score"] is None
    assert [c.chunk_index for c in outcome.sources] == [17, 3]
    assert outcome.threshold == -1.5
    assert factory.calls == 1


# --------------------------------------------------------------------------- #
# Enabled but not warmed up: a request never loads or downloads the model
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_enabled_not_warmed_request_does_not_load() -> None:
    cfg = settings.model_copy(update={"RERANKER_ENABLED": True})
    factory = _CountingFactory([1.0])
    bge = BGEReranker(model_factory=factory, app_settings=cfg)
    retriever = DefaultContextRetriever(
        service=_FakeSearch([_chunk(0, 0.9)]),  # type: ignore[arg-type]
        app_settings=cfg,
        reranker=bge,
    )

    with pytest.raises(RerankerNotReadyError) as excinfo:
        await retriever.retrieve("q", DECISION, RetrievalFilters())
    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "reranker_not_ready"
    assert factory.calls == 0
    assert bge.status == "warming_up"


def test_enabled_app_warms_in_background_and_rejects_early_requests(
    monkeypatch: pytest.MonkeyPatch, fake_pool: _Pool
) -> None:
    monkeypatch.setattr(settings, "RERANKER_ENABLED", True)
    monkeypatch.setattr(settings, "ROUTER_MODE", "passthrough")
    factory = _CountingFactory([1.0], blocked=True)
    bge = BGEReranker(model_factory=factory)
    monkeypatch.setattr(app_main, "get_reranker", lambda: bge)
    application = create_app()
    application.dependency_overrides[get_reranker] = lambda: bge

    try:
        with TestClient(application) as client:
            warming = _wait_for(client, lambda r: factory.calls == 1)
            assert warming.status_code == 503
            assert warming.json()["checks"]["reranker"] == "warming_up"

            for _ in range(3):
                res = client.post(
                    "/api/v1/chat", json={"message": "graduation credit hours"}
                )
                assert res.status_code == 503
                assert res.json()["error"]["code"] == "reranker_not_ready"
            assert factory.calls == 1  # only the warm-up ever loads

            factory.gate.set()
            ready = _wait_for(client, lambda r: r.status_code == 200)
            assert ready.json()["checks"]["reranker"] == "ready"
    finally:
        factory.gate.set()
    assert factory.calls == 1
