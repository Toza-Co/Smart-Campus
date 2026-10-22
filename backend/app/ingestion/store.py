"""Persistence for the ingestion pipeline (asyncpg + pgvector).

Provides the ``campus_knowledge`` upsert/prune logic, the helper that applies
the idempotent DDL migration, and the stable ``chunk_id`` / ``content_hash``
identity functions shared by the CLI and the tests.

Vectors are written using the ``pgvector`` Python package's asyncpg codec, which
is registered on every pooled connection (see :func:`create_pool`).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
from pgvector.asyncpg import register_vector

from app.core.config import settings
from app.ingestion.embedder import assert_embedding_dim

_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "scripts" / "migrations"
_MIGRATION_FILE = _MIGRATIONS_DIR / "0001_campus_knowledge.sql"

_TABLE = "campus_knowledge"
_COLUMNS = (
    "chunk_id",
    "domain",
    "department",
    "academic_year",
    "source_file",
    "chunk_index",
    "content",
    "content_hash",
    "language",
    "token_count",
    "embedding",
)
_COLUMN_NAMES = ", ".join(_COLUMNS)
_PLACEHOLDERS = ", ".join(f"${i}" for i in range(1, len(_COLUMNS) + 1))

_UPSERT_SQL = f"""
INSERT INTO {_TABLE} ({_COLUMN_NAMES})
VALUES ({_PLACEHOLDERS})
ON CONFLICT (chunk_id) DO UPDATE SET
    domain = EXCLUDED.domain,
    department = EXCLUDED.department,
    academic_year = EXCLUDED.academic_year,
    source_file = EXCLUDED.source_file,
    chunk_index = EXCLUDED.chunk_index,
    content = EXCLUDED.content,
    content_hash = EXCLUDED.content_hash,
    language = EXCLUDED.language,
    token_count = EXCLUDED.token_count,
    embedding = EXCLUDED.embedding,
    updated_at = now()
"""

# Metadata-only update for unchanged chunks (no re-embedding).
_UPDATE_METADATA_SQL = f"""
UPDATE {_TABLE} SET
    domain = $2,
    department = $3,
    academic_year = $4,
    source_file = $5,
    chunk_index = $6,
    language = $7,
    token_count = $8,
    updated_at = now()
WHERE chunk_id = $1
"""

_PRUNE_SQL = f"""
DELETE FROM {_TABLE}
WHERE source_file = $1 AND chunk_index >= $2
RETURNING chunk_id
"""

_LOAD_HASHES_SQL = f"""
SELECT chunk_id, content_hash FROM {_TABLE} WHERE source_file = $1
"""


def chunk_id(source_file: str, chunk_index: int) -> str:
    """Stable, positional chunk identifier: ``<source_file>#<index:04d>``."""
    return f"{source_file}#{chunk_index:04d}"


def content_hash(content: str) -> str:
    """Return the hex SHA-256 digest of a chunk's ``content``."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@dataclass
class ChunkRecord:
    """A fully-built chunk row. ``embedding`` is ``None`` for unchanged chunks
    (their existing vector is left in place and only metadata is refreshed)."""

    chunk_id: str
    domain: str
    department: str | None
    academic_year: str | None
    source_file: str
    chunk_index: int
    content: str
    content_hash: str
    language: str
    token_count: int
    embedding: list[float] | None


@dataclass(frozen=True)
class UpsertResult:
    """Outcome of upserting a single source file."""

    embedded: int
    unchanged: int
    pruned: int


def _record_row(record: ChunkRecord) -> tuple[Any, ...]:
    return (
        record.chunk_id,
        record.domain,
        record.department,
        record.academic_year,
        record.source_file,
        record.chunk_index,
        record.content,
        record.content_hash,
        record.language,
        record.token_count,
        record.embedding,
    )


def _metadata_row(record: ChunkRecord) -> tuple[Any, ...]:
    return (
        record.chunk_id,
        record.domain,
        record.department,
        record.academic_year,
        record.source_file,
        record.chunk_index,
        record.language,
        record.token_count,
    )


def _split_statements(sql: str) -> list[str]:
    """Split a SQL script on top-level ``;`` boundaries (our DDL has no ``;``
    inside literals or comments)."""
    statements: list[str] = []
    for raw in sql.split(";"):
        statement = raw.strip()
        if statement:
            statements.append(statement)
    return statements


def normalize_dsn(dsn: str) -> str:
    """Normalize a database DSN for asyncpg by removing SQLAlchemy dialect tags."""
    if dsn.startswith("postgresql+asyncpg://"):
        return "postgresql://" + dsn[len("postgresql+asyncpg://") :]
    if dsn.startswith("postgres+asyncpg://"):
        return "postgres://" + dsn[len("postgres+asyncpg://") :]
    return dsn


def _candidate_dsns(dsn: str) -> list[str]:
    """Generate candidate DSNs for resilient local and containerized execution."""
    cleaned = normalize_dsn(dsn)
    candidates = [cleaned]
    if "@postgres:" in cleaned:
        candidates.append(cleaned.replace("@postgres:", "@localhost:"))
    if "@postgres/" in cleaned:
        candidates.append(cleaned.replace("@postgres/", "@localhost/"))
    if "@localhost:5432/" in cleaned:
        candidates.append(cleaned.replace("@localhost:5432/", "@localhost:5433/"))
    elif "@postgres:5432/" in cleaned:
        candidates.append(cleaned.replace("@postgres:5432/", "@localhost:5433/"))

    seen: set[str] = set()
    result: list[str] = []
    for cand in candidates:
        if cand not in seen:
            seen.add(cand)
            result.append(cand)
    return result


async def create_pool(dsn: str) -> asyncpg.Pool:
    """Create an asyncpg pool with the pgvector codec registered per-connection.

    Supports SQLAlchemy DSN schemes (e.g. ``postgresql+asyncpg://``) by
    normalizing them, and attempts local fallbacks if the container hostname
    or port is unreachable.
    """

    async def _init(conn: asyncpg.Connection) -> None:
        try:
            await register_vector(conn)
        except ValueError as err:
            if "vector" in str(err):
                raise RuntimeError(
                    "pgvector extension is not installed; apply the migrations first"
                ) from err
            raise

    candidates = _candidate_dsns(dsn)
    last_err: Exception | None = None
    for cand in candidates:
        try:
            pool = await asyncpg.create_pool(
                cand, init=_init, min_size=1, max_size=5, timeout=3.0
            )
            if pool is not None:
                return pool
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as err:
            last_err = err
            continue

    if last_err is not None:
        raise last_err
    raise RuntimeError(f"Could not connect to any candidate DSN for {dsn}")


async def apply_migration(pool: asyncpg.Pool) -> None:
    """Run the idempotent ``campus_knowledge`` migration (safe to run twice)."""
    script = _MIGRATION_FILE.read_text(encoding="utf-8")
    async with pool.acquire() as conn:
        for statement in _split_statements(script):
            await conn.execute(statement)


class KnowledgeStore:
    """Upserts chunk rows into ``campus_knowledge`` via an asyncpg pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def load_existing_hashes(self, source_file: str) -> dict[str, str]:
        """Return ``{chunk_id: content_hash}`` currently stored for a file."""
        rows = await self._pool.fetch(_LOAD_HASHES_SQL, source_file)
        return {row["chunk_id"]: row["content_hash"] for row in rows}

    async def upsert_file(
        self,
        records: list[ChunkRecord],
        *,
        source_file: str,
        prune: bool,
        new_chunk_count: int,
    ) -> UpsertResult:
        """Upsert all ``records`` for one source file in a single transaction.

        Chunks with an ``embedding`` are inserted/updated (including their
        vector). Chunks with ``embedding is None`` are considered unchanged and
        only their metadata is refreshed. When ``prune`` is true, any existing
        rows with ``chunk_index >= new_chunk_count`` are deleted (so shrinking a
        document leaves no stale chunks).
        """
        embedded: list[tuple[Any, ...]] = []
        unchanged: list[tuple[Any, ...]] = []
        for record in records:
            if record.embedding is not None:
                assert_embedding_dim(record.embedding, settings.EMBEDDING_DIM)
                embedded.append(_record_row(record))
            else:
                unchanged.append(_metadata_row(record))

        pruned = 0
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                if embedded:
                    await conn.executemany(_UPSERT_SQL, embedded)
                if unchanged:
                    await conn.executemany(_UPDATE_METADATA_SQL, unchanged)
                if prune:
                    rows = await conn.fetch(_PRUNE_SQL, source_file, new_chunk_count)
                    pruned = len(rows)

        return UpsertResult(
            embedded=len(embedded),
            unchanged=len(unchanged),
            pruned=pruned,
        )
