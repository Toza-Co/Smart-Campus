"""Asynchronous query embedding client for the RAG retrieval service.

Provides a unified :class:`QueryEmbedder` protocol and two implementations:

* :class:`LocalQueryEmbedder`: wraps the synchronous :class:`BgeM3Embedder`
  from :mod:`app.ingestion.embedder`. Model loading (~2 GB on CPU) and vector
  encoding are offloaded to a worker thread via :func:`asyncio.to_thread` and
  serialized behind an :class:`asyncio.Lock` so the FastAPI event loop is never
  blocked and CPU inference is not thrashing across concurrent requests.
* :class:`FakeQueryEmbedder`: wraps the deterministic :class:`FakeEmbedder`
  from :mod:`app.ingestion.embedder` for offline unit/integration tests and CI.

Both implementations apply :func:`app.ingestion.normalize.normalize_text` before
encoding so query vectors are produced identically to ingested chunk vectors.

Lifespan integration note (Tasks 7.2 / 7.4):
    This module deliberately does not define a FastAPI lifespan. When wiring the
    shared application lifespan, call ``await get_embedder().warmup()`` at
    startup to pre-load ``BAAI/bge-m3`` before serving traffic, and call
    ``await get_embedder().aclose()`` at shutdown. Calling :meth:`embed_query`
    without prior :meth:`warmup` still works (lazy initialization on first
    query), with the first request absorbing the one-time model load latency.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import time
from collections.abc import Callable
from typing import Protocol, runtime_checkable

from app.core.config import settings
from app.ingestion.embedder import BgeM3Embedder, Embedder, FakeEmbedder
from app.ingestion.normalize import normalize_text

logger = logging.getLogger("smartcampus.retrieval.embedder")


@runtime_checkable
class QueryEmbedder(Protocol):
    """Asynchronous interface for embedding a single search query."""

    async def embed_query(self, text: str) -> list[float]:
        """Normalize and embed ``text`` into a vector of ``EMBEDDING_DIM`` floats."""
        ...

    async def warmup(self) -> None:
        """Idempotently load underlying model resources (if any)."""
        ...

    async def aclose(self) -> None:
        """Release underlying model resources (if any)."""
        ...


def prepare_query_text(text: str) -> str:
    """Apply the shared ingestion normalization to ``text`` before embedding.

     ``BAAI/bge-m3`` uses no instruction prefix; queries and document chunks
    must go through identical normalization (`NFKC`, tatweel removal, Arabic
    harakat removal, whitespace collapse).
    """
    normalized = normalize_text(text)
    if not normalized:
        raise ValueError("query must not be empty after normalization")
    return normalized


def validate_embedding_vector(vector: list[float], expected_dim: int) -> list[float]:
    """Validate that ``vector`` has ``expected_dim`` finite floats."""
    if len(vector) != expected_dim:
        raise ValueError(
            f"embedding vector has dimension {len(vector)}, expected {expected_dim}"
        )
    out: list[float] = []
    for idx, value in enumerate(vector):
        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError(
                f"embedding vector contains non-finite value at index {idx}: {value!r}"
            )
        out.append(fval)
    return out


class LocalQueryEmbedder:
    """Async CPU-bound query embedder backed by :class:`BgeM3Embedder`.

    * Lazy-loads ``sentence-transformers`` / ``torch`` only when :meth:`warmup`
      or :meth:`embed_query` is called.
    * Runs both model loading and encoding inside :func:`asyncio.to_thread`.
    * Serializes CPU encoding behind an :class:`asyncio.Lock`.
    """

    def __init__(
        self,
        *,
        embedder_factory: Callable[[], Embedder] | None = None,
        expected_dim: int | None = None,
    ) -> None:
        self._embedder_factory: Callable[[], Embedder] = (
            embedder_factory if embedder_factory is not None else BgeM3Embedder
        )
        self._expected_dim: int = (
            expected_dim if expected_dim is not None else settings.EMBEDDING_DIM
        )
        self._embedder: Embedder | None = None
        self._lock = asyncio.Lock()

    async def warmup(self) -> None:
        """Load the underlying ``BgeM3Embedder`` once on a worker thread."""
        async with self._lock:
            await self._ensure_loaded_locked()

    async def _ensure_loaded_locked(self) -> Embedder:
        """Load the sync embedder if not yet loaded. Caller must hold ``_lock``."""
        if self._embedder is None:
            t0 = time.perf_counter()
            self._embedder = await asyncio.to_thread(self._embedder_factory)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            logger.info(
                "local query embedder initialized: model=%s dim=%d load_ms=%.2f",
                settings.EMBEDDING_MODEL,
                self._expected_dim,
                elapsed_ms,
            )
        return self._embedder

    async def embed_query(self, text: str) -> list[float]:
        """Normalize ``text`` and encode it off the event loop under a lock."""
        normalized = prepare_query_text(text)
        logger.debug("embedding query (local): normalized_text=%r", normalized)

        t0 = time.perf_counter()
        async with self._lock:
            embedder = await self._ensure_loaded_locked()
            vectors = await asyncio.to_thread(embedder.embed, [normalized])
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if len(vectors) != 1:
            raise RuntimeError(
                f"embedder returned {len(vectors)} vectors for 1 query, expected 1"
            )
        validated = validate_embedding_vector(vectors[0], self._expected_dim)
        logger.info(
            "embedded query: backend=local query_chars=%d embed_ms=%.2f",
            len(normalized),
            elapsed_ms,
        )
        return validated

    async def aclose(self) -> None:
        """Release the loaded model reference."""
        async with self._lock:
            self._embedder = None


class FakeQueryEmbedder:
    """Deterministic, hash-based async query embedder for tests and CI."""

    def __init__(self, *, expected_dim: int | None = None) -> None:
        self._expected_dim: int = (
            expected_dim if expected_dim is not None else settings.EMBEDDING_DIM
        )
        self._embedder = FakeEmbedder(dim=self._expected_dim)

    async def warmup(self) -> None:
        """No-op for the fake embedder."""
        return None

    async def embed_query(self, text: str) -> list[float]:
        """Normalize ``text`` and return a deterministic vector."""
        normalized = prepare_query_text(text)
        logger.debug("embedding query (fake): normalized_text=%r", normalized)

        t0 = time.perf_counter()
        vectors = self._embedder.embed([normalized])
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if len(vectors) != 1:
            raise RuntimeError(
                f"fake embedder returned {len(vectors)} vectors for 1 query, expected 1"
            )
        validated = validate_embedding_vector(vectors[0], self._expected_dim)
        logger.info(
            "embedded query: backend=fake query_chars=%d embed_ms=%.2f",
            len(normalized),
            elapsed_ms,
        )
        return validated

    async def aclose(self) -> None:
        """No-op for the fake embedder."""
        return None


@functools.lru_cache(maxsize=1)
def get_embedder() -> QueryEmbedder:
    """Return the process-wide singleton :class:`QueryEmbedder`.

    Selected by ``settings.EMBEDDING_BACKEND`` (``"local"`` or ``"fake"``).
    Tasks 7.2 / 7.4 should call ``await get_embedder().warmup()`` during
    application startup and ``await get_embedder().aclose()`` during shutdown.
    """
    backend = settings.EMBEDDING_BACKEND
    if backend == "local":
        return LocalQueryEmbedder(expected_dim=settings.EMBEDDING_DIM)
    if backend == "fake":
        return FakeQueryEmbedder(expected_dim=settings.EMBEDDING_DIM)
    raise ValueError(
        f"Unsupported EMBEDDING_BACKEND {backend!r}: must be 'local' or 'fake'"
    )
