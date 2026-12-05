"""Modular cross-encoder re-ranking and relevance threshold service (Task 3.8).

Sits directly after :class:`app.services.retrieval.RetrievalService`:

1. Receives the user query and ~20 candidate chunks retrieved from PostgreSQL + pgvector.
2. Scores all ``(query, chunk.content)`` pairs using a multilingual cross-encoder
   (:class:`BGEReranker` wrapping ``BAAI/bge-reranker-v2-m3``) or preserves the
   original retrieval ordering when disabled (:class:`NoOpReranker`).
3. Sorts candidate chunks by descending relevance score and selects the top-k
   (``RERANKER_TOP_K``, default 5) while preserving all original chunk content
   and metadata.
4. Applies a calibrated relevance threshold (``RERANKER_THRESHOLD``) to decide
   whether sufficient relevant evidence exists (``status="ok"``) or whether an
   explicit ``status="not_found"`` result should be returned so the generation
   LLM is never invoked on irrelevant or unsupported evidence.
5. Distinguishes between ``"ok"``, ``"not_found"``, and model/infrastructure
   errors (:class:`RerankerError`), ensuring failures are never silently masked
   as ``not_found``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import functools
import logging
import math
import time
from typing import Any, Literal, Protocol, runtime_checkable

from app.core.config import Settings, settings
from app.core.errors import AppError
from app.services.embedding_client import _run_in_daemon_thread
from app.services.retrieval import RetrievedChunk

logger = logging.getLogger("smartcampus.retrieval.reranker")

RerankStatus = Literal["ok", "not_found"]
# Load state reported by /health/ready when re-ranking is enabled.
RerankerLoadStatus = Literal["warming_up", "ready", "failed"]


class RerankerNotReadyError(AppError):
    """Raised when a request needs the re-ranker before warm-up has loaded it.

    Mirrors ``EmbedderNotReadyError``: a request never loads or downloads the
    model itself; it gets a 503 until the startup warm-up has finished.
    """

    status_code = 503
    code = "reranker_not_ready"
    message = "The re-ranking model is still loading. Please retry shortly."


class RerankerError(RuntimeError):
    """Base error raised when re-ranker model loading or inference fails."""


class RerankerModelLoadError(RerankerError):
    """Raised when the underlying cross-encoder model cannot be loaded."""


class RerankerInferenceError(RerankerError):
    """Raised when cross-encoder pair scoring fails during inference."""


class RerankerScoreError(RerankerError):
    """Raised when the cross-encoder returns missing, non-numeric, or non-finite scores."""


class CrossEncoderModel(Protocol):
    """Minimal synchronous protocol satisfied by ``sentence_transformers.CrossEncoder``."""

    def predict(
        self,
        sentences: list[tuple[str, str]] | list[list[str]],
        batch_size: int = 32,
        show_progress_bar: bool = False,
    ) -> Any:
        """Score ``(query, passage)`` pairs and return raw relevance scores."""
        ...


@dataclass(frozen=True)
class RerankResult:
    """Structured outcome of re-ranking and relevance threshold evaluation.

    Attributes:
        status: ``"ok"`` when at least one selected chunk meets the relevance
            threshold; ``"not_found"`` when input candidates are empty or no
            chunk meets the threshold.
        chunks: Selected top-k chunks that passed the threshold, ordered by
            descending relevance score. Empty when ``status == "not_found"``.
        all_ranked_chunks: Top-k re-ranked chunks prior to threshold filtering
            (useful for diagnostics and threshold calibration).
        scores: Relevance scores of ``chunks`` in matching descending order.
        retrieval_scores: Original vector similarity scores corresponding to
            ``chunks`` before re-ranking.
        max_score: Highest relevance score among all scored candidates, or
            ``None`` if no candidates were supplied.
        threshold_applied: The numeric relevance threshold evaluated, or
            ``None`` when threshold filtering was bypassed.
        candidate_count: Total number of candidate chunks passed into ``rerank``.
        rerank_ms: Wall-clock time spent in the re-ranking step in milliseconds.
        model_load_ms: One-time model initialization time in milliseconds if
            the model was lazily loaded during this call, else ``0.0``.
    """

    status: RerankStatus
    chunks: list[RetrievedChunk]
    all_ranked_chunks: list[RetrievedChunk]
    scores: list[float]
    retrieval_scores: list[float]
    max_score: float | None = None
    threshold_applied: float | None = None
    candidate_count: int = 0
    rerank_ms: float = 0.0
    model_load_ms: float = 0.0

    @property
    def is_not_found(self) -> bool:
        """Return ``True`` when insufficient relevant evidence was found."""
        return self.status == "not_found"


@runtime_checkable
class Reranker(Protocol):
    """Pluggable asynchronous interface for re-ranking retrieved document chunks."""

    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievedChunk],
        *,
        top_k: int | None = None,
        threshold: float | None = None,
    ) -> RerankResult:
        """Score, reorder, select top-k, and threshold-filter ``chunks`` for ``query``."""
        ...

    async def warmup(self) -> None:
        """Idempotently pre-load underlying model weights (if any)."""
        ...

    async def aclose(self) -> None:
        """Release underlying model resources (if any)."""
        ...


def _validate_top_k(top_k: int) -> int:
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError(f"reranker top_k must be an integer >= 1, got {top_k!r}")
    return top_k


def _validate_threshold(threshold: float | None) -> float | None:
    if threshold is None:
        return None
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ValueError(f"reranker threshold must be a finite number, got {threshold!r}")
    fval = float(threshold)
    if not math.isfinite(fval):
        raise ValueError(f"reranker threshold must be a finite number, got {threshold!r}")
    return fval


def validate_relevance_scores(raw_scores: Any, expected_count: int) -> list[float]:
    """Validate that ``raw_scores`` contains exactly ``expected_count`` finite floats."""
    if raw_scores is None:
        raise RerankerScoreError("reranker model returned None instead of relevance scores")

    try:
        if hasattr(raw_scores, "tolist"):
            score_list = raw_scores.tolist()
        else:
            score_list = list(raw_scores)
    except TypeError as exc:
        raise RerankerScoreError(
            f"reranker model output is not iterable: {type(raw_scores)!r}"
        ) from exc

    if not isinstance(score_list, list):
        score_list = [score_list]

    if len(score_list) != expected_count:
        raise RerankerScoreError(
            f"reranker returned {len(score_list)} scores for {expected_count} chunks"
        )

    validated: list[float] = []
    for idx, item in enumerate(score_list):
        if item is None or isinstance(item, bool):
            raise RerankerScoreError(
                f"reranker score at index {idx} is invalid: {item!r}"
            )
        try:
            fval = float(item)
        except (TypeError, ValueError) as exc:
            raise RerankerScoreError(
                f"reranker score at index {idx} is non-numeric: {item!r}"
            ) from exc
        if not math.isfinite(fval):
            raise RerankerScoreError(
                f"reranker score at index {idx} is non-finite: {item!r}"
            )
        validated.append(fval)
    return validated


def _replace_chunk_score(chunk: RetrievedChunk, new_score: float) -> RetrievedChunk:
    """Return a copy of ``chunk`` with ``score`` updated and all metadata preserved."""
    return chunk.model_copy(update={"score": float(new_score)})


def _load_default_cross_encoder(
    model_name: str,
    max_length: int,
) -> CrossEncoderModel:
    """Lazily import ``sentence_transformers`` and construct a CPU ``CrossEncoder``."""
    from sentence_transformers import CrossEncoder

    # Disable sigmoid activation so raw relevance logits are returned consistently
    # across sentence-transformers versions and calibrated thresholds remain stable.
    try:
        import torch.nn as nn

        return CrossEncoder(
            model_name,
            device="cpu",
            max_length=max_length,
            default_activation_function=nn.Identity(),
        )
    except TypeError:
        # Fallback for sentence-transformers versions with activation_fn signature
        return CrossEncoder(
            model_name,
            device="cpu",
            max_length=max_length,
        )


class BGEReranker:
    """Asynchronous CPU cross-encoder re-ranker backed by ``BAAI/bge-reranker-v2-m3``.

    * Loads the model only in :meth:`warmup` (started in the background by the
      application lifespan), on a daemon thread. :meth:`rerank` never loads or
      downloads it: before warm-up succeeds it raises
      :class:`RerankerNotReadyError` (503).
    * Serializes CPU model loading and batched inference behind an
      :class:`asyncio.Lock` to avoid thread contention and duplicate memory loads.
    * Preserves all original :class:`RetrievedChunk` fields and metadata.
    * Applies the configured relevance threshold and returns ``status="not_found"``
      when no candidate chunk meets the threshold.
    """

    def __init__(
        self,
        *,
        model_name: str | None = None,
        top_k: int | None = None,
        threshold: float | None = None,
        batch_size: int | None = None,
        max_length: int | None = None,
        model_factory: Callable[[], CrossEncoderModel] | None = None,
        app_settings: Settings = settings,
    ) -> None:
        self._settings = app_settings
        self._model_name = (
            model_name if model_name is not None else app_settings.RERANKER_MODEL
        )
        self._default_top_k = _validate_top_k(
            top_k if top_k is not None else app_settings.RERANKER_TOP_K
        )
        self._default_threshold = _validate_threshold(
            threshold if threshold is not None else app_settings.RERANKER_THRESHOLD
        )
        self._batch_size = max(
            1,
            batch_size if batch_size is not None else app_settings.RERANKER_BATCH_SIZE,
        )
        self._max_length = max(
            32,
            max_length if max_length is not None else app_settings.RERANKER_MAX_LENGTH,
        )
        self._model_factory: Callable[[], CrossEncoderModel] = (
            model_factory
            if model_factory is not None
            else lambda: _load_default_cross_encoder(
                self._model_name, self._max_length
            )
        )
        self._model: CrossEncoderModel | None = None
        self._last_load_ms: float = 0.0
        self._status: RerankerLoadStatus = "warming_up"
        self._lock = asyncio.Lock()

    @property
    def model_name(self) -> str:
        """Configured Hugging Face model identifier."""
        return self._model_name

    @property
    def is_loaded(self) -> bool:
        """Whether the cross-encoder model has been initialized in memory."""
        return self._model is not None

    @property
    def status(self) -> RerankerLoadStatus:
        """``warming_up`` until :meth:`warmup` succeeds, then ``ready``; ``failed`` after a load error."""
        return self._status

    @property
    def last_load_ms(self) -> float:
        """Duration in milliseconds of the most recent model load."""
        return self._last_load_ms

    async def warmup(self) -> None:
        """Load the cross-encoder once (the only place the model is ever loaded).

        Sets :attr:`status` to ``failed`` and re-raises on error, so the
        lifespan's retry loop can try again later.
        """
        async with self._lock:
            if self._model is None:
                self._status = "warming_up"
            try:
                await self._ensure_loaded_locked()
            except asyncio.CancelledError:
                raise
            except Exception:
                self._status = "failed"
                raise
            self._status = "ready"

    async def _ensure_loaded_locked(self) -> tuple[CrossEncoderModel, float]:
        """Load the cross-encoder if not already loaded. Caller must hold ``_lock``."""
        if self._model is not None:
            return self._model, 0.0

        t0 = time.perf_counter()
        try:
            # Daemon thread, not the default executor: a load that is still
            # downloading must not block shutdown when the warm-up is cancelled.
            model = await _run_in_daemon_thread(
                self._model_factory, name="reranker-warmup"
            )
        except RerankerError:
            raise
        except Exception as exc:
            raise RerankerModelLoadError(
                f"Failed to load cross-encoder model {self._model_name!r}: {exc}"
            ) from exc

        if model is None:
            raise RerankerModelLoadError(
                f"Model factory for {self._model_name!r} returned None"
            )

        load_ms = (time.perf_counter() - t0) * 1000.0
        self._model = model
        self._last_load_ms = load_ms
        logger.info(
            "BGE reranker initialized: model=%s max_length=%d batch_size=%d load_ms=%.2f",
            self._model_name,
            self._max_length,
            self._batch_size,
            load_ms,
        )
        return self._model, load_ms

    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievedChunk],
        *,
        top_k: int | None = None,
        threshold: float | None = None,
    ) -> RerankResult:
        """Score ``chunks`` against ``query``, sort descending, select top-k, and threshold."""
        t_start = time.perf_counter()
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        cleaned_query = query.strip()

        resolved_top_k = (
            self._default_top_k if top_k is None else _validate_top_k(top_k)
        )
        resolved_threshold = (
            self._default_threshold
            if threshold is None
            else _validate_threshold(threshold)
        )

        candidate_list = list(chunks)
        if not candidate_list:
            elapsed_ms = (time.perf_counter() - t_start) * 1000.0
            return RerankResult(
                status="not_found",
                chunks=[],
                all_ranked_chunks=[],
                scores=[],
                retrieval_scores=[],
                max_score=None,
                threshold_applied=resolved_threshold,
                candidate_count=0,
                rerank_ms=elapsed_ms,
                model_load_ms=0.0,
            )

        pairs: list[tuple[str, str]] = [
            (cleaned_query, chunk.content) for chunk in candidate_list
        ]

        # Never load (or download) the model inside a request.
        if self._model is None:
            raise RerankerNotReadyError()

        async with self._lock:
            model = self._model
            if model is None:  # closed while waiting for the lock
                raise RerankerNotReadyError()
            load_ms = 0.0
            t_infer = time.perf_counter()
            try:
                raw_scores = await asyncio.to_thread(
                    model.predict,
                    pairs,
                    batch_size=self._batch_size,
                    show_progress_bar=False,
                )
            except RerankerError:
                raise
            except Exception as exc:
                raise RerankerInferenceError(
                    f"Cross-encoder inference failed for model {self._model_name!r}: {exc}"
                ) from exc
            infer_ms = (time.perf_counter() - t_infer) * 1000.0

        scores = validate_relevance_scores(raw_scores, len(candidate_list))

        # Pair each candidate with its relevance score and original index for stable tie-breaking
        scored_entries: list[tuple[float, int, RetrievedChunk, float]] = [
            (
                rerank_score,
                idx,
                _replace_chunk_score(chunk, rerank_score),
                float(chunk.score),
            )
            for idx, (chunk, rerank_score) in enumerate(zip(candidate_list, scores))
        ]
        # Sort by descending relevance score; ties broken by original retrieval order
        scored_entries.sort(key=lambda item: (-item[0], item[1]))

        max_score = scored_entries[0][0]
        top_entries = scored_entries[:resolved_top_k]
        all_top_chunks = [entry[2] for entry in top_entries]

        if resolved_threshold is not None:
            passing_entries = [
                entry for entry in top_entries if entry[0] >= resolved_threshold
            ]
        else:
            passing_entries = top_entries

        selected_chunks = [entry[2] for entry in passing_entries]
        selected_scores = [entry[0] for entry in passing_entries]
        selected_retrieval_scores = [entry[3] for entry in passing_entries]
        status: RerankStatus = "ok" if selected_chunks else "not_found"

        logger.info(
            "rerank completed: model=%s candidates=%d top_k=%d threshold=%s "
            "max_score=%.4f kept=%d status=%s infer_ms=%.2f load_ms=%.2f",
            self._model_name,
            len(candidate_list),
            resolved_top_k,
            f"{resolved_threshold:.4f}" if resolved_threshold is not None else "None",
            max_score,
            len(selected_chunks),
            status,
            infer_ms,
            load_ms,
        )

        return RerankResult(
            status=status,
            chunks=selected_chunks,
            all_ranked_chunks=all_top_chunks,
            scores=selected_scores,
            retrieval_scores=selected_retrieval_scores,
            max_score=max_score,
            threshold_applied=resolved_threshold,
            candidate_count=len(candidate_list),
            rerank_ms=infer_ms,
            model_load_ms=load_ms,
        )

    async def aclose(self) -> None:
        """Release the loaded cross-encoder reference."""
        async with self._lock:
            self._model = None
            self._status = "warming_up"


class NoOpReranker:
    """Bypass re-ranker that preserves the original retrieval ordering and scores.

    Used when ``RERANKER_ENABLED=false``.
    """

    def __init__(
        self,
        *,
        top_k: int | None = None,
        app_settings: Settings = settings,
    ) -> None:
        self._default_top_k = _validate_top_k(
            top_k if top_k is not None else app_settings.RERANKER_TOP_K
        )

    @property
    def status(self) -> Literal["disabled"]:
        """The bypass re-ranker has no model; readiness reports it as disabled."""
        return "disabled"

    async def warmup(self) -> None:
        """No-op for the bypass re-ranker."""
        return None

    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievedChunk],
        *,
        top_k: int | None = None,
        threshold: float | None = None,
    ) -> RerankResult:
        """Keep original retrieval ordering, optionally slicing to ``top_k``."""
        t0 = time.perf_counter()
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        _ = threshold  # Threshold filtering is only applied to re-ranked scores unless empty

        resolved_top_k = (
            self._default_top_k if top_k is None else _validate_top_k(top_k)
        )
        candidate_list = list(chunks)
        if not candidate_list:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return RerankResult(
                status="not_found",
                chunks=[],
                all_ranked_chunks=[],
                scores=[],
                retrieval_scores=[],
                max_score=None,
                threshold_applied=None,
                candidate_count=0,
                rerank_ms=elapsed_ms,
                model_load_ms=0.0,
            )

        selected = candidate_list[:resolved_top_k]
        selected_scores = [float(c.score) for c in selected]
        max_score = max(float(c.score) for c in candidate_list)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        return RerankResult(
            status="ok",
            chunks=selected,
            all_ranked_chunks=list(selected),
            scores=selected_scores,
            retrieval_scores=list(selected_scores),
            max_score=max_score,
            threshold_applied=None,
            candidate_count=len(candidate_list),
            rerank_ms=elapsed_ms,
            model_load_ms=0.0,
        )

    async def aclose(self) -> None:
        """No-op for the bypass re-ranker."""
        return None


def build_reranker(
    *,
    app_settings: Settings = settings,
    model_factory: Callable[[], CrossEncoderModel] | None = None,
) -> Reranker:
    """Construct the configured :class:`Reranker` strategy from ``app_settings``."""
    if app_settings.RERANKER_ENABLED:
        return BGEReranker(
            app_settings=app_settings,
            model_factory=model_factory,
        )
    return NoOpReranker(app_settings=app_settings)


@functools.lru_cache(maxsize=1)
def get_reranker() -> Reranker:
    """Return the process-wide singleton :class:`Reranker`."""
    return build_reranker(app_settings=settings)
