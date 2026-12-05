"""CLI smoke-test and benchmark utility for the Smart Campus retrieval service.

Usage (from repository root or ``backend/``)::

    python backend/scripts/retrieval_smoke.py --query "industrial training hours"
    python backend/scripts/retrieval_smoke.py --query "الساعات المعتمدة للتخرج" \\
        --domain advising --top-k 5
    python backend/scripts/retrieval_smoke.py --smoke
    python backend/scripts/retrieval_smoke.py --smoke --domain advising --top-k 3
    python backend/scripts/retrieval_smoke.py --benchmark
"""

from __future__ import annotations

import argparse
import asyncio
import re
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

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


@dataclass(frozen=True)
class SmokeCase:
    """One retrieval smoke check with the terms its results must contain."""

    query: str
    domain: DomainName
    expected: tuple[str, ...]


_INTERNSHIPS_SMOKE_CASES: tuple[SmokeCase, ...] = (
    SmokeCase(
        "How many hours must a student commit to the COMM401 external course?",
        "internships",
        ("120", "COMM401"),
    ),
    SmokeCase(
        "How many hours are required for CSCI490 external courses?",
        "internships",
        ("80", "CSCI490"),
    ),
    SmokeCase(
        "What are the requirements for the BMD490 external course?",
        "internships",
        ("BMD490", "120", "certificate"),
    ),
    SmokeCase(
        "Can AIS390 and AIS490 both be taken as external courses?",
        "internships",
        ("AIS390", "AIS490", "not both"),
    ),
    SmokeCase(
        "How long is the internship presentation and what should it include?",
        "internships",
        ("15-minute", "presentation"),
    ),
    SmokeCase(
        "What must be submitted after industrial training?",
        "internships",
        ("evaluation report", "student"),
    ),
    SmokeCase(
        "What reports are required after a research internship?",
        "internships",
        ("research", "evaluation report"),
    ),
    SmokeCase(
        "Who approves the internship request?",
        "internships",
        ("ITCS Training", "Committee"),
    ),
    SmokeCase(
        "When should course registration be finalized?",
        "internships",
        ("registration", "semester"),
    ),
    SmokeCase(
        "What are the durations of the internship courses?",
        "internships",
        ("1 month", "2 months"),
    ),
    SmokeCase(
        "Which platforms are accepted for external courses?",
        "internships",
        ("Udacity", "Coursera"),
    ),
    SmokeCase(
        "What does the examination committee evaluate?",
        "internships",
        ("examination committee", "three times a year"),
    ),
    # Arabic queries against an English document: checks multilingual retrieval
    # as well as the expected facts.
    SmokeCase(
        "كم عدد الساعات المطلوبة لمقرر COMM401 الخارجي؟",
        "internships",
        ("120", "COMM401"),
    ),
    SmokeCase(
        "هل يمكن اعتبار AIS390 و AIS490 دورات خارجية في نفس الوقت؟",
        "internships",
        ("AIS390", "AIS490"),
    ),
    SmokeCase(
        "ما هي مدة العرض التقديمي للتدريب؟",
        "internships",
        ("15-minute", "presentation"),
    ),
    SmokeCase(
        "ما هي المنصات المعتمدة للدورات الخارجية؟",
        "internships",
        ("Udacity", "Coursera"),
    ),
)

# Expected terms below come from the 2025 bylaws (``bylaws_2025_*.md``).  The
# bylaws are Arabic-heavy, so several English queries still assert on Arabic
# tokens or on language-neutral numbers/codes.  These only run once the
# ``advising`` domain has been ingested; otherwise the suite is skipped.
_ADVISING_SMOKE_CASES: tuple[SmokeCase, ...] = (
    SmokeCase(
        "How many credit hours are required to graduate?",
        "advising",
        ("138",),
    ),
    SmokeCase(
        "كم عدد الساعات المعتمدة المطلوبة للتخرج؟",
        "advising",
        ("138",),
    ),
    SmokeCase(
        "What are the specialization tracks in the Computer Science program?",
        "advising",
        ("Quantum Computing",),
    ),
    SmokeCase(
        "ما هي المسارات التخصصية في برنامج علوم الحاسب؟",
        "advising",
        ("Quantum Computing",),
    ),
    SmokeCase(
        "What happens when a student's CGPA falls below 2.00?",
        "advising",
        ("2.00",),
    ),
    SmokeCase(
        "ما هي قواعد الإنذار الأكاديمي؟",
        "advising",
        ("إنذار",),
    ),
    SmokeCase(
        "What is the maximum credit load for a student with a CGPA above 3.3?",
        "advising",
        ("21",),
    ),
    SmokeCase(
        "How many hours may a student register in the summer semester?",
        "advising",
        ("6 ساعات",),
    ),
    SmokeCase(
        "What attendance percentage is required to sit the final exam?",
        "advising",
        ("75", "حضور"),
    ),
    SmokeCase(
        "What are the rules for withdrawing from a course?",
        "advising",
        ("الانسحاب",),
    ),
    SmokeCase(
        "What are the grade point values in the grading scale?",
        "advising",
        ("3.00",),
    ),
)

_SMOKE_SUITES: dict[str, tuple[SmokeCase, ...]] = {
    "advising": _ADVISING_SMOKE_CASES,
    "internships": _INTERNSHIPS_SMOKE_CASES,
}


_PREVIEW_TERM_RE = re.compile(r"[^\W_]+", re.UNICODE)
_PREVIEW_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "many",
        "much",
        "of",
        "on",
        "or",
        "the",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "هل",
        "ما",
        "هي",
        "هو",
        "في",
        "من",
        "على",
        "إلى",
        "عن",
        "مع",
        "أو",
        "التي",
        "الذي",
        "كم",
        "عدد",
        "كيف",
        "متى",
        "أين",
        "لماذا",
    }
)


def _preview(text: str, max_chars: int = 160) -> str:
    """Return a collapsed, truncated preview starting at the beginning."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 3] + "..."


def _query_preview(text: str, query: str, max_chars: int = 160) -> str:
    """Return a preview window around the most specific matching query term.

    A plain head preview often shows an overlap prefix or an unrelated
    paragraph, hiding the sentence that actually matched.  Prefer terms with
    digits/codes (``COMM401``, ``120``) over generic words, then centre the
    window on the first occurrence of that term.
    """
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed

    terms = {
        term
        for term in _PREVIEW_TERM_RE.findall(query)
        if len(term) >= 2 and term.casefold() not in _PREVIEW_STOPWORDS
    }
    if not terms:
        return _preview(collapsed, max_chars)

    folded = collapsed.casefold()
    matches: list[tuple[float, int, str]] = []
    for term in terms:
        needle = term.casefold()
        position = folded.find(needle)
        if position < 0:
            continue
        weight = len(term)
        if any(char.isdigit() for char in term):
            weight += 20
        if term.isupper():
            weight += 10
        elif any(char.isupper() for char in term):
            weight += 5
        # Penalise frequent words: "internship" is rarely the best anchor in
        # an internship document, while "approval"/"request" often is.
        score = weight / (1 + folded.count(needle))
        matches.append((score, position, term))

    if not matches:
        return _preview(collapsed, max_chars)

    # Highest-scoring term; earliest occurrence breaks ties.
    _score, position, _term = max(matches, key=lambda item: (item[0], -item[1]))
    start = max(0, position - max_chars // 3)
    end = min(len(collapsed), start + max_chars)
    if end - start < max_chars:
        start = max(0, end - max_chars)

    snippet = collapsed[start:end].strip()
    if start > 0:
        snippet = f"...{snippet}"
    if end < len(collapsed):
        snippet = f"{snippet}..."
    return snippet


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
        "--smoke",
        action="store_true",
        help="Run the retrieval smoke suites and fail on missing expected terms. "
        "Runs every ingested domain unless --domain is set.",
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
        # embed_query never loads the model itself (Task 1.7): load it first.
        await embedder.warmup()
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
            print(f"    preview: {_query_preview(chunk.content, args.query, 160)}")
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
    # embed_query never loads the model itself (Task 1.7): load it first.
    await embedder.warmup()

    # Cold first query (first encode after the model load)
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


def _missing_terms(case: SmokeCase, chunks) -> list[str]:
    """Return the expected terms absent from the retrieved chunks."""
    haystack = " ".join(chunk.content for chunk in chunks).casefold()
    return [term for term in case.expected if term.casefold() not in haystack]


async def _ingested_domains(pool: Any) -> set[str]:
    """Return the domains that currently have at least one stored chunk."""
    rows = await pool.fetch("SELECT DISTINCT domain FROM campus_knowledge")
    return {row["domain"] for row in rows if row["domain"]}


async def _run_smoke(args: argparse.Namespace) -> int:
    """Run the smoke suites whose domain is actually ingested.

    A suite with no rows in ``campus_knowledge`` is skipped rather than failed,
    so ``--smoke`` stays usable while only part of the corpus is loaded.  When
    no suite runs at all the command exits non-zero: an empty database must not
    look like a passing gate.
    """
    assert settings.DATABASE_URL is not None
    pool = await create_pool(settings.DATABASE_URL)
    embedder = _select_single_embedder(args.backend)
    try:
        await apply_migration(pool)
        await embedder.warmup()
        service = RetrievalService(pool=pool, embedder=embedder, app_settings=settings)
        ingested = await _ingested_domains(pool)
        if args.domain:
            selected = [(args.domain, _SMOKE_SUITES[args.domain])]
        else:
            selected = list(_SMOKE_SUITES.items())

        print(f"=== SMOKE: retrieval (top_k={args.top_k}) ===\n")
        passed = 0
        failed = 0
        skipped = 0
        for domain, cases in selected:
            if domain not in ingested:
                skipped += 1
                print(f"[SKIP] {domain}: no chunks ingested for this domain\n")
                continue
            print(f"--- {domain} ({len(cases)} cases) ---")
            for case in cases:
                result = await service.search_with_timings(
                    case.query,
                    domain=case.domain,
                    department=args.department,
                    academic_year=args.academic_year,
                    top_k=args.top_k,
                )
                chunks = result.chunks
                missing = _missing_terms(case, chunks)
                status = "PASS" if not missing else "FAIL"
                top = chunks[0] if chunks else None
                if top is None:
                    location = "no results"
                else:
                    location = (
                        f"{top.source_file} p{top.page_start}-{top.page_end} "
                        f"score={top.score:.4f}"
                    )
                print(f"[{status}] {case.query}\n       {location}")
                if missing:
                    failed += 1
                    print(f"       missing: {', '.join(missing)}")
                else:
                    passed += 1
            print()

        print(
            f"Smoke result: {passed} passed, {failed} failed, "
            f"{skipped} suite(s) skipped"
        )
        if passed + failed == 0:
            print("No suite ran; ingest a corpus before using --smoke as a gate.")
            return 1
        return 1 if failed else 0
    finally:
        await embedder.aclose()
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.smoke:
        return asyncio.run(_run_smoke(args))
    if args.benchmark:
        return asyncio.run(_run_benchmark(args))
    if not args.query:
        parser.error("either --query, --smoke or --benchmark is required")
    return asyncio.run(_run_single_query(args))


if __name__ == "__main__":
    sys.exit(main())
