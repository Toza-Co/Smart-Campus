"""Database integration tests for the ingestion store (require Postgres pgvector).

These tests exercise the full ingest -> upsert -> skip/prune behaviour against
a real ephemeral Postgres, using the deterministic :class:`FakeEmbedder` so no
model is downloaded.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio

from app.core.config import settings
from app.ingestion.chunker import Chunk, TokenCounter
from app.ingestion.embedder import FakeEmbedder, assert_embedding_dim
from app.ingestion.run import dry_run, ingest, record_hash
from app.ingestion.store import (
    KnowledgeStore,
    _candidate_dsns,
    apply_migration,
    chunk_id,
    create_pool,
)


async def _prepare_test_database(dsn: str) -> None:
    """Ensure the pgvector extension exists (the pool codec needs it)."""
    last_err: Exception | None = None
    conn: asyncpg.Connection | None = None
    for cand in _candidate_dsns(dsn):
        try:
            conn = await asyncpg.connect(cand, timeout=3.0)
            break
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as err:
            last_err = err
            continue

    if conn is None:
        if last_err is not None:
            raise last_err
        raise RuntimeError(f"Could not connect to any candidate DSN for {dsn}")

    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    finally:
        await conn.close()


@pytest.fixture
def small_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use small chunk sizes so fixtures produce multiple chunks."""
    monkeypatch.setattr(settings, "CHUNK_TOKENS", 20)
    monkeypatch.setattr(settings, "CHUNK_OVERLAP_TOKENS", 3)


@pytest_asyncio.fixture
async def store() -> AsyncIterator[KnowledgeStore]:
    dsn = settings.DATABASE_URL
    assert dsn is not None
    await _prepare_test_database(dsn)
    pool = await create_pool(dsn)
    try:
        await apply_migration(pool)
        await pool.execute("TRUNCATE campus_knowledge")
        yield KnowledgeStore(pool)
    finally:
        await pool.execute("TRUNCATE campus_knowledge")
        await pool.close()


def _make_file(directory: Path, name: str, n_sentences: int) -> Path:
    text = " ".join(
        f"Sentence {i} of the academic regulations document."
        for i in range(n_sentences)
    )
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_first_run_inserts_all_metadata(
    store: KnowledgeStore, tmp_path: Path, tokenizer: TokenCounter, small_chunks: None
) -> None:
    _make_file(tmp_path, "doc.md", 30)
    stats = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        store=store,
        tokenizer=tokenizer,
        embedder=FakeEmbedder(),
        prune=True,
        batch_size=8,
    )
    assert stats.chunks_total > 1
    assert stats.chunks_embedded == stats.chunks_total

    rows = await store._pool.fetch(
        "SELECT * FROM campus_knowledge ORDER BY chunk_index"
    )
    assert len(rows) == stats.chunks_total
    for row in rows:
        assert row["domain"] == "advising"
        assert row["department"] == "CS"
        assert row["academic_year"] == "2024-2025"
        assert row["source_file"] == "doc.md"
        assert row["chunk_id"] == chunk_id("doc.md", row["chunk_index"])
        assert row["content"]
        # The stored hash covers the embedded text (and a version marker), not
        # just the body, so a label-hoisting change re-embeds on its own.
        chunk = Chunk(row["chunk_index"], row["content"], row["token_count"])
        assert row["content_hash"] == record_hash(
            row["content"], chunk.embedding_text
        )
        assert row["language"] in ("ar", "en", "mixed")
        assert row["token_count"] > 0
        assert row["embedding"] is not None
        emb = row["embedding"]
        dim = len(emb.to_list()) if hasattr(emb, "to_list") else len(emb)
        assert dim == settings.EMBEDDING_DIM


@pytest.mark.asyncio
async def test_second_identical_run_embeds_zero(
    store: KnowledgeStore, tmp_path: Path, tokenizer: TokenCounter, small_chunks: None
) -> None:
    _make_file(tmp_path, "doc.md", 30)
    first = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        store=store,
        tokenizer=tokenizer,
        embedder=FakeEmbedder(),
        prune=True,
        batch_size=8,
    )
    second = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        store=store,
        tokenizer=tokenizer,
        embedder=FakeEmbedder(),
        prune=True,
        batch_size=8,
    )
    assert first.chunks_embedded == first.chunks_total
    assert second.chunks_embedded == 0
    assert second.chunks_skipped == second.chunks_total
    count = await store._pool.fetchval("SELECT count(*) FROM campus_knowledge")
    assert count == first.chunks_total


@pytest.mark.asyncio
async def test_modify_one_paragraph_reembeds_only_affected(
    store: KnowledgeStore, tmp_path: Path, tokenizer: TokenCounter, small_chunks: None
) -> None:
    path = _make_file(tmp_path, "doc.md", 60)
    first = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        store=store,
        tokenizer=tokenizer,
        embedder=FakeEmbedder(),
        prune=True,
        batch_size=8,
    )

    original = path.read_text(encoding="utf-8")
    changed = original.replace("Sentence 20 of", "Sentence 20 (revised) of", 1)
    path.write_text(changed, encoding="utf-8")

    second = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        store=store,
        tokenizer=tokenizer,
        embedder=FakeEmbedder(),
        prune=True,
        batch_size=8,
    )

    assert first.chunks_total == second.chunks_total
    assert 0 < second.chunks_embedded < second.chunks_total
    assert second.chunks_embedded + second.chunks_skipped == second.chunks_total


@pytest.mark.asyncio
async def test_shorter_file_prunes_stale_rows(
    store: KnowledgeStore, tmp_path: Path, tokenizer: TokenCounter, small_chunks: None
) -> None:
    _make_file(tmp_path, "doc.md", 60)
    first = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        store=store,
        tokenizer=tokenizer,
        embedder=FakeEmbedder(),
        prune=True,
        batch_size=8,
    )

    _make_file(tmp_path, "doc.md", 10)
    second = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        store=store,
        tokenizer=tokenizer,
        embedder=FakeEmbedder(),
        prune=True,
        batch_size=8,
    )

    assert first.chunks_total > second.chunks_total
    assert second.chunks_pruned > 0
    count = await store._pool.fetchval("SELECT count(*) FROM campus_knowledge")
    assert count == second.chunks_total


@pytest.mark.asyncio
async def test_dry_run_leaves_table_unchanged(
    store: KnowledgeStore, tmp_path: Path, tokenizer: TokenCounter, small_chunks: None
) -> None:
    _make_file(tmp_path, "doc.md", 20)
    stats = await dry_run(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        tokenizer=tokenizer,
    )
    assert stats.chunks_total > 0
    count = await store._pool.fetchval("SELECT count(*) FROM campus_knowledge")
    assert count == 0


def test_wrong_dimension_rejected() -> None:
    with pytest.raises(ValueError, match="dimension"):
        assert_embedding_dim([0.1, 0.2, 0.3], settings.EMBEDDING_DIM)
    # The correct dimension passes validation.
    assert_embedding_dim([0.0] * settings.EMBEDDING_DIM, settings.EMBEDDING_DIM)


@pytest.mark.asyncio
async def test_page_metadata_round_trip(
    store: KnowledgeStore, tmp_path: Path, tokenizer: TokenCounter, small_chunks: None
) -> None:
    (tmp_path / "doc.md").write_text(
        "<!-- Page 1 -->\n\nFirst page text.\n\n"
        "<!-- Page 2 -->\n\nSecond page text.",
        encoding="utf-8",
    )
    await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        store=store,
        tokenizer=tokenizer,
        embedder=FakeEmbedder(),
        prune=True,
        batch_size=8,
    )
    rows = await store._pool.fetch(
        "SELECT page_start, page_end FROM campus_knowledge ORDER BY chunk_index"
    )
    assert rows
    assert rows[0]["page_start"] == 1
    assert rows[0]["page_end"] == 2
