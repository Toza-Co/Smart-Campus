"""Comprehensive unit and integration tests for Task 3.8 Re-ranking & Relevance Threshold.

Covers all 15 required test cases:
1. Re-ranking enabled with relevant results.
2. Re-ranking disabled (NoOpReranker bypass preserves original ordering).
3. Top 20 retrieved candidates correctly passed to the re-ranker.
4. Top 5 chunks correctly selected.
5. Correct descending relevance-score ordering.
6. Relevant query above the threshold (status="ok", chunks passed to LLM).
7. Irrelevant query below the threshold (status="not_found", chunks=[], LLM skipped).
8. Empty retrieval results handled gracefully (status="not_found").
9. Out-of-scope questions returning explicit `not_found` without calling the LLM.
10. Missing or malformed relevance scores (None, NaN, Inf, non-numeric, wrong count) raising RerankerScoreError.
11. Model loading and inference failures raising RerankerModelLoadError / RerankerInferenceError -> RetrievalError (never masked as `not_found`).
12. Preservation of chunk content and metadata (chunk_id, source_file, section, language, domain, department, academic_year, chunk_index, page_start, page_end).
13. Existing retrieval filters (domain, department, academic_year) remaining functional.
14. Existing generation pipeline (DefaultChatOrchestrator + PromptBuilder + FakeLLMClient + SSE) remaining functional.
15. Arabic and English query handling (including bilingual `not_found` fallback messages).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, settings
from app.db.chat_repository import InMemoryChatRepository
from app.llm.factory import get_llm_client
from app.llm.fake import FakeLLMClient
from app.main import create_app
from app.prompts.chat_placeholder import (
    FALLBACK_NOT_FOUND_AR,
    FALLBACK_NOT_FOUND_EN,
)
from app.schemas.chat import (
    CitationsEventPayload,
    ErrorEventPayload,
)
from app.services.chat.defaults import (
    DefaultContextRetriever,
    PassthroughRouter,
    PlaceholderPromptBuilder,
    RetrievalError,
    get_chat_repository,
    get_context_retriever,
)
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import (
    ChatTurnInput,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.chat.sse import parse_sse_frames
from app.services.reranker import (
    BGEReranker,
    NoOpReranker,
    OnnxCrossEncoder,
    PyTorchCrossEncoder,
    Reranker,
    RerankerInferenceError,
    RerankerModelLoadError,
    RerankerNotReadyError,
    RerankerScoreError,
    _batch_indices_by_length,
    _tokenize_query_doc_batch,
    build_reranker,
    get_reranker,
    validate_relevance_scores,
)
from app.services.retrieval import (
    RetrievedChunk,
    SearchResultWithTimings,
)


@pytest.fixture(autouse=True)
def _clear_reranker_singleton() -> Iterator[None]:
    """Ensure every test starts and ends with a clean get_reranker() cache."""
    get_reranker.cache_clear()
    yield
    get_reranker.cache_clear()


def _make_chunk(
    index: int,
    *,
    content: str | None = None,
    score: float = 0.5,
    source_file: str = "bylaws_2025_cs.md",
    section: str | None = "Article 11",
    language: str = "en",
    domain: str = "advising",
    department: str | None = "CS",
    academic_year: str | None = "2024-2025",
    page_start: int | None = 10,
    page_end: int | None = 11,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"{source_file}#{index:04d}",
        content=content or f"Candidate chunk {index} content about graduation credits.",
        source_file=source_file,
        section=section,
        score=score,
        language=language,
        domain=domain,
        department=department,
        academic_year=academic_year,
        chunk_index=index,
        page_start=page_start,
        page_end=page_end,
    )


class _MockCrossEncoder:
    """Configurable synchronous CrossEncoder test double."""

    def __init__(
        self,
        scores: Sequence[Any] | None = None,
        *,
        score_fn: Any = None,
        error: Exception | None = None,
    ) -> None:
        self._scores = list(scores) if scores is not None else None
        self._score_fn = score_fn
        self._error = error
        self.calls: list[tuple[list[tuple[str, str]], int]] = []

    def predict(
        self,
        sentences: list[tuple[str, str]] | list[list[str]],
        batch_size: int = 32,
        show_progress_bar: bool = False,
    ) -> Any:
        _ = show_progress_bar
        pairs = [(str(q), str(d)) for q, d in sentences]
        self.calls.append((pairs, batch_size))
        if self._error is not None:
            raise self._error
        if self._score_fn is not None:
            return self._score_fn(pairs)
        if self._scores is not None:
            return list(self._scores)
        return [float(i) for i in range(len(pairs))]


class _FakeRetrievalService:
    """Spy around RetrievalService recording search_with_timings arguments."""

    def __init__(self, chunks: Sequence[RetrievedChunk]) -> None:
        self._chunks = list(chunks)
        self.calls: list[dict[str, Any]] = []

    async def search_with_timings(
        self,
        query: str,
        *,
        domain: str | None = None,
        department: str | None = None,
        academic_year: str | None = None,
        top_k: int | None = None,
        min_score: float | None = None,
        teams_qa_top_k: int = 0,
        teams_qa_min_score: float | None = None,
    ) -> SearchResultWithTimings:
        self.calls.append(
            {
                "query": query,
                "domain": domain,
                "department": department,
                "academic_year": academic_year,
                "top_k": top_k,
                "min_score": min_score,
            }
        )
        filtered = [
            ch
            for ch in self._chunks
            if (domain is None or ch.domain == domain)
            and (department is None or ch.department == department)
            and (academic_year is None or ch.academic_year == academic_year)
        ]
        limit = top_k if top_k is not None else len(filtered)
        return SearchResultWithTimings(
            chunks=filtered[:limit],
            embed_ms=0.25,
            db_ms=0.75,
            total_ms=1.0,
        )

    async def search(
        self,
        query: str,
        *,
        domain: str | None = None,
        department: str | None = None,
        academic_year: str | None = None,
        top_k: int | None = None,
        min_score: float | None = None,
    ) -> list[RetrievedChunk]:
        res = await self.search_with_timings(
            query,
            domain=domain,
            department=department,
            academic_year=academic_year,
            top_k=top_k,
            min_score=min_score,
        )
        return res.chunks


# --------------------------------------------------------------------------- #
# 1, 3, 4, 5: Re-ranking enabled, top-20 passed, top-5 selected, descending order
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_reranking_enabled_top20_to_top5_descending_order() -> None:
    """Verify 20 candidates are passed to BGEReranker, reordered descending, and top 5 selected."""
    # Create 20 candidates where initial vector rank is opposite to cross-encoder relevance
    candidates = [
        _make_chunk(i, score=round(0.95 - i * 0.02, 4)) for i in range(20)
    ]
    # Cross-encoder assigns highest scores to indices 19, 15, 11, 7, 3
    assigned_scores = [-4.0] * 20
    assigned_scores[19] = 6.25
    assigned_scores[15] = 4.80
    assigned_scores[11] = 3.10
    assigned_scores[7] = 1.95
    assigned_scores[3] = 0.45
    assigned_scores[0] = -1.20  # 6th best, should be cut by top_k=5

    mock_encoder = _MockCrossEncoder(scores=assigned_scores)
    reranker = BGEReranker(
        top_k=5,
        threshold=-2.0,
        batch_size=20,
        model_factory=lambda: mock_encoder,
    )

    fake_retrieval = _FakeRetrievalService(candidates)
    cfg_top20 = settings.model_copy(
        update={"RERANKER_CANDIDATE_TOP_K": 20, "RERANKER_THRESHOLD": -2.0}
    )
    context_retriever = DefaultContextRetriever(
        service=fake_retrieval,  # type: ignore[arg-type]
        app_settings=cfg_top20,
        reranker=reranker,
    )

    decision = RoutingDecision(domain="advising", intent="advising", confidence=0.95)
    filters = RetrievalFilters(department="CS", academic_year="2024-2025")

    await reranker.warmup()  # the model loads only during warm-up
    selected = await context_retriever.retrieve(
        "What are the graduation credit requirements?",
        decision,
        filters,
    )

    # 1. Verify RetrievalService was asked for top_k=20 candidates
    assert len(fake_retrieval.calls) == 1
    assert fake_retrieval.calls[0]["top_k"] == 20

    # 2. Verify all 20 pairs were scored by the cross-encoder in one batch
    assert len(mock_encoder.calls) == 1
    scored_pairs, batch_size = mock_encoder.calls[0]
    assert len(scored_pairs) == 20
    assert batch_size == 20

    # 3. Verify top 5 chunks were selected in strict descending relevance-score order
    assert len(selected) == 5
    expected_indices = [19, 15, 11, 7, 3]
    expected_scores = [6.25, 4.80, 3.10, 1.95, 0.45]
    assert [c.chunk_index for c in selected] == expected_indices
    assert [c.score for c in selected] == pytest.approx(expected_scores)
    assert [c.score for c in selected] == sorted(
        [c.score for c in selected], reverse=True
    )

    outcome = context_retriever.last_outcome
    assert outcome is not None
    assert outcome.status == "ok"
    assert outcome.candidate_count == 20
    assert outcome.max_score == pytest.approx(6.25)


# --------------------------------------------------------------------------- #
# 2: Re-ranking disabled (NoOpReranker / RERANKER_ENABLED=False)
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_reranking_disabled_preserves_original_retrieval_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When RERANKER_ENABLED=False, NoOpReranker preserves original retrieval ordering and scores."""
    monkeypatch.setattr(settings, "RERANKER_ENABLED", False)
    monkeypatch.setattr(settings, "CHAT_CONTEXT_CHUNKS", 5)

    candidates = [
        _make_chunk(i, score=round(0.90 - i * 0.05, 4)) for i in range(10)
    ]
    fake_retrieval = _FakeRetrievalService(candidates)

    reranker = build_reranker(app_settings=settings)
    assert isinstance(reranker, NoOpReranker)
    assert isinstance(reranker, Reranker)

    context_retriever = DefaultContextRetriever(
        service=fake_retrieval,  # type: ignore[arg-type]
        app_settings=settings,
        reranker=reranker,
    )
    decision = RoutingDecision(domain="advising", intent="advising", confidence=0.9)
    selected = await context_retriever.retrieve(
        "Graduation requirements",
        decision,
        RetrievalFilters(department="CS", academic_year="2024-2025"),
    )

    assert len(fake_retrieval.calls) == 1
    assert fake_retrieval.calls[0]["top_k"] == 5
    assert len(selected) == 5
    assert [c.chunk_id for c in selected] == [c.chunk_id for c in candidates[:5]]
    assert [c.score for c in selected] == [c.score for c in candidates[:5]]
    assert context_retriever.last_outcome is not None
    assert context_retriever.last_outcome.status == "ok"
    assert context_retriever.last_outcome.threshold is None


# --------------------------------------------------------------------------- #
# 6 & 7: Above threshold vs. Below threshold (`not_found`)
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_threshold_filtering_above_and_below_threshold() -> None:
    """Verify chunks above threshold pass and queries with all chunks below threshold return not_found."""
    candidates = [_make_chunk(i) for i in range(5)]

    # Case A: 2 chunks above threshold (-1.5), 3 below
    reranker_partial = BGEReranker(
        top_k=5,
        threshold=-1.5,
        model_factory=lambda: _MockCrossEncoder(scores=[-4.2, 2.1, -1.5, -3.0, -5.1]),
    )
    await reranker_partial.warmup()
    res_ok = await reranker_partial.rerank("Relevant query", candidates)
    assert res_ok.status == "ok"
    assert not res_ok.is_not_found
    assert len(res_ok.chunks) == 2
    assert [c.chunk_index for c in res_ok.chunks] == [1, 2]
    assert res_ok.scores == pytest.approx([2.1, -1.5])

    # Case B: All chunks below threshold (-1.5) -> explicit not_found
    reranker_below = BGEReranker(
        top_k=5,
        threshold=-1.5,
        model_factory=lambda: _MockCrossEncoder(scores=[-3.8, -2.1, -5.4, -6.0, -4.9]),
    )
    await reranker_below.warmup()
    res_nf = await reranker_below.rerank("Irrelevant query about weather", candidates)
    assert res_nf.status == "not_found"
    assert res_nf.is_not_found
    assert res_nf.chunks == []
    assert res_nf.scores == []
    assert res_nf.max_score == pytest.approx(-2.1)
    assert len(res_nf.all_ranked_chunks) == 5


# --------------------------------------------------------------------------- #
# 8: Empty retrieval results
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_empty_retrieval_results_handled_gracefully() -> None:
    """Empty candidate lists return status='not_found' without invoking CrossEncoder.predict."""
    mock_encoder = _MockCrossEncoder(scores=[])
    bge_reranker = BGEReranker(
        top_k=5,
        threshold=-2.0,
        model_factory=lambda: mock_encoder,
    )
    noop_reranker = NoOpReranker(top_k=5)

    res_bge = await bge_reranker.rerank("Query with no DB matches", [])
    assert res_bge.status == "not_found"
    assert res_bge.chunks == []
    assert res_bge.candidate_count == 0
    assert res_bge.max_score is None
    assert mock_encoder.calls == []

    res_noop = await noop_reranker.rerank("Query with no DB matches", [])
    assert res_noop.status == "not_found"
    assert res_noop.chunks == []
    assert res_noop.candidate_count == 0


# --------------------------------------------------------------------------- #
# 9 & 15: Out-of-scope questions returning `not_found` in Arabic and English
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_out_of_scope_questions_return_not_found_and_skip_llm_bilingual() -> None:
    """Out-of-scope queries scoring below threshold return explicit not_found and never call the LLM."""
    candidates = [_make_chunk(i, score=0.72) for i in range(20)]
    low_scores = [-6.5 - (i * 0.1) for i in range(20)]
    reranker = BGEReranker(
        top_k=5,
        threshold=-2.5,
        model_factory=lambda: _MockCrossEncoder(scores=low_scores),
    )
    await reranker.warmup()
    fake_retrieval = _FakeRetrievalService(candidates)
    cfg_oos = settings.model_copy(
        update={"RERANKER_CANDIDATE_TOP_K": 20, "RERANKER_THRESHOLD": -2.5}
    )
    context_retriever = DefaultContextRetriever(
        service=fake_retrieval,  # type: ignore[arg-type]
        app_settings=cfg_oos,
        reranker=reranker,
    )

    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["HALLUCINATED ANSWER THAT MUST NEVER BE GENERATED"])
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=context_retriever,
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=llm,
        repository=repo,
    )

    # 9a. English out-of-scope query
    session_en = await repo.create_session(domain="advising")
    user_en = await repo.add_message(session_en.id, "user", "Who won the latest World Cup?")
    turn_en = ChatTurnInput(
        session_id=session_en.id,
        user_message_id=user_en.id,
        message="Who won the latest World Cup?",
        hint_domain="advising",
    )
    events_en = [ev async for ev in orchestrator.run(turn_en)]
    assert llm.calls == []
    assert context_retriever.last_outcome is not None
    assert context_retriever.last_outcome.status == "not_found"
    assert context_retriever.last_outcome.to_response_dict() == {
        "status": "not_found",
        "answer": FALLBACK_NOT_FOUND_EN,
        "sources": [],
    }
    assert events_en[0].event == "token" and events_en[0].text == FALLBACK_NOT_FOUND_EN  # type: ignore[union-attr]
    assert events_en[1].event == "citations" and events_en[1].citations == []  # type: ignore[union-attr]
    assert events_en[2].event == "done"

    # 9b. Arabic out-of-scope query
    session_ar = await repo.create_session(domain="advising")
    user_ar = await repo.add_message(session_ar.id, "user", "ما هي حالة الطقس في القاهرة اليوم؟")
    turn_ar = ChatTurnInput(
        session_id=session_ar.id,
        user_message_id=user_ar.id,
        message="ما هي حالة الطقس في القاهرة اليوم؟",
        hint_domain="advising",
    )
    events_ar = [ev async for ev in orchestrator.run(turn_ar)]
    assert llm.calls == []
    assert context_retriever.last_outcome.status == "not_found"
    assert context_retriever.last_outcome.to_response_dict() == {
        "status": "not_found",
        "answer": FALLBACK_NOT_FOUND_AR,
        "sources": [],
    }
    assert events_ar[0].event == "token" and events_ar[0].text == FALLBACK_NOT_FOUND_AR  # type: ignore[union-attr]
    assert events_ar[1].event == "citations" and events_ar[1].citations == []  # type: ignore[union-attr]
    assert events_ar[2].event == "done"


# --------------------------------------------------------------------------- #
# 10: Missing or malformed relevance scores
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_missing_or_malformed_relevance_scores_raise_reranker_score_error() -> None:
    """Missing, wrong-length, NaN, Inf, boolean, or non-numeric scores raise RerankerScoreError."""
    chunks = [_make_chunk(0), _make_chunk(1)]

    for bad_scores in (
        None,
        [1.0],  # wrong length (1 instead of 2)
        [1.0, 2.0, 3.0],  # wrong length (3 instead of 2)
        [1.0, float("nan")],
        [float("inf"), 0.5],
        [float("-inf"), 0.5],
        [1.0, None],
        [1.0, "not-a-float"],
        [True, 0.5],
    ):
        with pytest.raises(RerankerScoreError):
            validate_relevance_scores(bad_scores, 2)

        reranker = BGEReranker(
            top_k=2,
            threshold=-2.0,
            model_factory=lambda b=bad_scores: _MockCrossEncoder(scores=b if isinstance(b, list) else None)
            if b is not None
            else _MockCrossEncoder(score_fn=lambda _: None),
        )
        await reranker.warmup()
        with pytest.raises(RerankerScoreError):
            await reranker.rerank("test query", chunks)


# --------------------------------------------------------------------------- #
# 11: Model loading and inference failures (never treated as `not_found`)
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_model_load_and_inference_failures_surface_as_errors_never_not_found() -> None:
    """Model loading and inference failures raise RerankerError -> RetrievalError (SSE error event)."""
    chunks = [_make_chunk(0), _make_chunk(1)]

    # 11a. Model load failure
    def _failing_loader() -> _MockCrossEncoder:
        raise OSError("HuggingFace weights missing on disk")

    bad_load_reranker = BGEReranker(model_factory=_failing_loader)
    # The load happens only in warm-up, which reports the failure ...
    with pytest.raises(RerankerModelLoadError, match="Failed to load cross-encoder"):
        await bad_load_reranker.warmup()
    assert bad_load_reranker.status == "failed"
    # ... and a request afterwards gets a 503 "not ready", never not_found.
    with pytest.raises(RerankerNotReadyError):
        await bad_load_reranker.rerank("query", chunks)

    # 11b. Model inference failure
    bad_infer_reranker = BGEReranker(
        model_factory=lambda: _MockCrossEncoder(error=RuntimeError("CPU tensor shape mismatch"))
    )
    await bad_infer_reranker.warmup()
    with pytest.raises(RerankerInferenceError, match="Cross-encoder inference failed"):
        await bad_infer_reranker.rerank("query", chunks)

    # 11c. Through DefaultContextRetriever and POST /api/v1/chat -> emits SSE `error` event, NOT `not_found`
    fake_retrieval = _FakeRetrievalService(chunks)
    retriever = DefaultContextRetriever(
        service=fake_retrieval,  # type: ignore[arg-type]
        reranker=bad_infer_reranker,
    )
    with pytest.raises(RetrievalError):
        await retriever.retrieve(
            "Check prerequisites",
            RoutingDecision(domain="advising", intent="advising", confidence=0.9),
            RetrievalFilters(),
        )

    repo = InMemoryChatRepository()
    llm = FakeLLMClient()
    app = create_app()
    app.dependency_overrides[get_chat_repository] = lambda: repo
    app.dependency_overrides[get_llm_client] = lambda: llm
    app.dependency_overrides[get_context_retriever] = lambda: retriever

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/api/v1/chat",
            json={"message": "What are the prerequisites for AIS 201?", "domain": "advising"},
        )

    frames = parse_sse_frames(res.text)
    assert [name for name, _ in frames] == ["error"]
    err_payload = ErrorEventPayload.model_validate(frames[0][1])
    assert err_payload.error.code == "retrieval_error"


# --------------------------------------------------------------------------- #
# 12: Preservation of chunk content and metadata
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_reranker_preserves_all_chunk_content_and_metadata() -> None:
    """Re-ranking updates only the relevance score and preserves every metadata field intact."""
    original = RetrievedChunk(
        chunk_id="bylaws_2025_shared_front.md#0018",
        content="## مادة (10): شروط التسجيل - الحد الأقصى 21 ساعة معتمدة",
        source_file="bylaws_2025_shared_front.md",
        section="مادة (10): شروط التسجيل",
        score=0.6123,
        language="ar",
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        chunk_index=18,
        page_start=9,
        page_end=10,
    )
    reranker = BGEReranker(
        top_k=5,
        threshold=-2.0,
        model_factory=lambda: _MockCrossEncoder(scores=[4.75]),
    )
    await reranker.warmup()
    result = await reranker.rerank("ما هو الحد الأقصى للساعات المسجلة؟", [original])

    assert result.status == "ok"
    assert len(result.chunks) == 1
    reranked = result.chunks[0]

    assert reranked.chunk_id == original.chunk_id
    assert reranked.content == original.content
    assert reranked.source_file == original.source_file
    assert reranked.section == original.section
    assert reranked.language == original.language
    assert reranked.domain == original.domain
    assert reranked.department == original.department
    assert reranked.academic_year == original.academic_year
    assert reranked.chunk_index == original.chunk_index
    assert reranked.page_start == original.page_start
    assert reranked.page_end == original.page_end
    assert reranked.score == pytest.approx(4.75)
    assert result.retrieval_scores == [pytest.approx(0.6123)]


# --------------------------------------------------------------------------- #
# 13 & 14: Existing retrieval filters & generation pipeline remain functional
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_filters_and_generation_pipeline_end_to_end_with_reranker() -> None:
    """Domain, department, and academic_year filters pass to RetrievalService and top-5 feed generation."""
    cs_chunks = [
        _make_chunk(
            i,
            content=f"CS 2024-2025 chunk {i}: COMM401 requires 120 hours of external courses.",
            domain="internships",
            department="CS",
            academic_year="2024-2025",
        )
        for i in range(6)
    ]
    ai_distractor = _make_chunk(
        99,
        content="AI 2023-2024 distractor chunk.",
        domain="advising",
        department="AI",
        academic_year="2023-2024",
    )
    fake_retrieval = _FakeRetrievalService([*cs_chunks, ai_distractor])

    # Cross-encoder ranks chunk 4 highest
    reranker = BGEReranker(
        top_k=5,
        threshold=-1.0,
        model_factory=lambda: _MockCrossEncoder(scores=[0.5, 1.2, -0.5, 2.0, 5.5, -3.0]),
    )
    await reranker.warmup()
    cfg_filters = settings.model_copy(
        update={"RERANKER_CANDIDATE_TOP_K": 20, "RERANKER_THRESHOLD": -1.0}
    )
    retriever = DefaultContextRetriever(
        service=fake_retrieval,  # type: ignore[arg-type]
        app_settings=cfg_filters,
        reranker=reranker,
    )
    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["COMM401 requires 120 hours [1]."])

    app = create_app()
    app.dependency_overrides[get_chat_repository] = lambda: repo
    app.dependency_overrides[get_llm_client] = lambda: llm
    app.dependency_overrides[get_context_retriever] = lambda: retriever

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={
                "message": "How many hours are required for COMM401 external courses?",
                "domain": "internships",
                "department": "CS",
                "academic_year": "2024-2025",
            },
        )

    assert response.status_code == 200
    # Verify filters were forwarded to RetrievalService unchanged
    assert len(fake_retrieval.calls) == 1
    call = fake_retrieval.calls[0]
    assert call["domain"] == "internships"
    assert call["department"] == "CS"
    assert call["academic_year"] == "2024-2025"
    assert call["top_k"] == 20

    frames = parse_sse_frames(response.text)
    assert frames[-2][0] == "citations"
    assert frames[-1][0] == "done"

    citations_payload = CitationsEventPayload.model_validate(frames[-2][1])
    # 5 of the 6 CS chunks scored >= -1.0 (the -3.0 chunk was filtered out by threshold, leaving 5)
    assert len(citations_payload.citations) == 5
    # Top citation is chunk 4 (score 5.5)
    assert citations_payload.citations[0].chunk_id == "bylaws_2025_cs.md#0004"
    assert citations_payload.citations[0].score == pytest.approx(5.5)
    assert len(llm.calls) == 1


# --------------------------------------------------------------------------- #
# 16: Task 3.8 CPU Optimization, Candidate Counts, Multi-Doc, INT8, ONNX,
#     Single-Load Caching, Concurrency & Calibrated Threshold Tests
# --------------------------------------------------------------------------- #
class _TinyTokenizer:
    """Minimal fast tokenizer returning padded token IDs for unit testing PyTorch/ONNX."""

    def __init__(self, *, reject_only_second_if_long_query: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self._reject_only_second = reject_only_second_if_long_query

    def __call__(
        self,
        queries: list[str],
        docs: list[str],
        *,
        padding: bool = True,
        truncation: str = "only_second",
        max_length: int = 32,
        return_tensors: str = "pt",
    ) -> dict[str, Any]:
        import numpy as np
        import torch

        self.calls.append(
            {
                "n": len(queries),
                "truncation": truncation,
                "max_length": max_length,
                "return_tensors": return_tensors,
            }
        )
        if (
            self._reject_only_second
            and truncation == "only_second"
            and any(len(q.split()) >= max_length for q in queries)
        ):
            raise ValueError("Cannot truncate only second when query exceeds max_length")

        seqs: list[list[int]] = []
        for q, d in zip(queries, docs):
            q_toks = [1 + (sum(ord(ch) for ch in w) % 30) for w in q.split()]
            d_toks = [1 + (sum(ord(ch) for ch in w) % 30) for w in d.split()]
            if truncation == "only_second":
                budget = max(1, max_length - len(q_toks))
                combined = (q_toks + d_toks[:budget])[:max_length]
            else:
                combined = (q_toks + d_toks)[:max_length]
            seqs.append(combined or [1])

        pad_len = max(len(s) for s in seqs) if padding else max_length
        ids = [s + [0] * (pad_len - len(s)) for s in seqs]
        mask = [[1] * len(s) + [0] * (pad_len - len(s)) for s in seqs]

        if return_tensors == "np":
            return {
                "input_ids": np.asarray(ids, dtype=np.int64),
                "attention_mask": np.asarray(mask, dtype=np.int64),
            }
        return {
            "input_ids": torch.tensor(ids, dtype=torch.long),
            "attention_mask": torch.tensor(mask, dtype=torch.long),
        }


class _TinySeqClassifier:
    """Tiny real PyTorch nn.Module mimicking AutoModelForSequenceClassification."""

    @staticmethod
    def build() -> Any:
        from types import SimpleNamespace
        import torch
        import torch.nn as nn

        class _Model(nn.Module):
            def __init__(self) -> None:
                super().__init__()
                torch.manual_seed(42)
                self.emb = nn.Embedding(64, 16)
                self.proj = nn.Linear(16, 16)
                self.head = nn.Linear(16, 1)

            def forward(self, input_ids: Any, attention_mask: Any) -> Any:
                h = self.emb(input_ids)
                mask = attention_mask.unsqueeze(-1).float()
                pooled = (h * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1.0)
                logits = self.head(torch.relu(self.proj(pooled)))
                return SimpleNamespace(logits=logits)

        return _Model()


def test_default_optimization_settings_values() -> None:
    """Verify initial candidate count (5), INT8 default, batch size (5), and calibrated threshold (-4.75)."""
    assert Settings.model_fields["RERANKER_ENABLED"].default is False
    assert Settings.model_fields["RERANKER_CANDIDATE_TOP_K"].default == 5
    assert Settings.model_fields["RERANKER_TOP_K"].default == 5
    assert Settings.model_fields["RERANKER_QUANTIZATION"].default == "int8"
    assert Settings.model_fields["RERANKER_BACKEND"].default == "pytorch"
    assert Settings.model_fields["RERANKER_BATCH_SIZE"].default == 5
    assert Settings.model_fields["RERANKER_THRESHOLD"].default == -4.75


def test_pytorch_int8_quantization_and_length_bucketed_batching() -> None:
    """Verify PyTorchCrossEncoder INT8 quantization quantizes Linear layers and batches accurately."""
    tokenizer = _TinyTokenizer()
    fp32_model = _TinySeqClassifier.build()
    int8_model = _TinySeqClassifier.build()

    fp32_enc = PyTorchCrossEncoder(
        "tiny-test",
        max_length=32,
        quantization="none",
        cpu_threads=2,
        model=fp32_model,
        tokenizer=tokenizer,
    )
    int8_enc = PyTorchCrossEncoder(
        "tiny-test",
        max_length=32,
        quantization="int8",
        cpu_threads=2,
        model=int8_model,
        tokenizer=tokenizer,
    )

    assert "quantized" in type(int8_enc._model.proj).__module__
    assert "quantized" in type(int8_enc._model.head).__module__

    pairs = [
        ("graduation credits", "short chunk 138"),
        ("graduation credits", " ".join(["very long passage about university bylaws"] * 12)),
        ("شروط التخرج", "الحد الأدنى للتخرج 138 ساعة معتمدة"),
        ("graduation credits", "medium length academic advising chunk with 132 hours"),
        ("شروط التخرج", "مادة 11 شروط منح درجة البكالوريوس والمعدل التراكمي 2.00"),
    ]

    fp32_single = fp32_enc.predict(pairs, batch_size=len(pairs))
    fp32_batched = fp32_enc.predict(pairs, batch_size=2)
    int8_single = int8_enc.predict(pairs, batch_size=len(pairs))
    int8_batched = int8_enc.predict(pairs, batch_size=2)

    assert len(fp32_batched) == len(pairs)
    assert len(int8_batched) == len(pairs)
    assert fp32_batched == pytest.approx(fp32_single, abs=1e-5)
    assert int8_batched == pytest.approx(int8_single, abs=1e-2)
    assert sorted(range(len(pairs)), key=lambda i: int8_batched[i], reverse=True) == sorted(
        range(len(pairs)), key=lambda i: int8_single[i], reverse=True
    )
    assert int8_single == pytest.approx(fp32_single, abs=0.15)


def test_onnx_cross_encoder_inference_and_batching() -> None:
    """Verify OnnxCrossEncoder filters model inputs, runs length-sorted micro-batching, and extracts logits."""
    import numpy as np

    tokenizer = _TinyTokenizer()

    class _FakeInput:
        def __init__(self, name: str) -> None:
            self.name = name

    class _FakeOrtSession:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def get_inputs(self) -> list[_FakeInput]:
            return [_FakeInput("input_ids"), _FakeInput("attention_mask")]

        def run(self, output_names: Any, feed: dict[str, Any]) -> list[Any]:
            _ = output_names
            assert set(feed.keys()) == {"input_ids", "attention_mask"}
            assert feed["input_ids"].dtype == np.int64
            assert feed["attention_mask"].dtype == np.int64
            self.calls.append({k: v.shape for k, v in feed.items()})
            ids = feed["input_ids"]
            mask = feed["attention_mask"]
            denom = np.maximum(mask.sum(axis=1), 1)
            scores = ((ids * mask).sum(axis=1) / denom) - 10.0
            return [scores[:, None].astype(np.float32)]

    fake_session = _FakeOrtSession()
    onnx_enc = OnnxCrossEncoder(
        "tiny-onnx-test",
        max_length=32,
        quantization="int8",
        cpu_threads=4,
        session=fake_session,
        tokenizer=tokenizer,
    )
    assert onnx_enc.cpu_threads == 4
    assert onnx_enc.quantization == "int8"

    pairs = [
        ("credit hours", "138 credit hours required for graduation in ITCS"),
        ("شروط الحضور", "يجب حضور 75% من المحاضرات"),
        ("internship hours", "COMM401 requires 120 hours of external courses in summer"),
        ("weather", "rain"),
        ("prerequisites", "AIS 201 requires CSC 204 and MATH 202"),
    ]
    scores_full = onnx_enc.predict(pairs, batch_size=len(pairs))
    scores_batched = onnx_enc.predict(pairs, batch_size=2)
    assert len(scores_batched) == len(pairs)
    assert scores_batched == pytest.approx(scores_full, abs=1e-5)
    assert len(fake_session.calls) == 4


def test_query_preserving_truncation_and_length_batching_helpers() -> None:
    """Verify truncation prefers only_second and falls back to longest_first for huge queries."""
    tok = _TinyTokenizer(reject_only_second_if_long_query=True)

    _tokenize_query_doc_batch(
        tok, ["short query"], ["long document text here"], max_length=16, return_tensors="pt"
    )
    assert tok.calls[-1]["truncation"] == "only_second"

    huge_query = " ".join(["word"] * 25)
    _tokenize_query_doc_batch(
        tok, [huge_query], ["short doc"], max_length=16, return_tensors="pt"
    )
    assert tok.calls[-1]["truncation"] == "longest_first"

    pairs = [("q", "a" * 50), ("q", "b" * 5), ("q", "c" * 30), ("q", "d" * 10)]
    batches = _batch_indices_by_length(pairs, batch_size=2)
    assert batches == [[1, 3], [2, 0]]


@pytest.mark.asyncio
async def test_single_model_load_and_concurrent_rerank_safety() -> None:
    """Concurrent warmup() loads once and concurrent rerank() calls produce isolated valid results."""
    load_calls = 0

    def _score_by_query_match(pairs: list[tuple[str, str]]) -> list[float]:
        return [5.0 if q in d else -6.0 for q, d in pairs]

    def _factory() -> _MockCrossEncoder:
        nonlocal load_calls
        load_calls += 1
        return _MockCrossEncoder(score_fn=_score_by_query_match)

    reranker = BGEReranker(top_k=3, threshold=-4.75, batch_size=4, model_factory=_factory)
    await asyncio.gather(*(reranker.warmup() for _ in range(6)))
    assert load_calls == 1
    assert reranker.is_loaded
    assert reranker.status == "ready"

    chunks = [
        _make_chunk(0, content="topic_alpha graduation rule"),
        _make_chunk(1, content="topic_beta internship rule"),
        _make_chunk(2, content="topic_gamma attendance rule"),
        _make_chunk(3, content="unrelated distractor"),
    ]
    queries = ["topic_alpha", "topic_beta", "topic_gamma", "topic_missing"] * 2
    results = await asyncio.gather(*(reranker.rerank(q, chunks) for q in queries))

    assert load_calls == 1
    for q, res in zip(queries, results):
        if q == "topic_missing":
            assert res.status == "not_found"
            assert res.chunks == []
        else:
            assert res.status == "ok"
            assert len(res.chunks) == 1
            assert q in res.chunks[0].content


@pytest.mark.asyncio
@pytest.mark.parametrize("cand_k", [3, 5, 10])
async def test_configurable_candidate_counts_top3_top5_top10(cand_k: int) -> None:
    """Verify RERANKER_CANDIDATE_TOP_K (3, 5, 10) controls candidates retrieved and scored."""
    candidates = [_make_chunk(i, score=round(0.95 - i * 0.02, 4)) for i in range(15)]

    cfg = settings.model_copy(
        update={
            "RERANKER_ENABLED": True,
            "RERANKER_CANDIDATE_TOP_K": cand_k,
            "RERANKER_TOP_K": 5,
            "RERANKER_THRESHOLD": -4.75,
            "RERANKER_BACKEND": "pytorch",
            "RERANKER_QUANTIZATION": "int8",
            "RERANKER_CPU_THREADS": 6,
            "RERANKER_MAX_LENGTH": 512,
        }
    )
    mock_enc = _MockCrossEncoder(scores=[float(i) for i in range(cand_k)])
    reranker = build_reranker(app_settings=cfg, model_factory=lambda: mock_enc)
    assert isinstance(reranker, BGEReranker)
    assert reranker.backend == "pytorch"
    assert reranker.quantization == "int8"
    assert reranker.cpu_threads == 6
    await reranker.warmup()

    fake_retrieval = _FakeRetrievalService(candidates)
    retriever = DefaultContextRetriever(
        service=fake_retrieval,  # type: ignore[arg-type]
        app_settings=cfg,
        reranker=reranker,
    )
    decision = RoutingDecision(domain="advising", intent="advising", confidence=0.9)
    selected = await retriever.retrieve("graduation credits", decision, RetrievalFilters())

    assert fake_retrieval.calls[0]["top_k"] == cand_k
    assert len(mock_enc.calls[0][0]) == cand_k
    assert len(selected) == min(5, cand_k)
    assert [c.chunk_index for c in selected] == list(range(cand_k - 1, cand_k - 1 - min(5, cand_k), -1))


@pytest.mark.asyncio
async def test_multi_document_retrieval_preserved_with_reranking() -> None:
    """Questions requiring evidence across multiple source files return all relevant documents."""
    multi_doc_chunks = [
        _make_chunk(0, source_file="bylaws_2025_shared_front.md", content="General graduation: 138 credits total."),
        _make_chunk(1, source_file="bylaws_2025_cs.md", content="CS Senior Project I requires 87 credits."),
        _make_chunk(2, source_file="internships_guidelines_v10.md", content="6 training credit hours via internships."),
        _make_chunk(3, source_file="bylaws_2025_ai.md", content="Unrelated AI elective table."),
        _make_chunk(4, source_file="bylaws_2025_bmd.md", content="Unrelated BMD anatomy course."),
    ]
    mock_enc = _MockCrossEncoder(scores=[4.2, 2.8, 3.5, -6.4, -7.1])
    reranker = BGEReranker(top_k=5, threshold=-4.75, model_factory=lambda: mock_enc)
    await reranker.warmup()

    result = await reranker.rerank(
        "What are the graduation credits, Senior Project I prerequisite, and training credit rules?",
        multi_doc_chunks,
    )
    assert result.status == "ok"
    assert len(result.chunks) == 3
    assert [c.source_file for c in result.chunks] == [
        "bylaws_2025_shared_front.md",
        "internships_guidelines_v10.md",
        "bylaws_2025_cs.md",
    ]
