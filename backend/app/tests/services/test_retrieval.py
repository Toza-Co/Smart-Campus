"""Database integration and unit tests for RetrievalService (FakeQueryEmbedder only)."""

from __future__ import annotations

import math
from typing import Any

import asyncpg
import pytest

from app.core.config import settings
from app.ingestion.embedder import FakeEmbedder
from app.ingestion.normalize import detect_language, normalize_text
from app.ingestion.store import ChunkRecord, KnowledgeStore, chunk_id, content_hash
from app.services.embedding_client import FakeQueryEmbedder
from app.services.retrieval import (
    InvalidFilterError,
    InvalidQueryError,
    InvalidTopKError,
    RetrievalService,
    RetrievedChunk,
    build_retrieval_service,
)


def _unit_vector(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return vec
    return [v / norm for v in vec]


def _make_record(
    *,
    source_file: str,
    chunk_index: int,
    content: str,
    domain: str = "advising",
    department: str | None = "CS",
    academic_year: str | None = "2024-2025",
    embedding: list[float] | None = None,
    page_start: int | None = None,
    page_end: int | None = None,
) -> ChunkRecord:
    embedder = FakeEmbedder()
    vec = (
        embedding
        if embedding is not None
        else embedder.embed([normalize_text(content)])[0]
    )
    return ChunkRecord(
        chunk_id=chunk_id(source_file, chunk_index),
        domain=domain,
        department=department,
        academic_year=academic_year,
        source_file=source_file,
        chunk_index=chunk_index,
        content=content,
        content_hash=content_hash(content),
        language=detect_language(content),
        token_count=max(1, len(content.split())),
        embedding=vec,
        page_start=page_start,
        page_end=page_end,
    )


async def _seed_corpus(store: KnowledgeStore, records: list[ChunkRecord]) -> None:
    by_file: dict[str, list[ChunkRecord]] = {}
    for rec in records:
        by_file.setdefault(rec.source_file, []).append(rec)
    for src, file_records in by_file.items():
        await store.upsert_file(
            file_records,
            source_file=src,
            prune=False,
            new_chunk_count=len(file_records),
        )


@pytest.mark.asyncio
async def test_filtering_domain_department_and_academic_year(
    db_pool: asyncpg.Pool, store: KnowledgeStore
) -> None:
    records = [
        _make_record(
            source_file="cs_bylaws_2024.md",
            chunk_index=0,
            content="CS graduation requires 132 credit hours.",
            domain="advising",
            department="CS",
            academic_year="2024-2025",
        ),
        _make_record(
            source_file="ai_bylaws_2023.md",
            chunk_index=0,
            content="AI graduation requires a capstone project.",
            domain="advising",
            department="AI",
            academic_year="2023-2024",
        ),
        _make_record(
            source_file="cs_internship_2024.md",
            chunk_index=0,
            content="CS industrial training requires 120 hours for COMM401.",
            domain="internships",
            department="CS",
            academic_year="2024-2025",
        ),
        _make_record(
            source_file="ai_internship_2023.md",
            chunk_index=0,
            content="AI internship AIS390 requires 80 hours of external courses.",
            domain="internships",
            department="AI",
            academic_year="2023-2024",
        ),
    ]
    await _seed_corpus(store, records)

    service = RetrievalService(pool=db_pool, embedder=FakeQueryEmbedder())

    # Unfiltered returns all 4 rows
    all_chunks = await service.search("graduation internship hours", top_k=10)
    assert len(all_chunks) == 4

    # Domain filter alone
    advising_only = await service.search("graduation", domain="advising", top_k=10)
    assert {c.source_file for c in advising_only} == {
        "cs_bylaws_2024.md",
        "ai_bylaws_2023.md",
    }
    assert all(c.domain == "advising" for c in advising_only)

    internships_only = await service.search(
        "internship", domain="internships", top_k=10
    )
    assert {c.source_file for c in internships_only} == {
        "cs_internship_2024.md",
        "ai_internship_2023.md",
    }

    # Department filter alone
    cs_only = await service.search("training", department="CS", top_k=10)
    assert {c.source_file for c in cs_only} == {
        "cs_bylaws_2024.md",
        "cs_internship_2024.md",
    }

    # Academic year filter alone
    year_2023 = await service.search("capstone", academic_year="2023-2024", top_k=10)
    assert {c.source_file for c in year_2023} == {
        "ai_bylaws_2023.md",
        "ai_internship_2023.md",
    }

    # Combined filters
    combined = await service.search(
        "hours",
        domain="internships",
        department="CS",
        academic_year="2024-2025",
        top_k=10,
    )
    assert len(combined) == 1
    assert combined[0].source_file == "cs_internship_2024.md"
    assert combined[0].section is None


@pytest.mark.asyncio
async def test_filtered_hnsw_returns_full_top_k_when_matching_rows_exist(
    db_pool: asyncpg.Pool, store: KnowledgeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even with a small ef_search, filtered HNSW returns up to top_k matching rows."""
    monkeypatch.setattr(settings, "RETRIEVAL_EF_SEARCH", 4)
    embedder = FakeQueryEmbedder()
    query_text = "internship evaluation committee presentation"
    q_vec = await embedder.embed_query(query_text)

    records: list[ChunkRecord] = []
    # Insert 25 'advising' chunks with embeddings identical to the query (distance ~0)
    for i in range(25):
        records.append(
            _make_record(
                source_file="advising_noise.md",
                chunk_index=i,
                content=f"Advising noise chunk {i}",
                domain="advising",
                department="CS",
                embedding=q_vec,
            )
        )
    # Insert 6 'internships' chunks with slightly perturbed vectors
    for i in range(6):
        perturbed = list(q_vec)
        perturbed[i] = -perturbed[i]
        records.append(
            _make_record(
                source_file="internships_target.md",
                chunk_index=i,
                content=f"Internship target chunk {i}",
                domain="internships",
                department="CS",
                embedding=perturbed,
            )
        )
    await _seed_corpus(store, records)

    service = RetrievalService(pool=db_pool, embedder=embedder)
    results = await service.search(query_text, domain="internships", top_k=5)
    assert len(results) == 5
    assert all(c.domain == "internships" for c in results)
    assert service.supports_iterative_scan is not None


@pytest.mark.asyncio
async def test_top_k_ordering_default_and_validation(
    db_pool: asyncpg.Pool, store: KnowledgeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = [
        _make_record(
            source_file="doc.md",
            chunk_index=i,
            content=f"Academic regulation article number {i}",
        )
        for i in range(12)
    ]
    await _seed_corpus(store, records)

    monkeypatch.setattr(settings, "RETRIEVAL_TOP_K", 4)
    monkeypatch.setattr(settings, "RETRIEVAL_MAX_TOP_K", 10)
    service = RetrievalService(pool=db_pool, embedder=FakeQueryEmbedder())

    # Default top_k from settings (4)
    default_chunks = await service.search("Academic regulation article")
    assert len(default_chunks) == 4
    scores = [c.score for c in default_chunks]
    assert scores == sorted(scores, reverse=True)

    # Explicit top_k
    top_2 = await service.search("Academic regulation article", top_k=2)
    assert len(top_2) == 2
    assert top_2[0].score >= top_2[1].score

    # Invalid top_k values raise ValueError subclasses
    for bad_k in (0, -1, -50, 11):
        with pytest.raises(InvalidTopKError):
            await service.search("Academic regulation", top_k=bad_k)


@pytest.mark.asyncio
async def test_empty_results_and_validation_never_calls_db(
    db_pool: asyncpg.Pool, store: KnowledgeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = RetrievalService(pool=db_pool, embedder=FakeQueryEmbedder())

    # Empty table returns []
    assert await service.search("any query on empty table") == []

    # Seed one row and filter for a non-matching department -> []
    await _seed_corpus(
        store,
        [
            _make_record(
                source_file="only.md",
                chunk_index=0,
                content="Only CS department chunk.",
                department="CS",
            )
        ],
    )
    assert await service.search("Only CS", department="BMD") == []

    # Validation failures must raise ValueError and NEVER acquire a DB connection
    class _ForbiddenPool:
        def acquire(self) -> Any:
            raise AssertionError("DB pool must not be called on invalid inputs")

    strict_pool: Any = _ForbiddenPool()
    strict_service = RetrievalService(
        pool=strict_pool,
        embedder=FakeQueryEmbedder(),
    )

    with pytest.raises(InvalidQueryError):
        await strict_service.search("   \t\n  ")

    monkeypatch.setattr(settings, "RETRIEVAL_MAX_QUERY_CHARS", 20)
    with pytest.raises(InvalidQueryError):
        await strict_service.search("x" * 21)

    with pytest.raises(InvalidFilterError):
        await strict_service.search(
            "valid query", domain="parking"  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_scoring_exact_match_ranks_first_near_one(
    db_pool: asyncpg.Pool, store: KnowledgeStore
) -> None:
    target_text = "Students must complete 120 hours for COMM401 industrial training."
    other_1 = "Course withdrawal is permitted during the first eight weeks."
    other_2 = "The minimum cumulative GPA required for graduation is 2.0."

    await _seed_corpus(
        store,
        [
            _make_record(source_file="a.md", chunk_index=0, content=other_1),
            _make_record(source_file="b.md", chunk_index=0, content=target_text),
            _make_record(source_file="c.md", chunk_index=0, content=other_2),
        ],
    )

    service = build_retrieval_service(db_pool, embedder=FakeQueryEmbedder())
    results = await service.search_with_timings(target_text, top_k=3)

    assert len(results.chunks) == 3
    assert results.embed_ms >= 0.0
    assert results.db_ms >= 0.0
    assert results.total_ms >= results.embed_ms
    top = results.chunks[0]
    assert isinstance(top, RetrievedChunk)
    assert top.content == target_text
    assert top.score == pytest.approx(1.0, abs=1e-5)
    for chunk in results.chunks:
        assert -1.0 <= chunk.score <= 1.0


@pytest.mark.asyncio
async def test_arabic_normalization_consistency_retrieves_undiacritized_chunk_first(
    db_pool: asyncpg.Pool, store: KnowledgeStore
) -> None:
    stored_undiacritized = "يشترط للتخرج اجتياز مائة واثنتين وثلاثين ساعة معتمدة بنجاح"
    distractor = (
        "يلتزم الطالب بحضور المحاضرات والدروس العملية بنسبة لا تقل "
        "عن خمسة وسبعين بالمائة"
    )

    await _seed_corpus(
        store,
        [
            _make_record(source_file="bylaws.md", chunk_index=0, content=distractor),
            _make_record(
                source_file="bylaws.md", chunk_index=1, content=stored_undiacritized
            ),
        ],
    )

    # Query has heavy Arabic harakat diacritics and tatweel (kashida)
    diacritized_query = (
        "يُشْتَرَطُ لِلتَّخَرُّجِ اجْتِيَازُ مِائَةٍ وَاثْنَتَيْنِ "
        "وَثَلَاثِـــينَ سَاعَةً مُعْتَمَدَةً بِنَجَاحٍ"
    )

    service = RetrievalService(pool=db_pool, embedder=FakeQueryEmbedder())
    chunks = await service.search(diacritized_query, top_k=2)

    assert len(chunks) == 2
    assert chunks[0].content == stored_undiacritized
    assert chunks[0].score == pytest.approx(1.0, abs=1e-5)
    assert chunks[0].language == "ar"


@pytest.mark.asyncio
async def test_page_metadata_is_returned(
    db_pool: asyncpg.Pool, store: KnowledgeStore
) -> None:
    record = _make_record(
        source_file="cs_bylaws_2025.md",
        chunk_index=0,
        content="The academic plan starts on page 12.",
        page_start=12,
        page_end=13,
    )
    await _seed_corpus(store, [record])
    service = RetrievalService(pool=db_pool, embedder=FakeQueryEmbedder())
    chunks = await service.search("academic plan", top_k=1)
    assert len(chunks) == 1
    assert chunks[0].page_start == 12
    assert chunks[0].page_end == 13
