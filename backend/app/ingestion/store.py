"""Persistence for the ingestion pipeline (asyncpg + pgvector).

Provides the ``campus_knowledge`` upsert/prune logic, the migration runner
(:func:`apply_migration`), and the stable ``chunk_id`` / ``content_hash``
identity functions shared by the CLI and the tests.

MIGRATIONS
----------
``scripts/migrations/NNNN_name.sql``  versioned. Each file runs exactly once, in
    name order, inside a transaction, and is recorded in ``schema_migrations``
    with a checksum. Editing an applied file, or adding a file that sorts before
    an applied one, raises :class:`MigrationError`. Change a table with a NEW file.
``scripts/repeatable/RNNN_name.sql``  repeatable (views, seed data). Re-run on
    every start, so they must be safe to run again.

Use :func:`migrate_database` (plain connection) before :func:`create_pool`, because
the pool's pgvector codec needs the extension that migration 0001 installs.

A migration runs as one multi-statement script, so semicolons in comments are fine.

Vectors are written using the ``pgvector`` Python package's asyncpg codec, which
is registered on every pooled connection (see :func:`create_pool`).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
from pgvector.asyncpg import register_vector

from app.core.config import settings
from app.ingestion.embedder import assert_embedding_dim

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
_MIGRATIONS_DIR = _SCRIPTS_DIR / "migrations"
_REPEATABLE_DIR = _SCRIPTS_DIR / "repeatable"

_MIGRATION_NAME_RE = re.compile(r"^\d{4}_[a-z0-9_]+\.sql$")
# Arbitrary constant: serialises concurrent runners (two containers starting at once).
_MIGRATION_LOCK_KEY = 726_001
_SCHEMA_MIGRATIONS_DDL = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    "filename TEXT PRIMARY KEY, "
    "checksum TEXT NOT NULL, "
    "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
)


class MigrationError(RuntimeError):
    """An applied migration was edited or removed, or a new one is out of order."""


def _migration_files() -> list[Path]:
    return sorted(_MIGRATIONS_DIR.glob("*.sql"))


def _repeatable_files() -> list[Path]:
    return sorted(_REPEATABLE_DIR.glob("*.sql"))


def script_checksum(sql: str) -> str:
    """SHA-256 of a script with line endings normalised (CRLF checkouts match)."""
    return hashlib.sha256(sql.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def pending_migrations(
    scripts: list[tuple[str, str]], applied: dict[str, str]
) -> list[tuple[str, str]]:
    """Return the ``(filename, sql)`` pairs that still have to run (pure).

    ``scripts`` is every versioned file in name order, ``applied`` is
    ``{filename: checksum}`` from ``schema_migrations``.

    Raises:
        MigrationError: a file name is malformed, an applied file changed or
            disappeared, or a new file sorts before an already applied one.
    """
    names = [name for name, _ in scripts]
    bad = [n for n in names if not _MIGRATION_NAME_RE.match(n)]
    if bad:
        raise MigrationError(f"migration names must look like 0001_name.sql: {bad}")
    gone = sorted(set(applied) - set(names))
    if gone:
        raise MigrationError(f"applied migrations missing from disk: {gone}")
    pending: list[tuple[str, str]] = []
    for name, sql in scripts:
        recorded = applied.get(name)
        if recorded is None:
            pending.append((name, sql))
        elif recorded != script_checksum(sql):
            raise MigrationError(
                f"{name} was edited after it was applied. Add a new migration instead"
            )
    last_applied = max(applied, default=None)
    if last_applied is not None:
        early = [n for n, _ in pending if n < last_applied]
        if early:
            raise MigrationError(
                f"new migrations {early} sort before the applied {last_applied}"
            )
    return pending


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
    "page_start",
    "page_end",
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
    page_start = EXCLUDED.page_start,
    page_end = EXCLUDED.page_end,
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
    page_start = $9,
    page_end = $10,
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
    page_start: int | None = None
    page_end: int | None = None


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
        record.page_start,
        record.page_end,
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
        record.page_start,
        record.page_end,
    )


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


async def _connect_plain(dsn: str) -> asyncpg.Connection:
    """Open a single connection WITHOUT the pgvector codec.

    :func:`create_pool` registers the vector codec on every connection and fails
    when the extension is not installed yet, so an empty database cannot be
    migrated through it. Migrations (the first one installs the extension) run on
    this plain connection instead.
    """
    last_err: Exception | None = None
    for cand in _candidate_dsns(dsn):
        try:
            return await asyncpg.connect(cand, timeout=3.0)
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as err:
            last_err = err
    if last_err is not None:
        raise last_err
    raise RuntimeError(f"Could not connect to any candidate DSN for {dsn}")


async def _apply_on_connection(conn: Any) -> list[str]:
    scripts = [(p.name, p.read_text(encoding="utf-8")) for p in _migration_files()]
    repeatable = [(p.name, p.read_text(encoding="utf-8")) for p in _repeatable_files()]
    done: list[str] = []
    await conn.execute("SELECT pg_advisory_lock($1)", _MIGRATION_LOCK_KEY)
    try:
        await conn.execute(_SCHEMA_MIGRATIONS_DDL)
        rows = await conn.fetch("SELECT filename, checksum FROM schema_migrations")
        applied = {r["filename"]: r["checksum"] for r in rows}
        for name, sql in pending_migrations(scripts, applied):
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (filename, checksum) VALUES ($1, $2)",
                    name,
                    script_checksum(sql),
                )
            done.append(name)
        for _name, sql in repeatable:
            async with conn.transaction():
                await conn.execute(sql)
    finally:
        await conn.execute("SELECT pg_advisory_unlock($1)", _MIGRATION_LOCK_KEY)
    return done


async def migrate_database(dsn: str) -> list[str]:
    """Bring a database up to date from its DSN. Works on an empty database.

    Applies pending versioned migrations once, then re-runs the repeatable
    scripts. Safe to call on every start and from several processes at once (an
    advisory lock serialises them). Returns the versioned files applied now.
    Call this BEFORE :func:`create_pool`.
    """
    conn = await _connect_plain(dsn)
    try:
        return await _apply_on_connection(conn)
    finally:
        await conn.close()


async def apply_migration(pool: asyncpg.Pool) -> list[str]:
    """Same as :func:`migrate_database` for an existing pool.

    The pool already has the vector codec, so the extension must exist. Prefer
    :func:`migrate_database` unless the database is known to be set up.
    """
    async with pool.acquire() as conn:
        return await _apply_on_connection(conn)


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
