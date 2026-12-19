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

Lifespan integration (Task 1.7):
    The application lifespan (:mod:`app.main`) starts
    :func:`warmup_with_retry` as a background task, so the server answers health
    probes while ``BAAI/bge-m3`` loads. :meth:`LocalQueryEmbedder.embed_query`
    never loads the model itself: before warm-up finishes it raises
    :class:`EmbedderNotReadyError` (HTTP 503) instead of starting a second load.
    ``GET /api/v1/health/ready`` reports :attr:`LocalQueryEmbedder.status`.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Literal, Protocol, TypeVar, runtime_checkable

from app.core.config import settings
from app.core.errors import AppError
from app.ingestion.embedder import BgeM3Embedder, Embedder, FakeEmbedder
from app.ingestion.normalize import normalize_text

logger = logging.getLogger("smartcampus.retrieval.embedder")

EmbedderStatus = Literal["warming_up", "ready", "failed"]

# Short synthetic text embedded once after loading, so "ready" means the model
# has produced a valid vector, not just that the weights are in memory.
WARMUP_PROBE_TEXT = "warm-up probe"

# Backoff between failed warm-up attempts: 1s, 2s, 4s, ... capped at 60s.
WARMUP_RETRY_INITIAL_DELAY_SECONDS = 1.0
WARMUP_RETRY_MAX_DELAY_SECONDS = 60.0

_T = TypeVar("_T")


class EmbedderNotReadyError(AppError):
    """Raised when an embedding is requested before the model has finished loading."""

    status_code = 503
    code = "embedder_not_ready"
    message = "The embedding model is still loading. Please retry shortly."


async def _run_in_daemon_thread(func: Callable[[], _T], *, name: str) -> _T:
    """Run ``func`` on a new daemon thread and await its result.

    Unlike :func:`asyncio.to_thread`, the thread is not part of the loop's
    default executor. Cancelling the await (for example at shutdown) cannot stop
    a running thread, but a daemon thread does not keep the process alive and
    the loop does not wait for it in ``shutdown_default_executor``. A result
    that arrives after cancellation, or after the loop has closed, is dropped.
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[_T] = loop.create_future()

    def _deliver(setter: Callable[[], None]) -> None:
        def _apply() -> None:
            if not future.done():
                setter()

        try:
            loop.call_soon_threadsafe(_apply)
        except RuntimeError:  # loop already closed: nobody is waiting any more
            pass

    def _runner() -> None:
        # Bind values with functools.partial, not a lambda: Python deletes the
        # ``except ... as exc`` name when the block ends, before the loop runs
        # the callback, and a lambda would then fail and leave the future open.
        try:
            result = func()
        except BaseException as exc:  # noqa: BLE001 - forwarded to the awaiting task
            _deliver(functools.partial(future.set_exception, exc))
        else:
            _deliver(functools.partial(future.set_result, result))

    threading.Thread(target=_runner, name=name, daemon=True).start()
    return await future


@runtime_checkable
class QueryEmbedder(Protocol):
    """Asynchronous interface for embedding a single search query."""

    @property
    def status(self) -> EmbedderStatus:
        """Load state reported by the readiness probe."""
        ...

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

    * Lazy-loads ``sentence-transformers`` / ``torch`` only in :meth:`warmup`.
    * Loads at most once at a time (single-flight ``_load_lock``) on a daemon
      thread, then embeds :data:`WARMUP_PROBE_TEXT` to prove the model works.
    * :meth:`embed_query` never triggers a load: it raises
      :class:`EmbedderNotReadyError` until warm-up has succeeded.
    * Encoding runs in :func:`asyncio.to_thread`, serialized behind
      ``_encode_lock`` so CPU inference does not thrash across requests.
    * A failed load leaves no partial state, so :meth:`warmup` can be retried.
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
        self._status: EmbedderStatus = "warming_up"
        self._load_lock = asyncio.Lock()
        self._encode_lock = asyncio.Lock()
        self.load_attempts: int = 0

    @property
    def status(self) -> EmbedderStatus:
        """``warming_up`` until loaded, ``ready`` after, ``failed`` after an error."""
        return self._status

    @property
    def is_ready(self) -> bool:
        return self._status == "ready" and self._embedder is not None

    def _load_and_probe(self) -> Embedder:
        """Build the sync embedder and run one probe embedding (worker thread)."""
        embedder = self._embedder_factory()
        vectors = embedder.embed([WARMUP_PROBE_TEXT])
        if len(vectors) != 1:
            raise RuntimeError(
                f"warm-up probe returned {len(vectors)} vectors, expected 1"
            )
        validate_embedding_vector(vectors[0], self._expected_dim)
        return embedder

    async def warmup(self) -> None:
        """Load the model once. Concurrent callers wait for the same load.

        Raises the load error after setting :attr:`status` to ``failed``; a
        later call starts a fresh attempt.
        """
        async with self._load_lock:
            if self._embedder is not None:
                return
            self._status = "warming_up"
            self.load_attempts += 1
            t0 = time.perf_counter()
            try:
                embedder = await _run_in_daemon_thread(
                    self._load_and_probe, name="embedder-warmup"
                )
            except asyncio.CancelledError:
                self._status = "warming_up"
                raise
            except Exception:
                self._status = "failed"
                raise
            self._embedder = embedder
            self._status = "ready"
            logger.info(
                "local query embedder ready: model=%s dim=%d attempt=%d load_ms=%.2f",
                settings.EMBEDDING_MODEL,
                self._expected_dim,
                self.load_attempts,
                (time.perf_counter() - t0) * 1000.0,
            )

    async def embed_query(self, text: str) -> list[float]:
        """Normalize ``text`` and encode it off the event loop under a lock.

        Raises :class:`EmbedderNotReadyError` (503) while the model is loading
        or after a failed load; it never starts a load itself.
        """
        normalized = prepare_query_text(text)
        embedder = self._embedder
        if embedder is None or self._status != "ready":
            raise EmbedderNotReadyError()
        # Length only: the query is user text (chat, Teams bot) and is never logged.
        logger.debug("embedding query (local): chars=%d", len(normalized))

        t0 = time.perf_counter()
        async with self._encode_lock:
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
        """Release the loaded model reference (a new :meth:`warmup` reloads it)."""
        async with self._encode_lock:
            self._embedder = None
            self._status = "warming_up"


class FakeQueryEmbedder:
    """Deterministic, hash-based async query embedder for tests and CI."""

    def __init__(self, *, expected_dim: int | None = None) -> None:
        self._expected_dim: int = (
            expected_dim if expected_dim is not None else settings.EMBEDDING_DIM
        )
        self._embedder = FakeEmbedder(dim=self._expected_dim)

    @property
    def status(self) -> EmbedderStatus:
        """The fake embedder has nothing to load, so it is always ready."""
        return "ready"

    async def warmup(self) -> None:
        """No-op for the fake embedder."""
        return None

    async def embed_query(self, text: str) -> list[float]:
        """Normalize ``text`` and return a deterministic vector."""
        normalized = prepare_query_text(text)
        # Length only: the query is user text (chat, Teams bot) and is never logged.
        logger.debug("embedding query (fake): chars=%d", len(normalized))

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


class Warmable(Protocol):
    """Anything with an async ``warmup()``: the embedder or the re-ranker."""

    async def warmup(self) -> None: ...


async def warmup_with_retry(
    embedder: Warmable,
    *,
    initial_delay: float = WARMUP_RETRY_INITIAL_DELAY_SECONDS,
    max_delay: float = WARMUP_RETRY_MAX_DELAY_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    name: str = "embedder",
) -> None:
    """Call ``embedder.warmup()`` until it succeeds, with capped exponential backoff.

    Runs as the lifespan background task. Each failure is logged (the process
    stays live but not ready) and retried after ``initial_delay``, doubling up
    to ``max_delay`` seconds. Cancellation (shutdown) propagates immediately.
    """
    delay = initial_delay
    attempt = 0
    while True:
        attempt += 1
        try:
            await embedder.warmup()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "%s warm-up attempt %d failed; retrying in %.0fs",
                name,
                attempt,
                delay,
            )
            await sleep(delay)
            delay = min(delay * 2, max_delay)
        else:
            return


@functools.lru_cache(maxsize=1)
def get_embedder() -> QueryEmbedder:
    """Return the process-wide singleton :class:`QueryEmbedder`.

    Selected by ``settings.EMBEDDING_BACKEND`` (``"local"`` or ``"fake"``).
    The application lifespan warms it up in the background and closes it on
    shutdown (see :mod:`app.main`).
    """
    backend = settings.EMBEDDING_BACKEND
    if backend == "local":
        return LocalQueryEmbedder(expected_dim=settings.EMBEDDING_DIM)
    if backend == "fake":
        return FakeQueryEmbedder(expected_dim=settings.EMBEDDING_DIM)
    raise ValueError(
        f"Unsupported EMBEDDING_BACKEND {backend!r}: must be 'local' or 'fake'"
    )
