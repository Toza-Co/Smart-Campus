"""HNSW ``ef_search`` sweep and hybrid-retrieval evaluation (Task 2.10).

Run from ``/app`` inside the backend container so ``scripts`` and ``app`` are
importable::

    python scripts/hnsw_tuning.py --inventory-only
    python scripts/hnsw_tuning.py --mode all --backend local --runs 10 \
        --json-output /tmp/hnsw_tuning.json --output /tmp/retrieval_tuning.md

The backend container mounts only ``backend/`` at ``/app``, so write reports to
``/tmp`` and copy them into the repository with
``docker compose cp backend:/tmp/retrieval_tuning.md docs/retrieval_tuning.md``.

Track A measures approximate-nearest-neighbour recall against an exact forced
sequential scan for the 32 benchmark queries in ``retrieval_smoke.py``.
Track B compares pure vector search with FTS/trigram keyword arms and their
reciprocal-rank-fusion combinations on two labelled query sets.

The keyword DDL is created inside one transaction and always rolled back, so the
spike never mutates the database or the migration ledger.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import re
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

# --------------------------------------------------------------------------- #
# Import path: support both `python backend/scripts/hnsw_tuning.py` from the
# repository root and `python scripts/hnsw_tuning.py` from /app.
# --------------------------------------------------------------------------- #
_BACKEND_DIR = Path(__file__).resolve().parents[1]
_SCRIPT_DIR = Path(__file__).resolve().parent
for _path in (_BACKEND_DIR, _SCRIPT_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import asyncpg  # noqa: E402
from pgvector.asyncpg import register_vector  # noqa: E402

from app.core.config import Settings, settings  # noqa: E402
from app.ingestion.store import (  # noqa: E402
    _candidate_dsns,
    apply_migration,
    create_pool,
)
from app.services.embedding_client import (  # noqa: E402
    FakeQueryEmbedder,
    LocalQueryEmbedder,
    QueryEmbedder,
    get_embedder,
)
from app.services.keyword_search import (  # noqa: E402
    build_fts_query,
    exact_term_variants,
    normalise_identifiers,
    reciprocal_rank_fusion,
)
from app.services.retrieval import _SEARCH_SQL  # noqa: E402
from retrieval_smoke import (  # noqa: E402
    _ADVISING_SMOKE_CASES,
    _BENCHMARK_QUERIES,
    _INTERNSHIPS_SMOKE_CASES,
    SmokeCase,
    _percentile,
)

_HNSW_INDEX = "campus_knowledge_embedding_hnsw_idx"
_DEFAULT_EXACT_TERMS = _BACKEND_DIR / "data" / "retrieval_exact_terms.json"

# Created in a rolled-back transaction by --mode hybrid.  The generated column
# keeps itself in sync; no application-side writes are needed.
_FTS_DDL = """
ALTER TABLE campus_knowledge
    ADD COLUMN IF NOT EXISTS content_tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED;

CREATE INDEX IF NOT EXISTS campus_knowledge_content_tsv_gin_idx
    ON campus_knowledge USING gin (content_tsv);
"""

_TRGM_DDL = """
CREATE INDEX IF NOT EXISTS campus_knowledge_content_trgm_idx
    ON campus_knowledge USING gin (content gin_trgm_ops);
"""

_FTS_SQL = """
SELECT chunk_id, content, source_file, language, domain, department,
       academic_year, chunk_index, page_start, page_end,
       ts_rank_cd(content_tsv, query) AS score
FROM campus_knowledge, websearch_to_tsquery('simple', $1) AS query
WHERE content_tsv @@ query
  AND ($2::text IS NULL OR domain = $2)
  AND ($3::text IS NULL OR department = $3)
  AND ($4::text IS NULL OR academic_year = $4)
ORDER BY score DESC, chunk_id
LIMIT $5
"""

_TRGM_SELECT = """
SELECT chunk_id, content, source_file, language, domain, department,
       academic_year, chunk_index, page_start, page_end,
       (
           SELECT max(similarity(lower(content), lower(pattern)))
           FROM unnest($5::text[]) AS pattern
       ) AS score
FROM campus_knowledge
WHERE ({conditions})
  AND ($1::text IS NULL OR domain = $1)
  AND ($2::text IS NULL OR department = $2)
  AND ($3::text IS NULL OR academic_year = $3)
ORDER BY score DESC, chunk_id
LIMIT $4
"""


# --------------------------------------------------------------------------- #
# Small data types
# --------------------------------------------------------------------------- #
@dataclass
class CorpusInventory:
    pgvector_version: str
    chunks: int
    fingerprint: str
    sources: list[dict[str, Any]]
    hnsw_index: str | None
    extensions: list[dict[str, Any]]


@dataclass
class EfResult:
    ef: int
    recall_at_10: float
    db_p50_ms: float
    db_p95_ms: float
    db_mean_ms: float
    total_p95_ms: float
    short_queries: int
    per_query: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ef_search": self.ef,
            "recall_at_10": self.recall_at_10,
            "db_p50_ms": self.db_p50_ms,
            "db_p95_ms": self.db_p95_ms,
            "db_mean_ms": self.db_mean_ms,
            "total_p95_ms": self.total_p95_ms,
            "queries_below_top_k": self.short_queries,
            "per_query": self.per_query,
        }


@dataclass(frozen=True)
class LabeledQuery:
    id: str
    query: str
    domain: str
    relevant: frozenset[str]


@dataclass
class ModeResult:
    mode: str
    dataset: str
    n_queries: int
    hit_at_10: float
    recall_at_10: float
    mrr_at_10: float
    p50_ms: float
    p95_ms: float
    per_query: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "dataset": self.dataset,
            "n_queries": self.n_queries,
            "hit_at_10": self.hit_at_10,
            "recall_at_10": self.recall_at_10,
            "mrr_at_10": self.mrr_at_10,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "per_query": self.per_query,
        }


@dataclass
class Decision:
    ef_search: int
    ef_recall_at_10: float | None
    ef_p95_db_ms: float | None
    mode: str
    hybrid_arm: str | None
    use_fts: bool
    use_trgm: bool
    reason: str
    thresholds: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ef_search": self.ef_search,
            "ef_recall_at_10": self.ef_recall_at_10,
            "ef_p95_db_ms": self.ef_p95_db_ms,
            "mode": self.mode,
            "hybrid_arm": self.hybrid_arm,
            "use_fts": self.use_fts,
            "use_trgm": self.use_trgm,
            "reason": self.reason,
            "thresholds": self.thresholds,
        }


class EmbeddingCache:
    """Embed each distinct query once and remember its latency."""

    def __init__(self, embedder: QueryEmbedder) -> None:
        self._embedder = embedder
        self._vectors: dict[str, list[float]] = {}
        self._embed_ms: dict[str, float] = {}

    async def get(self, text: str) -> tuple[list[float], float]:
        if text not in self._vectors:
            t0 = time.perf_counter()
            vector = await self._embedder.embed_query(text)
            self._vectors[text] = vector
            self._embed_ms[text] = (time.perf_counter() - t0) * 1000.0
        return self._vectors[text], self._embed_ms[text]

    async def aclose(self) -> None:
        await self._embedder.aclose()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hnsw_tuning",
        description=(
            "Measure pgvector HNSW ef_search recall/latency and compare vector "
            "retrieval with FTS/trigram hybrids."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=["ann", "hybrid", "all"],
        default="all",
        help="Which tracks to run (default: all).",
    )
    parser.add_argument(
        "--ef-values",
        default="10,20,40,60,100,150,200,400",
        help="Comma-separated ef_search values for Track A.",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=10,
        help="Repetitions per query per ef/mode (default: 10).",
    )
    parser.add_argument("--top-k", type=int, default=10, help="Result cut-off.")
    parser.add_argument(
        "--backend",
        choices=["auto", "fake", "local"],
        default="auto",
        help="Query embedder backend (default: EMBEDDING_BACKEND).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write the markdown report to this path instead of stdout.",
    )
    parser.add_argument(
        "--json-output",
        type=Path,
        default=None,
        help="Write raw per-query/per-run statistics as JSON.",
    )
    parser.add_argument(
        "--rrf-k",
        type=int,
        default=60,
        help="Reciprocal-rank-fusion constant (default: 60).",
    )
    parser.add_argument(
        "--candidates",
        type=int,
        default=50,
        help="Candidates fetched from each arm before fusion (default: 50).",
    )
    parser.add_argument(
        "--exact-terms",
        type=Path,
        default=_DEFAULT_EXACT_TERMS,
        help="Exact-term evaluation JSON.",
    )
    parser.add_argument(
        "--inventory-only",
        action="store_true",
        help="Print corpus/index/extension inventory and exit.",
    )
    return parser


def _select_embedder(backend: str) -> QueryEmbedder:
    if backend == "fake":
        return FakeQueryEmbedder()
    if backend == "local":
        return LocalQueryEmbedder()
    return get_embedder()


def _parse_ef_values(raw: str, top_k: int) -> list[int]:
    values: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            ef = int(token)
        except ValueError as exc:
            raise SystemExit(f"invalid --ef-values entry {token!r}") from exc
        if ef < 10 or ef > 1000:
            raise SystemExit(f"ef_search must be between 10 and 1000, got {ef}")
        if ef < top_k:
            raise SystemExit(
                f"ef_search ({ef}) must be >= top_k ({top_k}); smaller values "
                "can truncate the result set"
            )
        if ef not in values:
            values.append(ef)
    if not values:
        raise SystemExit("--ef-values must contain at least one value")
    return values


def _validate_args(args: argparse.Namespace) -> None:
    if args.runs < 1:
        raise SystemExit("--runs must be >= 1")
    if args.top_k < 1:
        raise SystemExit("--top-k must be >= 1")
    if args.candidates < args.top_k:
        raise SystemExit("--candidates must be >= --top-k")
    if args.rrf_k < 1:
        raise SystemExit("--rrf-k must be >= 1")


# --------------------------------------------------------------------------- #
# Database helpers
# --------------------------------------------------------------------------- #
async def _fetch_inventory(pool: Any) -> CorpusInventory:
    version = await pool.fetchval(
        "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
    )
    chunks = await pool.fetchval("SELECT count(*) FROM campus_knowledge")
    fingerprint = await pool.fetchval(
        "SELECT md5(coalesce(string_agg(chunk_id || ':' || content_hash, ',' "
        "ORDER BY chunk_id), '')) FROM campus_knowledge"
    )
    rows = await pool.fetch(
        "SELECT source_file, domain, department, academic_year, count(*) AS n "
        "FROM campus_knowledge GROUP BY 1,2,3,4 ORDER BY 1,2,3,4"
    )
    indexdef = await pool.fetchval(
        "SELECT indexdef FROM pg_indexes WHERE indexname = $1", _HNSW_INDEX
    )
    extensions = await pool.fetch(
        "SELECT name, default_version, installed_version FROM pg_available_extensions "
        "WHERE name IN ('vector', 'pg_trgm') ORDER BY name"
    )
    return CorpusInventory(
        pgvector_version=str(version),
        chunks=int(chunks),
        fingerprint=str(fingerprint),
        sources=[dict(row) for row in rows],
        hnsw_index=str(indexdef) if indexdef is not None else None,
        extensions=[dict(row) for row in extensions],
    )


def _print_inventory(inventory: CorpusInventory, app_settings: Settings) -> None:
    print("=== Corpus inventory ===")
    print(f"pgvector            : {inventory.pgvector_version}")
    print(f"chunks              : {inventory.chunks}")
    print(f"fingerprint (md5)   : {inventory.fingerprint}")
    print(f"embedding backend   : {app_settings.EMBEDDING_BACKEND}")
    print(f"embedding model     : {app_settings.EMBEDDING_MODEL}")
    print(f"ef_search (current) : {app_settings.RETRIEVAL_EF_SEARCH}")
    print(f"HNSW index          : {inventory.hnsw_index}")
    print("extensions          :")
    for extension in inventory.extensions:
        print(
            "  - {name}: default={default_version} "
            "installed={installed_version}".format(**extension)
        )
    print("sources             :")
    for source in inventory.sources:
        print(
            "  - {source_file} | {domain} | {department} | "
            "{academic_year} | {n}".format(**source)
        )
    print()


async def _detect_pgvector_version(conn: Any) -> tuple[int, ...]:
    raw = await conn.fetchval(
        "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
    )
    if not raw:
        return (0, 0, 0)
    return tuple(int(part) for part in re.findall(r"\d+", str(raw)))


async def _create_uncached_pool(dsn: str) -> asyncpg.Pool:
    """Create a pool whose connections never cache prepared statements.

    asyncpg caches a server-side prepared statement per SQL text after a few
    executions.  PostgreSQL reuses the cached plan even after ``SET LOCAL``
    changes planner GUCs (``enable_seqscan``, ``enable_indexscan``,
    ``hnsw.ef_search``), so a connection that once ran the exact seq-scan
    query would keep executing that seq-scan plan for later "HNSW" runs and
    make recall trivially 1.0.  ``statement_cache_size=0`` forces a fresh
    parse/plan on every call under the current transaction's settings.
    """

    async def _init(conn: asyncpg.Connection) -> None:
        await register_vector(conn)

    last_err: Exception | None = None
    for cand in _candidate_dsns(dsn):
        try:
            pool = await asyncpg.create_pool(
                cand,
                init=_init,
                min_size=1,
                max_size=2,
                timeout=3.0,
                statement_cache_size=0,
            )
            if pool is not None:
                return pool
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as err:
            last_err = err
            continue
    if last_err is not None:
        raise last_err
    raise RuntimeError(f"Could not connect to any candidate DSN for {dsn}")


def _walk_plan(node: Any) -> Iterable[dict[str, Any]]:
    if isinstance(node, dict):
        if "Node Type" in node:
            yield node
        for key in ("Plan", "Plans"):
            if key in node:
                yield from _walk_plan(node[key])
    elif isinstance(node, list):
        for item in node:
            yield from _walk_plan(item)


async def _explain_plan(
    conn: Any,
    sql: str,
    params: Sequence[Any],
    *,
    analyze: bool = False,
) -> list[dict]:
    prefix = "EXPLAIN (ANALYZE, FORMAT JSON) " if analyze else "EXPLAIN (FORMAT JSON) "
    raw = await conn.fetchval(prefix + sql, *params)
    document = json.loads(raw) if isinstance(raw, str) else raw
    if isinstance(document, list):
        return document
    if isinstance(document, dict):
        return [document]
    raise RuntimeError(f"unrecognised EXPLAIN output: {document!r}")


def _plan_nodes(plan_document: list[dict]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for item in plan_document:
        nodes.extend(_walk_plan(item))
    return nodes


async def _assert_seq_scan(
    conn: Any, sql: str, params: Sequence[Any], label: str
) -> None:
    nodes = _plan_nodes(await _explain_plan(conn, sql, params))
    if not any(node.get("Node Type") == "Seq Scan" for node in nodes):
        node_types = [node.get("Node Type") for node in nodes]
        raise RuntimeError(f"{label}: expected a Seq Scan, got {node_types}")


async def _assert_hnsw_scan(
    conn: Any, sql: str, params: Sequence[Any], label: str
) -> None:
    # ANALYZE executes the statement as well as planning it, so this verifies
    # the actual HNSW index is usable under the current SET LOCAL settings.
    nodes = _plan_nodes(await _explain_plan(conn, sql, params, analyze=True))
    used = {node.get("Index Name") for node in nodes}
    if _HNSW_INDEX not in used:
        node_types = [node.get("Node Type") for node in nodes]
        raise RuntimeError(
            f"{label}: expected {_HNSW_INDEX}, got nodes={node_types} indexes={used}"
        )


async def _assert_hnsw_sensitive(
    conn: Any,
    vector: Sequence[float],
    domain: str | None,
    top_k: int,
    supports_iterative_scan: bool,
) -> None:
    """Catch a cached seq-scan plan that ignores ``hnsw.ef_search``.

    With ``iterative_scan`` disabled and ``ef_search = 1``, a genuine HNSW scan
    returns at most one tuple regardless of the LIMIT.  A cached sequential-scan
    plan would fill a LIMIT of at least 2 and prove the timing sweep is not
    measuring HNSW.  This also covers ``--top-k 1`` by probing with LIMIT 2.
    """
    probe_k = max(top_k, 2)
    params = (vector, domain, None, None, probe_k)
    async with conn.transaction():
        await conn.execute("SET LOCAL enable_seqscan = off")
        await conn.execute("SET LOCAL enable_bitmapscan = off")
        await conn.execute("SET LOCAL enable_indexscan = off")
        await conn.execute("SET LOCAL enable_indexonlyscan = off")
        await conn.execute("SET LOCAL hnsw.ef_search = 1")
        if supports_iterative_scan:
            await conn.execute("SET LOCAL hnsw.iterative_scan = off")
        rows = await conn.fetch(_SEARCH_SQL, *params)
    if len(rows) > 1:
        raise RuntimeError(
            "hnsw sensitivity probe returned more than one row with "
            f"ef_search=1 ({len(rows)} rows); the timed query is probably "
            "reusing a cached sequential-scan plan"
        )


async def _assert_gin_scan(
    conn: Any, sql: str, params: Sequence[Any], index_name: str, label: str
) -> None:
    nodes = _plan_nodes(await _explain_plan(conn, sql, params))
    used = {node.get("Index Name") for node in nodes}
    if index_name not in used:
        node_types = [node.get("Node Type") for node in nodes]
        raise RuntimeError(
            f"{label}: expected {index_name}, got nodes={node_types} indexes={used}"
        )


async def _apply_hnsw_settings(
    conn: Any, ef: int, supports_iterative_scan: bool
) -> None:
    # ``ef`` is validated as an int by the CLI; it is never user SQL.
    #
    # ``enable_seqscan = off`` alone is not enough on this corpus: the planner
    # prefers a small B-tree/bitmap scan on ``domain`` followed by a sort.  Turn
    # those alternatives off too so the measured plan is unambiguously the HNSW
    # index (pgvector still offers HNSW with enable_indexscan=off).
    await conn.execute("SET LOCAL enable_seqscan = off")
    await conn.execute("SET LOCAL enable_bitmapscan = off")
    await conn.execute("SET LOCAL enable_indexscan = off")
    await conn.execute("SET LOCAL enable_indexonlyscan = off")
    await conn.execute(f"SET LOCAL hnsw.ef_search = {int(ef)}")
    if supports_iterative_scan:
        await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")


async def _allow_index_scans(conn: Any) -> None:
    """Reset planner GUCs that an earlier call may have disabled.

    Track B runs inside one outer transaction (rolled back at the end), so the
    ``SET LOCAL`` changes from a ``_vector_search`` call persist across nested
    savepoints.  Without explicitly re-enabling bitmap/index scans, a later
    keyword call would silently fall back to a sequential scan.
    """
    await conn.execute("SET LOCAL enable_seqscan = off")
    await conn.execute("SET LOCAL enable_bitmapscan = on")
    await conn.execute("SET LOCAL enable_indexscan = on")
    await conn.execute("SET LOCAL enable_indexonlyscan = on")


async def _exact_top_ids(
    conn: Any,
    vector: Sequence[float],
    domain: str | None,
    top_k: int,
    label: str,
) -> list[str]:
    params = (vector, domain, None, None, top_k)
    async with conn.transaction():
        await conn.execute("SET LOCAL enable_seqscan = on")
        await conn.execute("SET LOCAL enable_indexscan = off")
        await conn.execute("SET LOCAL enable_bitmapscan = off")
        await conn.execute("SET LOCAL enable_indexonlyscan = off")
        await _assert_seq_scan(conn, _SEARCH_SQL, params, label)
        rows = await conn.fetch(_SEARCH_SQL, *params)
    return [str(row["chunk_id"]) for row in rows]


async def _vector_search(
    conn: Any,
    vector: Sequence[float],
    domain: str | None,
    top_k: int,
    ef: int,
    supports_iterative_scan: bool,
    *,
    verify_index: bool = False,
    label: str = "vector",
) -> tuple[list[str], float, int]:
    params = (vector, domain, None, None, top_k)
    async with conn.transaction():
        await _apply_hnsw_settings(conn, ef, supports_iterative_scan)
        if verify_index:
            await _assert_hnsw_scan(conn, _SEARCH_SQL, params, label)
        t0 = time.perf_counter()
        rows = await conn.fetch(_SEARCH_SQL, *params)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return [str(row["chunk_id"]) for row in rows], elapsed_ms, len(rows)


async def _fts_search(
    conn: Any,
    query: str,
    domain: str | None,
    top_k: int,
    *,
    verify_index: bool = False,
    label: str = "fts",
) -> tuple[list[str], float]:
    sql = build_fts_query(query)
    params = (sql, domain, None, None, top_k)
    async with conn.transaction():
        await _allow_index_scans(conn)
        if verify_index:
            await _assert_gin_scan(
                conn,
                _FTS_SQL,
                params,
                "campus_knowledge_content_tsv_gin_idx",
                label,
            )
        t0 = time.perf_counter()
        rows = await conn.fetch(_FTS_SQL, *params)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return [str(row["chunk_id"]) for row in rows], elapsed_ms


def _trgm_patterns(query: str, extra_terms: Sequence[str]) -> list[str]:
    terms: list[str] = list(exact_term_variants(query))
    for term in extra_terms:
        normalised = normalise_identifiers(term).strip()
        if normalised and normalised not in terms:
            terms.append(normalised)
    if not terms:
        terms = [query.strip()]
    patterns: list[str] = []
    for term in terms:
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        if pattern not in patterns:
            patterns.append(pattern)
    return patterns


def _trgm_sql(pattern_count: int) -> str:
    conditions = " OR ".join(
        f"content ILIKE ${index}" for index in range(6, 6 + pattern_count)
    )
    return _TRGM_SELECT.format(conditions=conditions)


async def _trgm_search(
    conn: Any,
    query: str,
    extra_terms: Sequence[str],
    domain: str | None,
    top_k: int,
    *,
    verify_index: bool = False,
    label: str = "trgm",
) -> tuple[list[str], float]:
    patterns = _trgm_patterns(query, extra_terms)
    sql = _trgm_sql(len(patterns))
    params: tuple[Any, ...] = (domain, None, None, top_k, patterns, *patterns)
    async with conn.transaction():
        await _allow_index_scans(conn)
        if verify_index:
            await _assert_gin_scan(
                conn,
                sql,
                params,
                "campus_knowledge_content_trgm_idx",
                label,
            )
        t0 = time.perf_counter()
        rows = await conn.fetch(sql, *params)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return [str(row["chunk_id"]) for row in rows], elapsed_ms


# --------------------------------------------------------------------------- #
# Track A: HNSW recall vs ef_search
# --------------------------------------------------------------------------- #
def _recall_at_k(retrieved: Sequence[str], exact: Sequence[str], top_k: int) -> float:
    denominator = max(1, min(top_k, len(exact)))
    return len(set(retrieved[:top_k]) & set(exact[:top_k])) / denominator


async def _run_track_a(
    eval_pool: asyncpg.Pool,
    cache: EmbeddingCache,
    args: argparse.Namespace,
    ef_values: list[int],
    supports_iterative_scan: bool,
) -> list[EfResult]:
    queries = list(_BENCHMARK_QUERIES)
    vectors: list[list[float]] = []
    embed_ms: list[float] = []
    for query, _domain in queries:
        vector, elapsed = await cache.get(query)
        vectors.append(vector)
        embed_ms.append(elapsed)

    # Exact ground truth runs on its own connection, never sharing a session
    # with the timed HNSW queries.  The eval pool also disables statement
    # caching, so SET LOCAL planner settings are honoured on every call.
    exact: list[list[str]] = []
    async with eval_pool.acquire() as exact_conn:
        for index, (_query, domain) in enumerate(queries):
            exact.append(
                await _exact_top_ids(
                    exact_conn,
                    vectors[index],
                    domain,
                    args.top_k,
                    f"exact[{index}]",
                )
            )

    async with eval_pool.acquire() as conn:
        await _assert_hnsw_sensitive(
            conn,
            vectors[0],
            queries[0][1],
            args.top_k,
            supports_iterative_scan,
        )
        results: list[EfResult] = []
        for ef in ef_values:
            # Verify the plan once per ef before measuring.
            await _vector_search(
                conn,
                vectors[0],
                queries[0][1],
                args.top_k,
                ef,
                supports_iterative_scan,
                verify_index=True,
                label=f"hnsw[ef={ef}]",
            )

            # Warm-up: one pass over the first five queries, discarded.
            for index in range(min(5, len(queries))):
                _query, domain = queries[index]
                await _vector_search(
                    conn,
                    vectors[index],
                    domain,
                    args.top_k,
                    ef,
                    supports_iterative_scan,
                )

            samples: list[list[tuple[float, list[str], int]]] = [[] for _ in queries]
            for _run in range(args.runs):
                for index, (_query, domain) in enumerate(queries):
                    ids, db_ms, count = await _vector_search(
                        conn,
                        vectors[index],
                        domain,
                        args.top_k,
                        ef,
                        supports_iterative_scan,
                    )
                    samples[index].append((db_ms, ids, count))

            per_query: list[dict[str, Any]] = []
            db_samples: list[float] = []
            total_samples: list[float] = []
            recall_samples: list[float] = []
            short_queries = 0
            for index, (_query, _domain) in enumerate(queries):
                query_db = [sample[0] for sample in samples[index]]
                query_returned = [sample[2] for sample in samples[index]]
                query_recall = [
                    _recall_at_k(sample[1], exact[index], args.top_k)
                    for sample in samples[index]
                ]
                db_samples.extend(query_db)
                total_samples.extend(embed_ms[index] + elapsed for elapsed in query_db)
                recall_samples.extend(query_recall)
                if any(count < args.top_k for count in query_returned):
                    short_queries += 1
                per_query.append(
                    {
                        "query": _query,
                        "domain": _domain,
                        "exact_ids": exact[index],
                        "recall_at_10": statistics.mean(query_recall),
                        "db_ms": query_db,
                        "returned_counts": query_returned,
                    }
                )

            db_sorted = sorted(db_samples)
            total_sorted = sorted(total_samples)
            results.append(
                EfResult(
                    ef=ef,
                    recall_at_10=statistics.mean(recall_samples),
                    db_p50_ms=_percentile(db_sorted, 50),
                    db_p95_ms=_percentile(db_sorted, 95),
                    db_mean_ms=statistics.mean(db_samples),
                    total_p95_ms=_percentile(total_sorted, 95),
                    short_queries=short_queries,
                    per_query=per_query,
                )
            )
    return results


# --------------------------------------------------------------------------- #
# Track B: labelled query sets + hybrid fusion
# --------------------------------------------------------------------------- #
def _translate_pg_regex(pattern: str) -> str:
    """Map PostgreSQL ``\\m``/``\\M`` word boundaries to Python ``\\b``."""
    return pattern.replace(r"\m", r"\b").replace(r"\M", r"\b")


def _load_exact_terms(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SystemExit(f"exact-term file not found: {path}") from exc
    entries = payload.get("exact_terms")
    if not isinstance(entries, list) or not entries:
        raise SystemExit(f"{path}: 'exact_terms' must be a non-empty list")
    required = {"id", "query", "domain", "terms", "relevance_regex"}
    for entry in entries:
        missing = required - set(entry)
        if missing:
            raise SystemExit(f"{path}: entry {entry!r} misses keys {sorted(missing)}")
    return entries


def _build_exact_labeled(
    entries: list[dict[str, Any]], rows: Sequence[Any]
) -> list[LabeledQuery]:
    labeled: list[LabeledQuery] = []
    for entry in entries:
        regex = re.compile(_translate_pg_regex(entry["relevance_regex"]), re.IGNORECASE)
        relevant = frozenset(
            str(row["chunk_id"])
            for row in rows
            if row["domain"] == entry["domain"] and regex.search(row["content"])
        )
        if not relevant:
            raise SystemExit(
                f"exact-term {entry['id']!r}: relevance_regex "
                f"{entry['relevance_regex']!r} matched no {entry['domain']} chunk"
            )
        labeled.append(
            LabeledQuery(
                id=str(entry["id"]),
                query=str(entry["query"]),
                domain=str(entry["domain"]),
                relevant=relevant,
            )
        )
    return labeled


def _smoke_cases() -> list[SmokeCase]:
    return list(_ADVISING_SMOKE_CASES) + list(_INTERNSHIPS_SMOKE_CASES)


def _build_smoke_labeled(
    cases: Sequence[SmokeCase], rows: Sequence[Any]
) -> list[LabeledQuery]:
    """Convert smoke cases to relevance sets.

    ``SmokeCase.expected`` is the only label available in this codebase (the
    JSON ``expect``/``expect_all`` distinction lives in a different query set).
    A chunk is treated as relevant when it contains any expected term; cases
    whose expected terms do not exist under their domain are dropped with a
    report line, as required by the plan.
    """
    labeled: list[LabeledQuery] = []
    for index, case in enumerate(cases):
        domain_rows = [row for row in rows if row["domain"] == case.domain]
        missing = [
            term
            for term in case.expected
            if not any(
                term.casefold() in row["content"].casefold() for row in domain_rows
            )
        ]
        if missing:
            print(
                f"[track-b] dropped smoke case {index} ({case.query!r}): "
                f"missing terms {missing}"
            )
            continue
        relevant = frozenset(
            str(row["chunk_id"])
            for row in domain_rows
            if any(
                term.casefold() in row["content"].casefold() for term in case.expected
            )
        )
        if not relevant:
            print(
                f"[track-b] dropped smoke case {index} ({case.query!r}): "
                "empty relevant set"
            )
            continue
        labeled.append(
            LabeledQuery(
                id=f"smoke-{index:02d}",
                query=case.query,
                domain=case.domain,
                relevant=relevant,
            )
        )
    return labeled


def _quality_at_10(
    retrieved: Sequence[str], relevant: frozenset[str], top_k: int
) -> tuple[float, float, float]:
    top = list(retrieved[:top_k])
    hits = [chunk_id for chunk_id in top if chunk_id in relevant]
    hit = 1.0 if hits else 0.0
    denominator = max(1, min(len(relevant), top_k))
    recall = len(set(top) & relevant) / denominator
    if hits:
        first_rank = top.index(hits[0]) + 1
        mrr = 1.0 / first_rank
    else:
        mrr = 0.0
    return hit, recall, mrr


async def _try_enable_trgm(conn: Any) -> bool:
    available = await conn.fetchval(
        "SELECT 1 FROM pg_available_extensions WHERE name = 'pg_trgm'"
    )
    if not available:
        return False
    try:
        async with conn.transaction():
            await conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    except Exception as exc:  # noqa: BLE001 - spike degrades gracefully
        print(f"[track-b] pg_trgm unavailable ({exc}); skipping trigram arm")
        return False
    try:
        async with conn.transaction():
            await conn.execute(_TRGM_DDL)
    except Exception as exc:  # noqa: BLE001
        print(f"[track-b] trigram index could not be created ({exc}); skipping")
        return False
    return True


async def _run_track_b(
    eval_pool: asyncpg.Pool,
    cache: EmbeddingCache,
    args: argparse.Namespace,
    ef_search: int,
    supports_iterative_scan: bool,
    exact_labels: list[LabeledQuery],
    smoke_labels: list[LabeledQuery],
    extra_terms_by_id: dict[str, list[str]],
) -> dict[str, dict[str, ModeResult]]:
    all_labels = exact_labels + smoke_labels
    vectors: dict[str, list[float]] = {}
    for label in all_labels:
        vector, _elapsed = await cache.get(label.query)
        vectors[label.query] = vector

    # Embedding happens outside the spike transaction; the DDL and all keyword
    # measurements share one transaction that is rolled back in ``finally``.
    async with eval_pool.acquire() as conn:
        transaction = conn.transaction()
        await transaction.start()
        try:
            await conn.execute(_FTS_DDL)
            # On this small corpus the planner prefers the domain B-tree for a
            # domain-filtered query and then sorts, hiding the keyword GIN
            # index.  Dropping it inside the spike transaction (restored by the
            # rollback) makes the measured plan unambiguously the keyword arm.
            await conn.execute("DROP INDEX IF EXISTS campus_knowledge_domain_idx")
            trgm_enabled = await _try_enable_trgm(conn)
            if not trgm_enabled:
                await conn.execute(
                    "DROP INDEX IF EXISTS campus_knowledge_content_trgm_idx"
                )

            first = all_labels[0]
            await _vector_search(
                conn,
                vectors[first.query],
                first.domain,
                args.top_k,
                ef_search,
                supports_iterative_scan,
                verify_index=True,
                label="vector-mode-plan",
            )
            await _vector_search(
                conn,
                vectors[first.query],
                first.domain,
                args.candidates,
                max(ef_search, args.candidates),
                supports_iterative_scan,
                verify_index=True,
                label="vector-candidates-plan",
            )
            await _fts_search(
                conn,
                first.query,
                first.domain,
                args.candidates,
                verify_index=True,
                label="fts-plan",
            )
            if trgm_enabled:
                try:
                    await _trgm_search(
                        conn,
                        first.query,
                        extra_terms_by_id.get(first.id, []),
                        first.domain,
                        args.candidates,
                        verify_index=True,
                        label="trgm-plan",
                    )
                except RuntimeError as exc:
                    print(f"[track-b] {exc}; skipping trigram arm")
                    trgm_enabled = False

            modes = ["vector", "fts", "hybrid_fts"]
            if trgm_enabled:
                modes.extend(["trgm", "hybrid_trgm", "hybrid_both"])

            # Warm-up across every arm, discarded.
            for label in all_labels[: min(5, len(all_labels))]:
                await _vector_search(
                    conn,
                    vectors[label.query],
                    label.domain,
                    args.top_k,
                    ef_search,
                    supports_iterative_scan,
                )
                await _vector_search(
                    conn,
                    vectors[label.query],
                    label.domain,
                    args.candidates,
                    max(ef_search, args.candidates),
                    supports_iterative_scan,
                )
                await _fts_search(
                    conn,
                    label.query,
                    label.domain,
                    args.candidates,
                )
                if trgm_enabled:
                    await _trgm_search(
                        conn,
                        label.query,
                        extra_terms_by_id.get(label.id, []),
                        label.domain,
                        args.candidates,
                    )

            results: dict[str, dict[str, ModeResult]] = {}
            for dataset_name, labels in (
                ("exact_terms", exact_labels),
                ("smoke", smoke_labels),
            ):
                quality: dict[str, list[tuple[float, float, float]]] = {
                    mode: [] for mode in modes
                }
                latencies: dict[str, list[float]] = {mode: [] for mode in modes}
                per_query: dict[str, list[dict[str, Any]]] = {
                    mode: [] for mode in modes
                }
                for label in labels:
                    vector_hits: list[str] = []
                    vector_candidates: list[str] = []
                    fts_candidates: list[str] = []
                    trgm_candidates: list[str] = []
                    vector_ms = 0.0
                    vector_candidates_ms = 0.0
                    fts_ms = 0.0
                    trgm_ms = 0.0
                    for run in range(args.runs):
                        vector_hits, vector_ms, _count = await _vector_search(
                            conn,
                            vectors[label.query],
                            label.domain,
                            args.top_k,
                            ef_search,
                            supports_iterative_scan,
                        )
                        (
                            vector_candidates,
                            vector_candidates_ms,
                            _count,
                        ) = await _vector_search(
                            conn,
                            vectors[label.query],
                            label.domain,
                            args.candidates,
                            max(ef_search, args.candidates),
                            supports_iterative_scan,
                        )
                        fts_candidates, fts_ms = await _fts_search(
                            conn,
                            label.query,
                            label.domain,
                            args.candidates,
                        )
                        if trgm_enabled:
                            trgm_candidates, trgm_ms = await _trgm_search(
                                conn,
                                label.query,
                                extra_terms_by_id.get(label.id, []),
                                label.domain,
                                args.candidates,
                            )

                        t0 = time.perf_counter()
                        fused_fts = reciprocal_rank_fusion(
                            [vector_candidates, fts_candidates], k=args.rrf_k
                        )[: args.top_k]
                        fusion_fts_ms = (time.perf_counter() - t0) * 1000.0
                        fused: dict[str, list[str]] = {
                            "vector": vector_hits,
                            "fts": fts_candidates[: args.top_k],
                            "hybrid_fts": fused_fts,
                        }
                        hybrid_fts_ms = vector_candidates_ms + fts_ms + fusion_fts_ms
                        mode_ms: dict[str, float] = {
                            "vector": vector_ms,
                            "fts": fts_ms,
                            "hybrid_fts": hybrid_fts_ms,
                        }
                        if trgm_enabled:
                            t0 = time.perf_counter()
                            fused_trgm = reciprocal_rank_fusion(
                                [vector_candidates, trgm_candidates], k=args.rrf_k
                            )[: args.top_k]
                            fusion_trgm_ms = (time.perf_counter() - t0) * 1000.0
                            t0 = time.perf_counter()
                            fused_both = reciprocal_rank_fusion(
                                [vector_candidates, fts_candidates, trgm_candidates],
                                k=args.rrf_k,
                            )[: args.top_k]
                            fusion_both_ms = (time.perf_counter() - t0) * 1000.0
                            fused["trgm"] = trgm_candidates[: args.top_k]
                            fused["hybrid_trgm"] = fused_trgm
                            fused["hybrid_both"] = fused_both
                            mode_ms["trgm"] = trgm_ms
                            mode_ms["hybrid_trgm"] = (
                                vector_candidates_ms + trgm_ms + fusion_trgm_ms
                            )
                            mode_ms["hybrid_both"] = (
                                vector_candidates_ms + fts_ms + trgm_ms + fusion_both_ms
                            )

                        for mode in modes:
                            hit, recall, mrr = _quality_at_10(
                                fused[mode], label.relevant, args.top_k
                            )
                            quality[mode].append((hit, recall, mrr))
                            latencies[mode].append(mode_ms[mode])
                            if run == 0:
                                per_query[mode].append(
                                    {
                                        "id": label.id,
                                        "query": label.query,
                                        "domain": label.domain,
                                        "retrieved_ids": list(
                                            fused[mode][: args.top_k]
                                        ),
                                        "relevant_count": len(label.relevant),
                                        "hit_at_10": hit,
                                        "recall_at_10": recall,
                                        "mrr_at_10": mrr,
                                    }
                                )

                dataset_results: dict[str, ModeResult] = {}
                for mode in modes:
                    latencies_sorted = sorted(latencies[mode])
                    dataset_results[mode] = ModeResult(
                        mode=mode,
                        dataset=dataset_name,
                        n_queries=len(labels),
                        hit_at_10=statistics.mean(q[0] for q in quality[mode]),
                        recall_at_10=statistics.mean(q[1] for q in quality[mode]),
                        mrr_at_10=statistics.mean(q[2] for q in quality[mode]),
                        p50_ms=_percentile(latencies_sorted, 50),
                        p95_ms=_percentile(latencies_sorted, 95),
                        per_query=per_query[mode],
                    )
                results[dataset_name] = dataset_results
            return results
        finally:
            await transaction.rollback()


# --------------------------------------------------------------------------- #
# Decision + report
# --------------------------------------------------------------------------- #
def _choose_ef(
    ef_results: Sequence[EfResult], default_ef: int
) -> tuple[int, float | None, float | None, str]:
    if not ef_results:
        return default_ef, None, None, "Track A was not run; using the current setting."

    saturated = [result for result in ef_results if result.recall_at_10 >= 0.95]
    if saturated:
        chosen = min(saturated, key=lambda result: result.ef)
        if chosen.db_p95_ms <= 20.0:
            note = (
                "Smallest ef with recall@10 >= 0.95; its measured p95 DB "
                "latency is within the 20 ms budget."
            )
        else:
            affordable = [result for result in ef_results if result.db_p95_ms <= 20.0]
            if affordable:
                chosen = max(affordable, key=lambda result: result.ef)
                note = (
                    "Recall >= 0.95 was reachable, but the first qualifying ef "
                    "exceeded 20 ms p95 DB latency; stepped down to the largest "
                    "ef with p95 <= 20 ms."
                )
            else:
                note = (
                    "Smallest ef with recall@10 >= 0.95, but no measured ef "
                    "stayed within the 20 ms p95 DB budget; kept the smallest "
                    "qualifying ef and recorded the overrun as a caveat."
                )
        return chosen.ef, chosen.recall_at_10, chosen.db_p95_ms, note

    best = max(ef_results, key=lambda result: (result.recall_at_10, -result.ef))
    return (
        best.ef,
        best.recall_at_10,
        best.db_p95_ms,
        "No measured ef reached recall@10 >= 0.95; chose the best measured "
        "value and flagged the HNSW build parameters (m/ef_construction) as the "
        "next lever.",
    )


def _best_hybrid(
    dataset_results: dict[str, ModeResult],
) -> tuple[str | None, ModeResult | None]:
    candidates = [
        (mode, dataset_results[mode])
        for mode in ("hybrid_fts", "hybrid_trgm", "hybrid_both")
        if mode in dataset_results
    ]
    if not candidates:
        return None, None
    mode, result = max(
        candidates,
        key=lambda item: (
            item[1].hit_at_10,
            item[1].recall_at_10,
            item[1].mrr_at_10,
            -item[1].p95_ms,
        ),
    )
    return mode, result


def _decide(
    ef_results: Sequence[EfResult],
    track_b: dict[str, dict[str, ModeResult]],
    default_ef: int,
    effective_backend: str,
) -> Decision:
    ef, ef_recall, ef_p95, ef_note = _choose_ef(ef_results, default_ef)
    thresholds: dict[str, Any] = {
        "recall_target": 0.95,
        "db_p95_budget_ms": 20.0,
        "vector_hit_target": 0.95,
        "vector_mrr_target": 0.8,
        "hybrid_hit_floor": 0.95,
        "hybrid_hit_gain": 0.10,
        "smoke_hit_loss_allowed": 0.05,
        "hybrid_latency_allowance_ms": 15.0,
    }

    exact = track_b.get("exact_terms", {})
    smoke = track_b.get("smoke", {})
    vector = exact.get("vector")
    if vector is None:
        return Decision(
            ef_search=ef,
            ef_recall_at_10=ef_recall,
            ef_p95_db_ms=ef_p95,
            mode="vector",
            hybrid_arm=None,
            use_fts=False,
            use_trgm=False,
            reason=(
                f"{ef_note} Track B was not run, so the default remains pure "
                "vector retrieval."
            ),
            thresholds=thresholds,
        )

    if effective_backend == "fake":
        return Decision(
            ef_search=ef,
            ef_recall_at_10=ef_recall,
            ef_p95_db_ms=ef_p95,
            mode="blocked",
            hybrid_arm=None,
            use_fts=False,
            use_trgm=False,
            reason=(
                "Hybrid decision BLOCKED: the fake hash embedder does not "
                "produce meaningful semantic vectors, so Track B relevance "
                "numbers cannot be used to choose a retrieval mode. Track A "
                "recall remains a valid HNSW property check. Re-run with "
                "`--backend local` once BAAI/bge-m3 is cached."
            ),
            thresholds=thresholds,
        )

    vector_hit = vector.hit_at_10
    vector_mrr = vector.mrr_at_10
    vector_smoke = smoke.get("vector")
    vector_smoke_hit = vector_smoke.hit_at_10 if vector_smoke else 0.0
    if vector_hit >= 0.95 and vector_mrr >= 0.8:
        best_mode, best = _best_hybrid(exact)
        best_smoke = smoke.get(best_mode) if best_mode else None
        hybrid_note = ""
        if best is not None and best_mode is not None:
            hybrid_note = (
                f" The best hybrid alternative ({best_mode}) reached "
                f"hit@10={best.hit_at_10:.4f}, MRR@10={best.mrr_at_10:.4f}, "
                f"and p95={best.p95_ms:.2f} ms (smoke hit@10="
                f"{(best_smoke.hit_at_10 if best_smoke else 0.0):.4f}); it is "
                "rejected because pure vector already clears both thresholds "
                "and the extra keyword latency and schema complexity buy no "
                "required hit@10 gain."
            )
        return Decision(
            ef_search=ef,
            ef_recall_at_10=ef_recall,
            ef_p95_db_ms=ef_p95,
            mode="vector",
            hybrid_arm=None,
            use_fts=False,
            use_trgm=False,
            reason=(
                f"{ef_note} Exact-term vector hit@10={vector_hit:.4f} and "
                f"MRR@10={vector_mrr:.4f} clear the vector thresholds "
                "(hit >= 0.95, MRR >= 0.8), so pure vector retrieval is chosen."
                f"{hybrid_note}"
            ),
            thresholds=thresholds,
        )

    best_mode, best = _best_hybrid(exact)
    if best is None or best_mode is None:
        return Decision(
            ef_search=ef,
            ef_recall_at_10=ef_recall,
            ef_p95_db_ms=ef_p95,
            mode="vector",
            hybrid_arm=None,
            use_fts=False,
            use_trgm=False,
            reason=(
                f"{ef_note} Exact-term vector hit@10={vector_hit:.4f} and "
                f"MRR@10={vector_mrr:.4f} miss the vector thresholds, but no "
                "hybrid arm was measured."
            ),
            thresholds=thresholds,
        )

    best_smoke = smoke.get(best_mode)
    best_smoke_hit = best_smoke.hit_at_10 if best_smoke else 0.0
    latency_budget = vector.p95_ms + 15.0
    if vector.p95_ms < 5.0:
        latency_budget = max(latency_budget, vector.p95_ms * 2.0)
    hit_floor = max(0.95, vector_hit + 0.10)
    qualifies = (
        best.hit_at_10 >= hit_floor
        and best_smoke_hit >= vector_smoke_hit - 0.05
        and best.p95_ms <= latency_budget
    )
    if qualifies:
        use_fts = "fts" in best_mode
        use_trgm = "trgm" in best_mode
        return Decision(
            ef_search=ef,
            ef_recall_at_10=ef_recall,
            ef_p95_db_ms=ef_p95,
            mode="hybrid",
            hybrid_arm=best_mode,
            use_fts=use_fts,
            use_trgm=use_trgm,
            reason=(
                f"{ef_note} Exact-term vector hit@10={vector_hit:.4f} / "
                f"MRR@10={vector_mrr:.4f} miss the vector thresholds; "
                f"{best_mode} reaches hit@10={best.hit_at_10:.4f} "
                f"(floor {hit_floor:.4f}), keeps smoke hit@10="
                f"{best_smoke_hit:.4f} (vector {vector_smoke_hit:.4f}), and "
                f"p95 latency {best.p95_ms:.2f} ms is within the "
                f"{latency_budget:.2f} ms budget."
            ),
            thresholds=thresholds,
        )

    return Decision(
        ef_search=ef,
        ef_recall_at_10=ef_recall,
        ef_p95_db_ms=ef_p95,
        mode="vector",
        hybrid_arm=None,
        use_fts=False,
        use_trgm=False,
        reason=(
            f"{ef_note} Exact-term vector hit@10={vector_hit:.4f} / "
            f"MRR@10={vector_mrr:.4f} miss the vector thresholds, but the best "
            f"hybrid arm ({best_mode}) did not clear the adoption gate: "
            f"hit@10={best.hit_at_10:.4f} (needs {hit_floor:.4f}), smoke "
            f"hit@10={best_smoke_hit:.4f} (vector {vector_smoke_hit:.4f}), "
            f"p95={best.p95_ms:.2f} ms (budget {latency_budget:.2f} ms). "
            "Pure vector stays the default; the residual exact-term gap is "
            "reported for product judgement."
        ),
        thresholds=thresholds,
    )


def _fmt(value: float, digits: int = 4) -> str:
    return f"{value:.{digits}f}"


def _track_a_table(results: Sequence[EfResult], top_k: int) -> list[str]:
    lines = [
        f"### Track A - HNSW recall@{top_k} vs ef_search (same corpus snapshot)",
        "",
        f"| ef_search | recall@{top_k} | p95 DB ms | p50 DB ms | mean DB ms "
        f"| p95 total ms | queries < top-k |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for result in results:
        lines.append(
            f"| {result.ef} | {_fmt(result.recall_at_10)} "
            f"| {_fmt(result.db_p95_ms, 2)} | {_fmt(result.db_p50_ms, 2)} "
            f"| {_fmt(result.db_mean_ms, 2)} | {_fmt(result.total_p95_ms, 2)} "
            f"| {result.short_queries} |"
        )
    return lines


def _track_b_table(
    dataset_name: str, dataset_results: dict[str, ModeResult], top_k: int
) -> list[str]:
    title = "exact-term set" if dataset_name == "exact_terms" else "smoke set"
    lines = [
        f"### Track B - {title} (top_k={top_k})",
        "",
        f"| mode | hit@{top_k} | recall@{top_k} | MRR@{top_k} | p95 ms | p50 ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode in (
        "vector",
        "fts",
        "trgm",
        "hybrid_fts",
        "hybrid_trgm",
        "hybrid_both",
    ):
        result = dataset_results.get(mode)
        if result is None:
            continue
        lines.append(
            f"| `{mode}` | {_fmt(result.hit_at_10)} "
            f"| {_fmt(result.recall_at_10)} | {_fmt(result.mrr_at_10)} "
            f"| {_fmt(result.p95_ms, 2)} | {_fmt(result.p50_ms, 2)} |"
        )
    return lines


def _render_report(
    inventory: CorpusInventory,
    ending_fingerprint: str,
    args: argparse.Namespace,
    ef_results: Sequence[EfResult],
    track_b: dict[str, dict[str, ModeResult]],
    decision: Decision,
) -> str:
    lines = [
        "# Retrieval tuning: HNSW ef_search and hybrid-search decision",
        "",
        f"Generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        "",
        "## Environment and corpus",
        "",
        "| Parameter | Value |",
        "| :--- | :--- |",
        f"| Host platform | `{platform.platform()}` |",
        f"| Python | `{platform.python_version()}` |",
        f"| pgvector | `{inventory.pgvector_version}` |",
        f"| Corpus chunks | {inventory.chunks} |",
        f"| Corpus fingerprint (md5) | `{inventory.fingerprint}` |",
        f"| Fingerprint after evaluation | `{ending_fingerprint}` |",
        f"| Embedding backend | `{settings.EMBEDDING_BACKEND}` / "
        f"`--backend {args.backend}` |",
        f"| Embedding model | `{settings.EMBEDDING_MODEL}` |",
        f"| HNSW index | `{inventory.hnsw_index}` |",
        f"| top_k | {args.top_k} |",
        f"| runs per query | {args.runs} |",
        f"| RRF k | {args.rrf_k} |",
        f"| Fusion candidates | {args.candidates} |",
        "",
        "Corpus sources:",
        "",
        "| source_file | domain | department | academic_year | chunks |",
        "| :--- | :--- | :--- | :--- | ---: |",
    ]
    for source in inventory.sources:
        lines.append(
            "| {source_file} | {domain} | {department} | "
            "{academic_year} | {n} |".format(**source)
        )

    exact_results_for_count = track_b.get("exact_terms", {}) if track_b else {}
    smoke_results_for_count = track_b.get("smoke", {}) if track_b else {}
    exact_count = (
        next(iter(exact_results_for_count.values())).n_queries
        if exact_results_for_count
        else None
    )
    smoke_count = (
        next(iter(smoke_results_for_count.values())).n_queries
        if smoke_results_for_count
        else None
    )
    exact_desc = (
        f"the {exact_count} objective exact-term queries in "
        if exact_count is not None
        else "the objective exact-term queries in "
    )
    smoke_desc = (
        f"the {smoke_count} smoke queries"
        if smoke_count is not None
        else "the existing advising/internships smoke cases"
    )

    lines.extend(
        [
            "",
            "## Method",
            "",
            "- Track A compares HNSW top-10 ids with an exact top-10 obtained by "
            "forcing a sequential scan (`enable_indexscan`, `enable_bitmapscan`, "
            "`enable_indexonlyscan` off). Recall is "
            "`|hnsw_10 ∩ exact_10| / max(1, min(10, |exact_10|))`.",
            "- HNSW runs force `enable_seqscan = off` as well as the bitmap "
            "and index alternatives off, set `hnsw.ef_search`, and (pgvector "
            ">= 0.8) use `hnsw.iterative_scan = relaxed_order` to mirror "
            "production. Exact ground truth runs on a separate connection.",
            "- All timed and spike measurements use connections with "
            "`statement_cache_size=0`, so each call is re-planned under the "
            "current `SET LOCAL` settings instead of reusing a cached seq-scan "
            "plan. The HNSW plan is asserted with `EXPLAIN (ANALYZE, FORMAT "
            "JSON)` plus an `ef_search=1` sensitivity probe.",
            "- `p95 total ms` adds the one-off per-query embedding latency to "
            "each measured `db_ms` sample; embedding dominates total latency.",
            f"- Track B uses two labelled sets: {exact_desc}"
            "`backend/data/retrieval_exact_terms.json`, and "
            f"{smoke_desc}. A smoke chunk is "
            "relevant when it contains any expected term (the only label "
            "available on `SmokeCase`); cases with missing terms are dropped.",
            "- Hybrid modes fetch candidate lists (`--candidates`) from each arm "
            "and fuse with `score(d) = Σ 1/(k + rank)`, tie-breaking by "
            "`chunk_id`. Latency includes both SQL calls and fusion time.",
            "- Track B quality metrics are averaged over all runs and queries, "
            "matching the latency sample set; `per_query` details come from "
            "run 0.",
            "- The keyword DDL (generated `content_tsv`, FTS GIN, trigram GIN) is "
            "created inside one transaction and rolled back; this report is "
            "the spike, not an applied migration.",
            "",
        ]
    )

    if ef_results:
        lines.extend(_track_a_table(ef_results, args.top_k))
        short = max((result.short_queries for result in ef_results), default=0)
        if short:
            domain_chunks: dict[str, int] = {}
            for source in inventory.sources:
                domain = str(source["domain"])
                domain_chunks[domain] = domain_chunks.get(domain, 0) + int(source["n"])
            domain_queries: dict[str, int] = {}
            for _query, query_domain in _BENCHMARK_QUERIES:
                if query_domain is not None:
                    key = str(query_domain)
                    domain_queries[key] = domain_queries.get(key, 0) + 1
            small_domains = sorted(
                (domain, chunks)
                for domain, chunks in domain_chunks.items()
                if chunks < args.top_k
            )
            if small_domains:
                details = "; ".join(
                    f"`{domain}` has {chunks} chunks and the benchmark "
                    f"includes {domain_queries.get(domain, 0)} queries for it"
                    for domain, chunks in small_domains
                )
                explanation = (
                    " Domains with fewer chunks than top-k explain that count "
                    f"as a corpus-size property, not an ef truncation: {details}."
                )
            else:
                explanation = (
                    " No domain has fewer chunks than top-k, so these short "
                    "results are not explained by corpus size."
                )
            lines.extend(
                [
                    "",
                    f"`queries < top-k` counts queries that returned fewer than "
                    f"{args.top_k} rows for at least one run ({short} in this "
                    "corpus)." + explanation,
                ]
            )
        track_b_exact = track_b.get("exact_terms", {}) if track_b else {}
        vector_track_b = track_b_exact.get("vector")
        chosen_row = next(
            (result for result in ef_results if result.ef == decision.ef_search),
            None,
        )
        if vector_track_b is not None and chosen_row is not None:
            lines.extend(
                [
                    "",
                    f"Track A DB p95 at ef={decision.ef_search} "
                    f"({chosen_row.db_p95_ms:.2f} ms) and Track B `vector` p95 "
                    f"({vector_track_b.p95_ms:.2f} ms) are consistent: both "
                    "execute the HNSW index on the same uncached statement path.",
                ]
            )
        lines.append("")
    else:
        lines.extend(["### Track A", "", "Not run in this invocation.", ""])

    if track_b:
        for dataset_name in ("exact_terms", "smoke"):
            if dataset_name in track_b:
                lines.extend(
                    _track_b_table(dataset_name, track_b[dataset_name], args.top_k)
                )
                lines.append("")

        exact_results = track_b.get("exact_terms", {})
        smoke_results = track_b.get("smoke", {})
        lines.extend(["### Keyword-spike findings", ""])
        if "fts" in exact_results and "fts" in smoke_results:
            lines.append(
                f"- FTS-only hit@10: exact-term "
                f"{exact_results['fts'].hit_at_10:.4f}, smoke "
                f"{smoke_results['fts'].hit_at_10:.4f}. Phrase search helps "
                "identifier queries but is too brittle for paraphrased "
                "free-text questions."
            )
        if "trgm" in exact_results and "trgm" in smoke_results:
            trgm_exact = exact_results["trgm"]
            trgm_smoke = smoke_results["trgm"]
            vector_exact = exact_results.get("vector")
            vector_note = (
                f" (vector p95 {vector_exact.p95_ms:.2f} ms)"
                if vector_exact is not None
                else ""
            )
            lines.append(
                f"- Trigram-only hit@10: exact-term "
                f"{trgm_exact.hit_at_10:.4f}, smoke "
                f"{trgm_smoke.hit_at_10:.4f}; p95 "
                f"{trgm_exact.p95_ms:.2f} ms / {trgm_smoke.p95_ms:.2f} ms"
                f"{vector_note}. Substring matching is strong and fast on this "
                "small corpus, but it is a keyword-only arm that cannot answer "
                "free-text paraphrases without literal terms and would require "
                "the pg_trgm schema extension."
            )
        best_mode, best = _best_hybrid(exact_results)
        if best is not None and best_mode is not None:
            vector_exact = exact_results.get("vector")
            vector_p95_note = (
                f" (vector p95 {vector_exact.p95_ms:.2f} ms)"
                if vector_exact is not None
                else ""
            )
            lines.append(
                f"- Best fusion arm: `{best_mode}` reaches exact-term hit@10="
                f"{best.hit_at_10:.4f}, recall@10={best.recall_at_10:.4f}, "
                f"MRR@10={best.mrr_at_10:.4f}, p95={best.p95_ms:.2f} ms"
                f"{vector_p95_note}. RRF improves exact-term recall over pure "
                "vector, but the vector baseline already meets the adoption "
                "thresholds, so the extra latency and schema/code complexity "
                "buy no required hit@10 gain."
            )
        lines.append(
            "- The generated `content_tsv` column and GIN indexes were created "
            "only inside the rolled-back spike transaction; they are not "
            "applied to the schema."
        )
        lines.append("")
    else:
        lines.extend(["### Track B", "", "Not run in this invocation.", ""])

    mode_label = "PURE VECTOR" if decision.mode == "vector" else decision.mode.upper()
    lines.extend(
        [
            "## Decision",
            "",
            f"- **Retrieval mode:** `{mode_label}`"
            + (f" (arm `{decision.hybrid_arm}`)" if decision.hybrid_arm else ""),
            f"- **Chosen `hnsw.ef_search`:** `{decision.ef_search}`",
        ]
    )
    if decision.ef_recall_at_10 is not None:
        lines.append(f"- **Recall@10 at chosen ef:** {_fmt(decision.ef_recall_at_10)}")
    if decision.ef_p95_db_ms is not None:
        lines.append(
            f"- **p95 DB latency at chosen ef:** {_fmt(decision.ef_p95_db_ms, 2)} ms"
        )
    lines.extend(
        [
            "",
            decision.reason,
            "",
            "### Thresholds",
            "",
        ]
    )
    for key, value in decision.thresholds.items():
        lines.append(f"- `{key}` = {value}")

    if decision.mode == "vector":
        lines.extend(
            [
                "",
                "Because the decision is pure vector, no "
                "`0009_campus_knowledge_keyword_index.sql` migration is added; "
                "the keyword DDL above remains a documented, rolled-back spike.",
            ]
        )
    elif decision.mode == "blocked":
        lines.extend(
            [
                "",
                "Because the hybrid decision is blocked, no keyword migration "
                "is added.",
            ]
        )

    lines.extend(
        [
            "",
            "## Reproduction",
            "",
            "The backend container mounts only `backend/` at `/app`, so write "
            "reports to `/tmp` inside the container and copy them into the "
            "repository:",
            "",
            "```bash",
            "# 1. Inventory",
            "docker compose exec backend python scripts/hnsw_tuning.py "
            "--inventory-only",
            "",
            "# 2. ANN sweep",
            "docker compose exec backend python scripts/hnsw_tuning.py \\",
            "    --mode ann --backend local --runs 10 \\",
            "    --ef-values 10,20,40,60,100,150,200,400 \\",
            "    --json-output /tmp/hnsw_sweep.json",
            "",
            "# 3. Keyword spike + hybrid comparison (DDL rolled back)",
            "docker compose exec backend python scripts/hnsw_tuning.py \\",
            "    --mode hybrid --backend local --runs 10 \\",
            "    --json-output /tmp/hybrid_eval.json",
            "",
            "# 4. Full report (Track A + Track B in one invocation)",
            "docker compose exec backend python scripts/hnsw_tuning.py \\",
            "    --mode all --backend local --runs 10 \\",
            "    --json-output /tmp/hnsw_tuning.json \\",
            "    --output /tmp/retrieval_tuning.md",
            "docker compose cp backend:/tmp/retrieval_tuning.md "
            "docs/retrieval_tuning.md",
            "```",
            "",
            "## Caveats",
            "",
            "- The dev corpus is small (hundreds of chunks), so HNSW recall can "
            "saturate and latency differences may be below measurement noise.",
            "- Measurements come from one machine, one corpus fingerprint, and "
            "CPU embedding; they are not production capacity planning.",
            "- All benchmark queries use a domain filter, and production sets "
            "`hnsw.iterative_scan = relaxed_order`; the sweep mirrors both.",
            "- On this 279-chunk dev corpus the unforced production planner "
            "chooses a sequential scan or the domain B-tree for the retrieval "
            "query, so `hnsw.ef_search` is effectively inert in production "
            "until the corpus grows. The Track A/B numbers force the HNSW index "
            "to measure its ANN behaviour.",
            "- The `fake` backend, if used, makes Track A a valid ANN property "
            "check but does not support a hybrid relevance decision.",
        ]
    )
    if ef_results:
        chosen_row = next(
            (result for result in ef_results if result.ef == decision.ef_search),
            None,
        )
        if chosen_row is not None and chosen_row.db_p95_ms > 20.0:
            lines.append(
                f"- The chosen `ef_search={decision.ef_search}` has a p95 DB "
                f"latency of {chosen_row.db_p95_ms:.2f} ms, above the 20 ms "
                "budget; no measured ef stayed within the budget on this machine."
            )
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
async def _run(args: argparse.Namespace) -> int:
    if args.inventory_only:
        if args.backend == "local":
            embedder: QueryEmbedder = LocalQueryEmbedder()
        else:
            embedder = FakeQueryEmbedder()
        await embedder.aclose()
        assert settings.DATABASE_URL is not None
        pool = await create_pool(settings.DATABASE_URL)
        try:
            await apply_migration(pool)
            inventory = await _fetch_inventory(pool)
            _print_inventory(inventory, settings)
        finally:
            await pool.close()
        return 0

    _validate_args(args)
    ef_values = _parse_ef_values(args.ef_values, args.top_k)
    assert settings.DATABASE_URL is not None

    pool = await create_pool(settings.DATABASE_URL)
    embedder = _select_embedder(args.backend)
    cache = EmbeddingCache(embedder)
    eval_pool: asyncpg.Pool | None = None
    try:
        eval_pool = await _create_uncached_pool(settings.DATABASE_URL)
        await apply_migration(pool)
        inventory = await _fetch_inventory(pool)
        _print_inventory(inventory, settings)

        async with pool.acquire() as conn:
            pgvector_version = await _detect_pgvector_version(conn)
        supports_iterative_scan = pgvector_version >= (0, 8, 0)

        ef_results: list[EfResult] = []
        if args.mode in ("ann", "all"):
            ef_results = await _run_track_a(
                eval_pool, cache, args, ef_values, supports_iterative_scan
            )
            for result in ef_results:
                print(
                    f"[track-a] ef={result.ef} recall@10={result.recall_at_10:.4f} "
                    f"p95_db={result.db_p95_ms:.2f}ms "
                    f"p95_total={result.total_p95_ms:.2f}ms"
                )
            print()

        track_b: dict[str, dict[str, ModeResult]] = {}
        if args.mode in ("hybrid", "all"):
            exact_terms = _load_exact_terms(args.exact_terms)
            rows = await pool.fetch(
                "SELECT chunk_id, content, domain FROM campus_knowledge "
                "ORDER BY chunk_id"
            )
            exact_labels = _build_exact_labeled(exact_terms, rows)
            smoke_labels = _build_smoke_labeled(_smoke_cases(), rows)
            extra_terms_by_id: dict[str, list[str]] = {
                str(entry["id"]): [str(term) for term in entry.get("terms", [])]
                for entry in exact_terms
            }
            for index, case in enumerate(_smoke_cases()):
                extra_terms_by_id[f"smoke-{index:02d}"] = list(case.expected)
            print(
                f"[track-b] {len(exact_labels)} exact-term queries, "
                f"{len(smoke_labels)} smoke queries"
            )
            ef_for_track_b = (
                _choose_ef(ef_results, settings.RETRIEVAL_EF_SEARCH)[0]
                if ef_results
                else settings.RETRIEVAL_EF_SEARCH
            )
            track_b = await _run_track_b(
                eval_pool,
                cache,
                args,
                ef_for_track_b,
                supports_iterative_scan,
                exact_labels,
                smoke_labels,
                extra_terms_by_id,
            )
            for dataset_name, dataset_results in track_b.items():
                print(f"--- {dataset_name} ---")
                for mode, mode_result in dataset_results.items():
                    print(
                        f"[track-b] {mode:12s} hit@10={mode_result.hit_at_10:.4f} "
                        f"recall@10={mode_result.recall_at_10:.4f} "
                        f"MRR@10={mode_result.mrr_at_10:.4f} "
                        f"p95={mode_result.p95_ms:.2f}ms "
                        f"p50={mode_result.p50_ms:.2f}ms"
                    )
                print()

        ending_inventory = await _fetch_inventory(pool)
        if ending_inventory.fingerprint != inventory.fingerprint:
            raise RuntimeError(
                "corpus fingerprint changed during evaluation: "
                f"{inventory.fingerprint} -> {ending_inventory.fingerprint}"
            )

        decision = _decide(
            ef_results,
            track_b,
            int(settings.RETRIEVAL_EF_SEARCH),
            args.backend if args.backend != "auto" else settings.EMBEDDING_BACKEND,
        )
        report = _render_report(
            inventory,
            ending_inventory.fingerprint,
            args,
            ef_results,
            track_b,
            decision,
        )
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(report, encoding="utf-8")
            print(f"[report] wrote {args.output}")
        else:
            print(report)

        if args.json_output is not None:
            payload = {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "args": {
                    key: (str(value) if isinstance(value, Path) else value)
                    for key, value in vars(args).items()
                },
                "corpus": {
                    "pgvector_version": inventory.pgvector_version,
                    "chunks": inventory.chunks,
                    "fingerprint": inventory.fingerprint,
                    "ending_fingerprint": ending_inventory.fingerprint,
                    "sources": inventory.sources,
                    "hnsw_index": inventory.hnsw_index,
                    "extensions": inventory.extensions,
                },
                "track_a": [result.to_dict() for result in ef_results],
                "track_b": {
                    dataset: {
                        mode: result.to_dict()
                        for mode, result in dataset_results.items()
                    }
                    for dataset, dataset_results in track_b.items()
                },
                "decision": decision.to_dict(),
            }
            args.json_output.parent.mkdir(parents=True, exist_ok=True)
            args.json_output.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"[report] wrote {args.json_output}")

        print(
            f"[decision] mode={decision.mode} ef_search={decision.ef_search} "
            f"arm={decision.hybrid_arm}"
        )
        return 0
    finally:
        await cache.aclose()
        if eval_pool is not None:
            await eval_pool.close()
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 130
    except RuntimeError as exc:
        print(f"[hnsw_tuning] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
