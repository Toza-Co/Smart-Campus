"""Task 2.16 (#178): Teams Q&A as a separate retrieval source.

Synthetic records only (``tests/data/teams_qa_synthetic.jsonl``; invented
animals and flowers, no real data). DB tests use the services ``db_pool``
fixture (a ``*_test`` database). A bag-of-words embedder stands in for bge-m3
so that a reworded question really is close to the stored one, without loading
a model.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import traceback
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from app.core.config import settings
from app.ingestion.normalize import normalize_text
from app.ingestion.teams_qa import (
    SKIP_INVALID,
    SKIP_KIND,
    SKIP_NO_ANSWER,
    SKIP_NOT_REVIEWED,
    SKIP_SPLIT_BEHAVIOUR,
    SKIP_SPLIT_OTHER,
    SKIP_SPLIT_TEST,
    SKIP_TRUNCATED,
    TeamsQaDatabaseError,
    TeamsQaInputError,
    dry_run_records,
    ingest_records,
    read_jsonl,
)
from app.prompts.internships import (
    INTERNSHIPS_PAST_QA_RULE,
    build_internships_system_prompt,
)
from app.schemas.chat import Citation
from app.services.chat.defaults import DefaultContextRetriever
from app.services.chat.protocols import RetrievalFilters
from app.services.embedding_client import EmbedderStatus
from app.services.reranker import NoOpReranker
from app.services.retrieval import RetrievalService
from app.services.router.types import RoutingDecision

pytestmark = pytest.mark.asyncio

DATA = Path(__file__).resolve().parents[3] / "tests" / "data" / "teams_qa_synthetic.jsonl"
RECORDS = read_jsonl(DATA)
BY_ID = {r["id"]: r for _n, r in RECORDS}
ELIGIBLE = {"synth-001", "synth-002", "synth-003", "synth-004", "synth-005", "synth-006"}
NEVER = {"synth-008", "synth-009", "synth-010", "synth-011"}  # split test / behaviour
INTERNSHIPS = RoutingDecision(domain="internships", intent="internships", confidence=0.9)
ADVISING = RoutingDecision(domain="advising", intent="advising", confidence=0.9)
DIM = settings.EMBEDDING_DIM


def _bow(text: str) -> list[float]:
    vec = [0.0] * DIM
    for token in re.findall(r"\w+", normalize_text(text).lower()):
        slot = int(hashlib.sha256(token.encode()).hexdigest(), 16) % DIM
        vec[slot] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class BowEmbedder:
    dim = DIM

    def __init__(self) -> None:
        self.calls: list[int] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(len(texts))
        return [_bow(t) for t in texts]


class BowQueryEmbedder:
    @property
    def status(self) -> EmbedderStatus:
        return "ready"

    async def warmup(self) -> None:
        return None

    async def embed_query(self, text: str) -> list[float]:
        return _bow(text)

    async def aclose(self) -> None:
        return None


class WordTokenizer:
    def count_tokens(self, text: str) -> int:
        return len(text.split())


DOCS = [
    (
        "internships_guidelines_v10.md#0001",
        "internships",
        "Phase 1: students request internship approval before training starts.",
    ),
    (
        "bylaws_2025_cs.md#0001",
        "advising",
        "Students must complete 132 credit hours to graduate from CS.",
    ),
]


async def _seed_documents(pool: asyncpg.Pool) -> None:
    # No source_type column given: document rows rely on the 'document' default.
    for chunk_id, domain, content in DOCS:
        source_file, _, index = chunk_id.partition("#")
        await pool.execute(
            "INSERT INTO campus_knowledge (chunk_id, domain, source_file, chunk_index, "
            "content, content_hash, language, token_count, embedding) "
            "VALUES ($1, $2, $3, $4, $5, 'h', 'en', 10, $6)",
            chunk_id,
            domain,
            source_file,
            int(index),
            content,
            _bow(content),
        )


async def _ingest(pool: asyncpg.Pool, records: Any = None, **kw: Any) -> Any:
    return await ingest_records(
        RECORDS if records is None else records,
        pool=pool,
        embedder=kw.pop("embedder", BowEmbedder()),
        tokenizer=WordTokenizer(),
        batch_size=kw.pop("batch_size", 4),
        **kw,
    )


async def _qa_ids(pool: asyncpg.Pool) -> set[str]:
    rows = await pool.fetch(
        "SELECT chunk_id FROM campus_knowledge WHERE source_type = 'teams_qa'"
    )
    return {r["chunk_id"].removeprefix("teams_qa#") for r in rows}


def _service(pool: asyncpg.Pool, mode: str = "auto") -> RetrievalService:
    return RetrievalService(
        pool,
        BowQueryEmbedder(),
        settings.model_copy(update={"TEAMS_QA_RETRIEVAL": mode}),
    )


# --------------------------------------------------------------------------- #
# 1-3. What is indexed and what is skipped
# --------------------------------------------------------------------------- #
async def test_only_eligible_records_are_inserted(db_pool: asyncpg.Pool) -> None:
    summary = await _ingest(db_pool)
    assert await _qa_ids(db_pool) == ELIGIBLE
    assert (summary.read, summary.indexed, summary.embedded) == (16, 6, 6)
    row = await db_pool.fetchrow(
        "SELECT domain, source_file, source_month, language, department, content "
        "FROM campus_knowledge WHERE chunk_id = 'teams_qa#synth-005'"
    )
    assert (row["domain"], row["source_file"], row["source_month"], row["language"]) == (
        "internships",
        "teams_internship_qa",
        "2026-08",
        "ar",
    )
    assert row["department"] is None
    assert row["content"].startswith("Question: ") and "\n\nAnswer: " in row["content"]


async def test_test_and_behaviour_records_never_reach_the_database(
    db_pool: asyncpg.Pool,
) -> None:
    # Even with every optional flag on, and even when a held-out id was stored by
    # an earlier export (simulated), the run leaves none of them in the table.
    await _ingest(db_pool)
    leaked = BY_ID["synth-008"]
    await db_pool.execute(
        "INSERT INTO campus_knowledge (chunk_id, domain, source_file, chunk_index, "
        "content, content_hash, language, token_count, embedding, source_type) "
        "VALUES ('teams_qa#synth-008', 'internships', 'teams_internship_qa', 0, "
        "'x', 'h', 'en', 1, $1, 'teams_qa')",
        _bow(leaked["question"]),
    )
    summary = await _ingest(db_pool, include_truncated=True)
    stored = await _qa_ids(db_pool)
    assert not (stored & NEVER)
    assert summary.deleted_ineligible == 1
    assert summary.skipped[SKIP_SPLIT_TEST] == 2
    assert summary.skipped[SKIP_SPLIT_BEHAVIOUR] == 2
    texts = await db_pool.fetch("SELECT content FROM campus_knowledge")
    for rid in NEVER:
        assert all(BY_ID[rid]["question"] not in t["content"] for t in texts)


async def test_skip_reasons_are_counted(db_pool: asyncpg.Pool) -> None:
    summary = await _ingest(db_pool)
    assert dict(summary.skipped) == {
        SKIP_SPLIT_TEST: 2,
        SKIP_SPLIT_BEHAVIOUR: 2,
        SKIP_SPLIT_OTHER: 1,  # announcement, split=none
        SKIP_KIND: 1,  # orphan replies in split=index
        SKIP_NOT_REVIEWED: 2,
        SKIP_NO_ANSWER: 1,
        SKIP_TRUNCATED: 1,
    }
    assert {"synth-012", "synth-013", "synth-016"}.isdisjoint(await _qa_ids(db_pool))


async def test_include_truncated_adds_the_truncated_pair(db_pool: asyncpg.Pool) -> None:
    summary = await _ingest(db_pool, include_truncated=True)
    assert await _qa_ids(db_pool) == ELIGIBLE | {"synth-007"}
    assert SKIP_TRUNCATED not in summary.skipped


async def test_reviewed_must_be_true_not_truthy(db_pool: asyncpg.Pool) -> None:
    record = dict(BY_ID["synth-001"], id="synth-099", reviewed="true")
    summary = await _ingest(db_pool, records=[(1, record)])
    assert summary.skipped == {SKIP_NOT_REVIEWED: 1}
    assert await _qa_ids(db_pool) == set()


# --------------------------------------------------------------------------- #
# 4-6. Idempotency, --replace, --dry-run
# --------------------------------------------------------------------------- #
async def test_rerun_is_idempotent(db_pool: asyncpg.Pool) -> None:
    await _ingest(db_pool)
    before = await db_pool.fetch(
        "SELECT chunk_id, content_hash, embedding::text AS e FROM campus_knowledge "
        "ORDER BY chunk_id"
    )
    embedder = BowEmbedder()
    summary = await _ingest(db_pool, embedder=embedder)
    after = await db_pool.fetch(
        "SELECT chunk_id, content_hash, embedding::text AS e FROM campus_knowledge "
        "ORDER BY chunk_id"
    )
    assert [tuple(r) for r in before] == [tuple(r) for r in after]
    assert (summary.embedded, summary.unchanged) == (0, 6)
    assert embedder.calls == []  # nothing re-embedded


async def test_changed_answer_is_re_embedded_in_place(db_pool: asyncpg.Pool) -> None:
    await _ingest(db_pool)
    changed = [
        (n, dict(r, answer=r["answer"] + " (edited)") if r["id"] == "synth-002" else r)
        for n, r in RECORDS
    ]
    summary = await _ingest(db_pool, records=changed)
    assert (summary.embedded, summary.unchanged) == (1, 5)
    assert await _qa_ids(db_pool) == ELIGIBLE


async def test_replace_removes_only_teams_qa_rows(db_pool: asyncpg.Pool) -> None:
    await _seed_documents(db_pool)
    await _ingest(db_pool)
    docs_before = await db_pool.fetch(
        "SELECT chunk_id, content, embedding::text AS e FROM campus_knowledge "
        "WHERE source_type = 'document' ORDER BY chunk_id"
    )
    only_two = [(n, r) for n, r in RECORDS if r["id"] in {"synth-001", "synth-005"}]
    summary = await _ingest(db_pool, records=only_two, replace=True)
    assert summary.deleted_by_replace == 6
    assert await _qa_ids(db_pool) == {"synth-001", "synth-005"}
    docs_after = await db_pool.fetch(
        "SELECT chunk_id, content, embedding::text AS e FROM campus_knowledge "
        "WHERE source_type = 'document' ORDER BY chunk_id"
    )
    assert [tuple(r) for r in docs_before] == [tuple(r) for r in docs_after]
    assert len(docs_after) == len(DOCS)


async def test_without_replace_ids_missing_from_the_file_are_kept_and_reported(
    db_pool: asyncpg.Pool,
) -> None:
    await _ingest(db_pool)
    only_two = [(n, r) for n, r in RECORDS if r["id"] in {"synth-001", "synth-005"}]
    summary = await _ingest(db_pool, records=only_two)
    assert await _qa_ids(db_pool) == ELIGIBLE
    assert summary.stored_not_in_file == 4


async def test_dry_run_writes_nothing(db_pool: asyncpg.Pool) -> None:
    summary = dry_run_records(RECORDS)
    assert await db_pool.fetchval("SELECT count(*) FROM campus_knowledge") == 0
    assert summary.dry_run and summary.indexed == 6
    assert sum(summary.skipped.values()) == 10


async def test_cli_dry_run_prints_counts_only(capsys: Any) -> None:
    from scripts.teams_qa_ingest import run_cli

    assert run_cli(["--input", str(DATA), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "indexed             : 6" in out
    assert "split=test" in out and "reviewed=false" in out
    for _n, r in RECORDS:
        assert not r["question"] or r["question"] not in out
        assert not r["answer"] or r["answer"] not in out


async def test_embedding_calls_are_batched(db_pool: asyncpg.Pool) -> None:
    embedder = BowEmbedder()
    await _ingest(db_pool, embedder=embedder, batch_size=4)
    assert embedder.calls == [4, 2]


# --------------------------------------------------------------------------- #
# 7-9. Retrieval, citations, the switch, Arabic and English
# --------------------------------------------------------------------------- #
async def test_close_question_retrieves_the_pair_with_its_citation_label(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_documents(db_pool)
    await _ingest(db_pool)
    res = await _service(db_pool).search_with_timings(
        "how many external course hours do I need for zebrafish placement",
        domain="internships",
        top_k=5,
        teams_qa_top_k=2,
        teams_qa_min_score=0.5,
    )
    assert res.teams_qa_chunks[0].chunk_id == "teams_qa#synth-001"
    assert all(c.source_type == "document" for c in res.chunks)

    citation = Citation.from_chunk(3, res.teams_qa_chunks[0])
    assert citation.source_file == "Past internship Q&A (Teams)"
    assert citation.section == "Past internship Q&A, 2025-09"  # month only
    assert citation.page_numbers is None
    assert citation.snippet == BY_ID["synth-001"]["answer"]
    assert BY_ID["synth-001"]["question"] not in citation.model_dump_json()
    assert set(citation.model_dump()) == set(
        Citation.from_chunk(1, res.chunks[0]).model_dump()
    )  # same citation shape as a document


async def test_chat_retriever_appends_pairs_after_documents(db_pool: asyncpg.Pool) -> None:
    await _seed_documents(db_pool)
    await _ingest(db_pool)
    retriever = DefaultContextRetriever(
        _service(db_pool), settings, reranker=NoOpReranker()
    )
    query = "which form does the quokka supervisor sign before training starts"
    outcome = await retriever.retrieve_with_outcome(query, INTERNSHIPS, RetrievalFilters())
    kinds = [c.source_type for c in outcome.sources]
    assert outcome.status == "ok"
    assert kinds == sorted(kinds, key=lambda k: k != "document")  # documents first
    assert "teams_qa#synth-003" in [c.chunk_id for c in outcome.sources]
    # Advising turns never see the Q&A source.
    advising = await retriever.retrieve_with_outcome(query, ADVISING, RetrievalFilters())
    assert all(c.source_type == "document" for c in advising.sources)


async def test_prompt_sends_only_the_answer_and_marks_it_past_qa(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_documents(db_pool)
    await _ingest(db_pool)
    res = await _service(db_pool).search_with_timings(
        "which form does the quokka supervisor sign before training starts",
        domain="internships",
        top_k=5,
        teams_qa_top_k=1,
        teams_qa_min_score=0.5,
    )
    prompt = build_internships_system_prompt(res.chunks + res.teams_qa_chunks)
    assert "type=past_qa" in prompt and INTERNSHIPS_PAST_QA_RULE in prompt
    assert BY_ID["synth-003"]["answer"] in prompt
    assert BY_ID["synth-003"]["question"] not in prompt
    # Without a past Q&A block the prompt is unchanged (no new rule).
    assert INTERNSHIPS_PAST_QA_RULE not in build_internships_system_prompt(res.chunks)


async def test_switching_the_source_off_leaves_documents_unchanged(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_documents(db_pool)
    await _ingest(db_pool)
    query = "can I submit the marigold training report after the presentation week"
    kw: dict[str, Any] = dict(
        domain="internships", top_k=5, teams_qa_top_k=2, teams_qa_min_score=0.5
    )
    on = await _service(db_pool, "on").search_with_timings(query, **kw)
    off = await _service(db_pool, "off").search_with_timings(query, **kw)
    assert [c.chunk_id for c in on.teams_qa_chunks][:1] == ["teams_qa#synth-002"]
    assert off.teams_qa_chunks == []
    assert [(c.chunk_id, c.score) for c in on.chunks] == [
        (c.chunk_id, c.score) for c in off.chunks
    ]
    # The document search never returns Q&A rows, whatever the setting.
    plain = await _service(db_pool, "on").search_with_timings(query, top_k=50)
    assert all(c.source_type == "document" for c in plain.chunks)


async def test_auto_mode_follows_whether_rows_exist(db_pool: asyncpg.Pool) -> None:
    await _seed_documents(db_pool)
    kw: dict[str, Any] = dict(domain="internships", teams_qa_top_k=2, teams_qa_min_score=-1.0)
    empty = await _service(db_pool, "auto").search_with_timings("zebrafish hours", **kw)
    assert empty.teams_qa_chunks == []
    await _ingest(db_pool)
    fresh = _service(db_pool, "auto")  # a new process sees the rows
    assert (await fresh.search_with_timings("zebrafish hours", **kw)).teams_qa_chunks


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Is the pelican online platform accepted for internship hours", "synth-004"),
        ("هل يمكن تقديم تقرير تدريب البنفسج بعد العرض", "synth-005"),
        ("كم ساعة مطلوبة لتدريب الفلامنجو", "synth-006"),
    ],
)
async def test_arabic_and_english_pairs_embed_and_retrieve(
    db_pool: asyncpg.Pool, query: str, expected: str
) -> None:
    await _ingest(db_pool)
    res = await _service(db_pool).search_with_timings(
        query, domain="internships", teams_qa_top_k=1, teams_qa_min_score=0.3
    )
    assert [c.chunk_id for c in res.teams_qa_chunks] == [f"teams_qa#{expected}"]
    assert res.teams_qa_chunks[0].language == BY_ID[expected]["lang"]


# --------------------------------------------------------------------------- #
# 10. No question or answer text in logs or exceptions
# --------------------------------------------------------------------------- #
def _texts() -> list[str]:
    out: list[str] = []
    for _n, r in RECORDS:
        out += [t for t in (r["question"], r["answer"]) if t]
    return out


def _assert_no_text(blob: str) -> None:
    for text in _texts():
        assert text not in blob
        assert normalize_text(text) not in blob


async def test_logs_never_contain_question_or_answer_text(
    db_pool: asyncpg.Pool, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    await _seed_documents(db_pool)
    await _ingest(db_pool, include_truncated=True)
    await _ingest(db_pool, replace=True)
    dry_run_records(RECORDS)
    retriever = DefaultContextRetriever(
        _service(db_pool), settings, reranker=NoOpReranker()
    )
    await retriever.retrieve_with_outcome(
        "zebrafish external hours", INTERNSHIPS, RetrievalFilters()
    )
    assert "teams_qa" in caplog.text  # the run did log
    _assert_no_text(caplog.text)


async def test_bad_json_error_names_the_line_not_the_text(tmp_path: Path) -> None:
    secret = BY_ID["synth-001"]["question"]
    path = tmp_path / "export.jsonl"
    path.write_text(json.dumps(BY_ID["synth-002"]) + "\n{" + secret + "\n", "utf-8")
    with pytest.raises(TeamsQaInputError) as info:
        read_jsonl(path)
    assert str(info.value) == "line 2: not valid JSON"
    _assert_no_text("".join(traceback.format_exception(info.value)))


async def test_database_errors_drop_row_values(caplog: Any) -> None:
    secret = BY_ID["synth-001"]["question"]

    class FailingConn:
        def transaction(self) -> Any:
            return _Ctx()

        async def execute(self, sql: str, *args: Any) -> str:
            raise asyncpg.exceptions.CheckViolationError(
                f'Failing row contains (teams_qa#synth-001, "{secret}")'
            )

    class _Ctx:
        async def __aenter__(self) -> Any:
            return None

        async def __aexit__(self, *exc: Any) -> bool:
            return False

    class FailingPool:
        async def fetch(self, sql: str, *args: Any) -> list[Any]:
            return []

        def acquire(self) -> Any:
            pool = self

            class _A:
                async def __aenter__(self) -> FailingConn:
                    return FailingConn()

                async def __aexit__(self, *exc: Any) -> bool:
                    return False

            del pool
            return _A()

    caplog.set_level(logging.DEBUG)
    with pytest.raises(TeamsQaDatabaseError) as info:
        await _ingest(FailingPool())
    rendered = "".join(traceback.format_exception(info.value))
    assert "teams_qa#synth-001" in str(info.value)
    _assert_no_text(rendered + caplog.text)


async def test_skip_reason_rejects_bad_ids_and_blank_text(db_pool: asyncpg.Pool) -> None:
    bad = [
        (1, dict(BY_ID["synth-001"], id="../etc")),
        (2, dict(BY_ID["synth-001"], id="synth-100", question="   ")),
        (3, "not an object"),
    ]
    summary = await _ingest(db_pool, records=bad)
    assert summary.skipped == {SKIP_INVALID: 3}
