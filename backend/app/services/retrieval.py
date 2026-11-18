"""Semantic retrieval service over ``campus_knowledge`` (pgvector + bge-m3).

Embeds user queries with the shared :class:`QueryEmbedder` (applying the exact
same text normalization as the ingestion pipeline) and executes a parameterized
cosine-similarity search against ``campus_knowledge`` in PostgreSQL.

Schema note (Task 3.7 inspection gap):
    The current ``campus_knowledge`` DDL (``0001_campus_knowledge.sql``) does
    not include a ``section`` column or JSONB metadata column. Accordingly,
    :attr:`RetrievedChunk.section` is populated as ``None`` until the Data
    track adds heading/section extraction to the ingestion pipeline and schema.

Wiring note (Task 7.2 / Task 7.4):
    ``RetrievalService`` never creates or owns an ``asyncpg.Pool``. In FastAPI
    endpoints or dependencies, construct it with the shared pool stored on
    ``app.state.pool``::

        service = build_retrieval_service(request.app.state.pool)
        chunks = await service.search(query, domain="advising", top_k=5)
"""

from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass
from typing import Literal

import asyncpg
from pydantic import BaseModel, ConfigDict

from app.core.config import Settings, settings
from app.ingestion.normalize import normalize_text
from app.services.embedding_client import QueryEmbedder, get_embedder

logger = logging.getLogger("smartcampus.retrieval")

DomainName = Literal["advising", "internships"]
_ALLOWED_DOMAINS: frozenset[str] = frozenset({"advising", "internships"})
_VERSION_PART_RE = re.compile(r"\d+")

# Single parameterized cosine-similarity query.
# NOTE: ORDER BY must contain ONLY ``embedding <=> $1::vector ASC`` so that
# PostgreSQL's planner selects ``campus_knowledge_embedding_hnsw_idx``.
_SEARCH_SQL = """
SELECT
    chunk_id,
    content,
    source_file,
    language,
    domain,
    department,
    academic_year,
    chunk_index,
    page_start,
    page_end,
    1.0 - (embedding <=> $1::vector) AS score
FROM campus_knowledge
WHERE ($2::text IS NULL OR domain = $2)
  AND ($3::text IS NULL OR department = $3)
  AND ($4::text IS NULL OR academic_year = $4)
ORDER BY embedding <=> $1::vector ASC
LIMIT $5
"""


class RetrievalValidationError(ValueError):
    """Base error raised when retrieval search arguments fail validation."""


class InvalidQueryError(RetrievalValidationError):
    """Raised when a search query is empty, whitespace-only, or too long."""


class InvalidTopKError(RetrievalValidationError):
    """Raised when ``top_k`` is outside ``[1, RETRIEVAL_MAX_TOP_K]``."""


class InvalidFilterError(RetrievalValidationError):
    """Raised when ``domain`` or ``min_score`` is invalid."""


class RetrievedChunk(BaseModel):
    """A single knowledge chunk returned by :class:`RetrievalService`."""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    content: str
    source_file: str
    section: str | None = None
    score: float
    language: str | None = None
    domain: str | None = None
    department: str | None = None
    academic_year: str | None = None
    chunk_index: int | None = None
    page_start: int | None = None
    page_end: int | None = None


@dataclass(frozen=True)
class SearchResultWithTimings:
    """Retrieval results paired with embedding and database timings in ms."""

    chunks: list[RetrievedChunk]
    embed_ms: float
    db_ms: float
    total_ms: float


def _parse_pgvector_version(raw_version: str | None) -> tuple[int, ...]:
    """Parse a pgvector ``extversion`` string (e.g. ``'0.8.7'``) into ints."""
    if not raw_version:
        return (0, 0, 0)
    parts = [int(match) for match in _VERSION_PART_RE.findall(raw_version)]
    return tuple(parts) if parts else (0, 0, 0)


class RetrievalService:
    """Cosine-similarity retrieval over ``campus_knowledge``."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        embedder: QueryEmbedder,
        app_settings: Settings = settings,
    ) -> None:
        self._pool = pool
        self._embedder = embedder
        self._settings = app_settings
        self._pgvector_version: tuple[int, ...] | None = None
        self._supports_iterative_scan: bool | None = None

    @property
    def pgvector_version(self) -> tuple[int, ...] | None:
        """Cached pgvector extension version tuple once detected."""
        return self._pgvector_version

    @property
    def supports_iterative_scan(self) -> bool | None:
        """Whether the connected pgvector supports ``hnsw.iterative_scan``."""
        return self._supports_iterative_scan

    def _validate_inputs(
        self,
        query: str,
        *,
        domain: str | None,
        top_k: int | None,
        min_score: float | None,
    ) -> tuple[str, int]:
        """Validate search arguments before any embedding or DB call."""
        if not isinstance(query, str):
            raise InvalidQueryError("query must be a string")
        stripped = query.strip()
        if not stripped:
            raise InvalidQueryError("query must not be empty or whitespace-only")
        if len(stripped) > self._settings.RETRIEVAL_MAX_QUERY_CHARS:
            raise InvalidQueryError(
                f"query length {len(stripped)} exceeds maximum allowed "
                f"{self._settings.RETRIEVAL_MAX_QUERY_CHARS} characters"
            )
        if not normalize_text(stripped):
            raise InvalidQueryError("query must contain searchable characters")

        resolved_top_k = self._settings.RETRIEVAL_TOP_K if top_k is None else top_k
        if isinstance(resolved_top_k, bool) or not isinstance(resolved_top_k, int):
            raise InvalidTopKError("top_k must be an integer")
        if resolved_top_k < 1 or resolved_top_k > self._settings.RETRIEVAL_MAX_TOP_K:
            raise InvalidTopKError(
                f"top_k must be between 1 and {self._settings.RETRIEVAL_MAX_TOP_K}, "
                f"got {resolved_top_k}"
            )

        if domain is not None and domain not in _ALLOWED_DOMAINS:
            raise InvalidFilterError(
                f"invalid domain {domain!r}: must be one of {sorted(_ALLOWED_DOMAINS)}"
            )

        if min_score is not None:
            if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
                raise InvalidFilterError("min_score must be a finite number")
            if not math.isfinite(float(min_score)):
                raise InvalidFilterError("min_score must be a finite number")

        return stripped, resolved_top_k

    async def _ensure_pgvector_capabilities(self, conn: asyncpg.Connection) -> bool:
        """Detect and cache the installed pgvector version once."""
        if self._supports_iterative_scan is not None:
            return self._supports_iterative_scan

        raw_version = await conn.fetchval(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        )
        version_tuple = _parse_pgvector_version(
            str(raw_version) if raw_version is not None else None
        )
        self._pgvector_version = version_tuple
        self._supports_iterative_scan = version_tuple >= (0, 8, 0)
        logger.info(
            "detected pgvector extversion=%s iterative_scan_supported=%s",
            raw_version,
            self._supports_iterative_scan,
        )
        return self._supports_iterative_scan

    async def search(
        self,
        query: str,
        *,
        domain: DomainName | None = None,
        department: str | None = None,
        academic_year: str | None = None,
        top_k: int | None = None,
        min_score: float | None = None,
    ) -> list[RetrievedChunk]:
        """Embed ``query`` and return the top-k matching chunks."""
        result = await self.search_with_timings(
            query,
            domain=domain,
            department=department,
            academic_year=academic_year,
            top_k=top_k,
            min_score=min_score,
        )
        return result.chunks

    async def search_with_timings(
        self,
        query: str,
        *,
        domain: DomainName | None = None,
        department: str | None = None,
        academic_year: str | None = None,
        top_k: int | None = None,
        min_score: float | None = None,
    ) -> SearchResultWithTimings:
        """Execute :meth:`search` and return chunks alongside stage timings."""
        total_start = time.perf_counter()
        stripped_query, resolved_top_k = self._validate_inputs(
            query, domain=domain, top_k=top_k, min_score=min_score
        )

        embed_start = time.perf_counter()
        query_vector = await self._embedder.embed_query(stripped_query)
        embed_ms = (time.perf_counter() - embed_start) * 1000.0

        ef_search = int(self._settings.RETRIEVAL_EF_SEARCH)
        if ef_search < 1:
            raise ValueError(f"RETRIEVAL_EF_SEARCH must be >= 1, got {ef_search}")

        db_start = time.perf_counter()
        async with self._pool.acquire() as conn:
            supports_iterative = await self._ensure_pgvector_capabilities(conn)
            async with conn.transaction():
                await conn.execute(f"SET LOCAL hnsw.ef_search = {ef_search}")
                if supports_iterative:
                    await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
                rows = await conn.fetch(
                    _SEARCH_SQL,
                    query_vector,
                    domain,
                    department,
                    academic_year,
                    resolved_top_k,
                )
        db_ms = (time.perf_counter() - db_start) * 1000.0

        chunks: list[RetrievedChunk] = []
        for row in rows:
            raw_score = float(row["score"])
            # Clamp tiny floating-point drift outside [-1.0, 1.0].
            score = max(-1.0, min(1.0, raw_score))
            if min_score is not None and score < float(min_score):
                continue
            chunks.append(
                RetrievedChunk(
                    chunk_id=row["chunk_id"],
                    content=row["content"],
                    source_file=row["source_file"],
                    section=None,
                    score=score,
                    language=row["language"],
                    domain=row["domain"],
                    department=row["department"],
                    academic_year=row["academic_year"],
                    chunk_index=row["chunk_index"],
                    page_start=row["page_start"],
                    page_end=row["page_end"],
                )
            )

        # Ensure strict descending score order (especially after HNSW relaxed_order).
        chunks.sort(key=lambda c: c.score, reverse=True)
        total_ms = (time.perf_counter() - total_start) * 1000.0

        logger.info(
            "retrieval search completed: query_chars=%d domain=%s department=%s "
            "academic_year=%s top_k=%d returned=%d embed_ms=%.2f "
            "db_ms=%.2f total_ms=%.2f",
            len(stripped_query),
            domain,
            department,
            academic_year,
            resolved_top_k,
            len(chunks),
            embed_ms,
            db_ms,
            total_ms,
        )
        return SearchResultWithTimings(
            chunks=chunks,
            embed_ms=embed_ms,
            db_ms=db_ms,
            total_ms=total_ms,
        )


def build_retrieval_service(
    pool: asyncpg.Pool,
    *,
    embedder: QueryEmbedder | None = None,
    app_settings: Settings | None = None,
) -> RetrievalService:
    """Convenience factory wiring ``pool`` with the process singleton embedder."""
    return RetrievalService(
        pool=pool,
        embedder=embedder if embedder is not None else get_embedder(),
        app_settings=app_settings if app_settings is not None else settings,
    )
