"""CLI smoke-test and benchmark utility for the Smart Campus retrieval service.

Usage (from repository root or ``backend/``)::

    python backend/scripts/retrieval_smoke.py --query "industrial training hours"
    python backend/scripts/retrieval_smoke.py --query "الساعات المعتمدة للتخرج" \\
        --domain advising --top-k 5
    python backend/scripts/retrieval_smoke.py --benchmark
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
from pathlib import Path
from typing import cast

# Ensure ``app.*`` is importable when run directly as a script.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.ingestion.store import apply_migration, create_pool  # noqa: E402
from app.services.embedding_client import (  # noqa: E402
    FakeQueryEmbedder,
    LocalQueryEmbedder,
    QueryEmbedder,
    get_embedder,
)
from app.services.retrieval import DomainName, RetrievalService  # noqa: E402

_BENCHMARK_QUERIES: tuple[tuple[str, DomainName | None], ...] = (
    (
        "What is the total number of credit hours required for graduation in CS?",
        "advising",
    ),
    ("كم عدد الساعات المعتمدة المطلوبة للتخرج في برنامج علوم الحاسب؟", "advising"),
    (
        "What are the specialization tracks in the Computer Science program?",
        "advising",
    ),
    ("ما هي التخصصات المتاحة في برنامج علوم الحاسب؟", "advising"),
    ("What is the minimum GPA required to graduate?", "advising"),
    ("ما هو الحد الأدنى للمعدل التراكمي للتخرج؟", "advising"),
    ("Rules for academic probation and dismissal", "advising"),
    ("ما هي قواعد الإنذار الأكاديمي والفصل من البرنامج؟", "advising"),
    ("Maximum and minimum credit hours per semester", "advising"),
    ("الحد الأقصى والحد الأدنى لعدد الساعات المسجلة في الفصل الدراسي", "advising"),
    ("Grading scale and grade point values", "advising"),
    ("نظام التقديرات والنقاط في اللائحة الداخلية", "advising"),
    ("Course withdrawal and drop rules", "advising"),
    ("شروط الانسحاب من المقرر الدراسي", "advising"),
    ("Graduation project requirements and prerequisites", "advising"),
    ("متطلبات مشروع التخرج في علوم الحاسب", "advising"),
    ("Attendance policy and deprivation from final exam", "advising"),
    ("نسبة الحضور المطلوبة والحرمان من دخول الامتحان النهائي", "advising"),
    ("Summer semester registration credit limit", "advising"),
    ("عدد الساعات المسموح بتسجيلها في الفصل الصيفي", "advising"),
    (
        "How many hours are required for COMM401 and CSCI490 external courses?",
        "internships",
    ),
    (
        "كم عدد الساعات المطلوبة للتدريب الخارجي في مقررات COMM401 و CSCI490؟",
        "internships",
    ),
    ("Duration of industrial training internship", "internships"),
    ("ما هي مدة التدريب الصناعي المطلوبة للطلاب؟", "internships"),
    ("Research internship requirements and duration", "internships"),
    ("شروط ومدى التدريب البحثي تحت إشراف المشرف الأكاديمي", "internships"),
    ("Phases of internship approval and required report templates", "internships"),
    ("مراحل اعتماد التدريب الصيفي والنماذج المطلوبة", "internships"),
    ("External course platforms accepted for internship credit", "internships"),
    ("ما هي منصات الدورات الخارجية المعتمدة كبديل للتدريب الصناعي؟", "internships"),
    ("Biomedical Informatics BMD490 external course hours", "internships"),
    ("Artificial Intelligence AIS390 and AIS490 internship rules", "internships"),
)


def _preview(text: str, max_chars: int = 160) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 3] + "..."


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * (pct / 100.0)
    lower = int(k)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = k - lower
    return sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="retrieval_smoke",
        description="Run a single retrieval query or benchmark p50/p95 latencies.",
    )
    parser.add_argument("--query", type=str, default=None, help="Search query string.")
    parser.add_argument(
        "--domain",
        choices=["advising", "internships"],
        default=None,
        help="Optional domain filter.",
    )
    parser.add_argument(
        "--department", type=str, default=None, help="Optional department filter."
    )
    parser.add_argument(
        "--academic-year",
        type=str,
        default=None,
        help="Optional academic year filter.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=5,
        help="Maximum number of chunks to return (default: 5).",
    )
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="Run cold + warm latency benchmark (5 warmup + 100 timed runs).",
    )
    parser.add_argument(
        "--backend",
        choices=["auto", "fake", "local", "both"],
        default="auto",
        help="Embedder backend selection for smoke/benchmark runs (default: auto).",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=100,
        help="Number of timed steady-state runs in --benchmark mode (default: 100).",
    )
    return parser


def _select_single_embedder(backend_flag: str) -> QueryEmbedder:
    if backend_flag == "fake":
        return FakeQueryEmbedder()
    if backend_flag == "local":
        return LocalQueryEmbedder()
    return get_embedder()


async def _run_single_query(args: argparse.Namespace) -> int:
    assert settings.DATABASE_URL is not None
    pool = await create_pool(settings.DATABASE_URL)
    try:
        await apply_migration(pool)
        embedder = _select_single_embedder(args.backend)
        service = RetrievalService(pool=pool, embedder=embedder, app_settings=settings)
        domain = cast(DomainName | None, args.domain)
        result = await service.search_with_timings(
            args.query,
            domain=domain,
            department=args.department,
            academic_year=args.academic_year,
            top_k=args.top_k,
        )
        print(
            f"Query: {args.query!r} | domain={args.domain} "
            f"department={args.department} academic_year={args.academic_year} "
            f"top_k={args.top_k}"
        )
        print(
            f"Timings: embed={result.embed_ms:.2f}ms "
            f"db={result.db_ms:.2f}ms total={result.total_ms:.2f}ms "
            f"(returned {len(result.chunks)} chunk(s))\n"
        )
        if not result.chunks:
            print("No matching chunks found.")
            return 0

        for rank, chunk in enumerate(result.chunks, start=1):
            print(
                f"[{rank}] score={chunk.score:.4f} | source={chunk.source_file} | "
                f"section={chunk.section} | lang={chunk.language} | "
                f"domain={chunk.domain} | dept={chunk.department} | "
                f"year={chunk.academic_year}"
            )
            print(f"    preview: {_preview(chunk.content, 160)}")
        return 0
    finally:
        await pool.close()


async def _benchmark_backend(
    pool,
    name: str,
    embedder: QueryEmbedder,
    *,
    warmup_runs: int = 5,
    timed_runs: int = 100,
    top_k: int = 5,
) -> dict[str, float]:
    service = RetrievalService(pool=pool, embedder=embedder, app_settings=settings)

    # Cold first query (includes model load for LocalQueryEmbedder)
    first_q, first_dom = _BENCHMARK_QUERIES[0]
    cold = await service.search_with_timings(first_q, domain=first_dom, top_k=top_k)

    # Warm-up runs (discarded)
    for i in range(warmup_runs):
        q, dom = _BENCHMARK_QUERIES[(i + 1) % len(_BENCHMARK_QUERIES)]
        await service.search_with_timings(q, domain=dom, top_k=top_k)

    embed_times: list[float] = []
    db_times: list[float] = []
    total_times: list[float] = []

    for i in range(timed_runs):
        q, dom = _BENCHMARK_QUERIES[i % len(_BENCHMARK_QUERIES)]
        res = await service.search_with_timings(q, domain=dom, top_k=top_k)
        embed_times.append(res.embed_ms)
        db_times.append(res.db_ms)
        total_times.append(res.total_ms)

    embed_sorted = sorted(embed_times)
    db_sorted = sorted(db_times)
    total_sorted = sorted(total_times)

    stats = {
        "cold_embed_ms": cold.embed_ms,
        "cold_db_ms": cold.db_ms,
        "cold_total_ms": cold.total_ms,
        "embed_p50_ms": _percentile(embed_sorted, 50),
        "embed_p95_ms": _percentile(embed_sorted, 95),
        "embed_mean_ms": statistics.mean(embed_times),
        "db_p50_ms": _percentile(db_sorted, 50),
        "db_p95_ms": _percentile(db_sorted, 95),
        "db_mean_ms": statistics.mean(db_times),
        "total_p50_ms": _percentile(total_sorted, 50),
        "total_p95_ms": _percentile(total_sorted, 95),
        "total_mean_ms": statistics.mean(total_times),
    }

    print(f"=== Benchmark: {name} (warmup={warmup_runs}, timed={timed_runs}) ===")
    print(
        f"  Cold 1st query : embed={stats['cold_embed_ms']:.2f}ms "
        f"db={stats['cold_db_ms']:.2f}ms total={stats['cold_total_ms']:.2f}ms"
    )
    print(
        f"  Warm Embed     : p50={stats['embed_p50_ms']:.2f}ms "
        f"p95={stats['embed_p95_ms']:.2f}ms mean={stats['embed_mean_ms']:.2f}ms"
    )
    print(
        f"  Warm DB        : p50={stats['db_p50_ms']:.2f}ms "
        f"p95={stats['db_p95_ms']:.2f}ms mean={stats['db_mean_ms']:.2f}ms"
    )
    print(
        f"  Warm Total     : p50={stats['total_p50_ms']:.2f}ms "
        f"p95={stats['total_p95_ms']:.2f}ms mean={stats['total_mean_ms']:.2f}ms\n"
    )
    await embedder.aclose()
    return stats


async def _run_benchmark(args: argparse.Namespace) -> int:
    assert settings.DATABASE_URL is not None
    pool = await create_pool(settings.DATABASE_URL)
    try:
        await apply_migration(pool)
        total_chunks = await pool.fetchval("SELECT count(*) FROM campus_knowledge")
        ext_ver = await pool.fetchval(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        )
        print(
            f"Corpus chunks: {total_chunks} | pgvector: {ext_ver} | "
            f"ef_search: {settings.RETRIEVAL_EF_SEARCH} | "
            f"distinct queries: {len(_BENCHMARK_QUERIES)}\n"
        )
        if args.backend in ("auto", "fake", "both"):
            await _benchmark_backend(
                pool,
                "fake (FakeQueryEmbedder)",
                FakeQueryEmbedder(),
                warmup_runs=5,
                timed_runs=args.runs,
                top_k=args.top_k,
            )
        if args.backend in ("auto", "local", "both"):
            try:
                await _benchmark_backend(
                    pool,
                    "local (LocalQueryEmbedder - BAAI/bge-m3 CPU)",
                    LocalQueryEmbedder(),
                    warmup_runs=5,
                    timed_runs=args.runs,
                    top_k=args.top_k,
                )
            except Exception as exc:  # noqa: BLE001
                print(
                    f"[benchmark] skipped local BAAI/bge-m3 benchmark "
                    f"(model unavailable locally): {exc}"
                )
                if args.backend == "local":
                    return 1
        return 0
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.benchmark:
        return asyncio.run(_run_benchmark(args))
    if not args.query:
        parser.error("either --query or --benchmark is required")
    return asyncio.run(_run_single_query(args))


if __name__ == "__main__":
    sys.exit(main())
