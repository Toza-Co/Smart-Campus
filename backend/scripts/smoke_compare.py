"""Run a fixed query set and save the top-k, so re-ingests can be diffed.

Put at backend/scripts/smoke_compare.py, queries at backend/data/smoke_queries.json.

    python -m scripts.smoke_compare -o /tmp/smoke_after.txt
    diff /tmp/smoke_before.txt /tmp/smoke_after.txt

Each query may set:

* ``expect``: pass when *any* substring appears (legacy behaviour).
* ``expect_all``: pass only when *every* substring appears in the *same* chunk.
* ``max_rank``: only ranks 1..N count (default: ``--top-k``).

The rank of the first qualifying hit is printed so a regression from rank 1 to
rank 4 is visible.  ``expect_all`` is stricter: a query cannot pass by finding
different strings in different chunks.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.ingestion.store import create_pool  # noqa: E402
from app.services.retrieval import build_retrieval_service  # noqa: E402

DEFAULT_QUERIES = BACKEND_DIR / "data" / "smoke_queries.json"


def _preview(text: str, n: int = 110) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= n else flat[: n - 3] + "..."


def _match_rank(
    chunks: list,
    *,
    expect: list[str],
    expect_all: list[str],
    max_rank: int,
) -> int | None:
    """Return the 1-based rank of the first qualifying chunk, or ``None``.

    ``expect_all`` requires every substring in the *same* chunk.  ``expect``
    keeps the older any-of semantics.  Only the first ``max_rank`` chunks are
    considered.
    """
    for rank, chunk in enumerate(chunks[:max_rank], 1):
        text = chunk.content.lower()
        if expect_all:
            if all(e.lower() in text for e in expect_all):
                return rank
        elif expect and any(e.lower() in text for e in expect):
            return rank
    return None


async def run(args: argparse.Namespace) -> int:
    queries = json.loads(args.queries.read_text(encoding="utf-8"))
    assert settings.DATABASE_URL is not None
    pool = await create_pool(settings.DATABASE_URL)
    service = build_retrieval_service(pool)
    lines: list[str] = []
    passed = failed = 0
    try:
        for item in queries:
            chunks = await service.search(
                item["q"],
                domain=item.get("domain"),
                department=item.get("department"),
                top_k=args.top_k,
            )
            expect = item.get("expect", [])
            expect_all = item.get("expect_all", [])
            max_rank = min(item.get("max_rank", args.top_k), args.top_k)
            rank = _match_rank(
                chunks,
                expect=expect,
                expect_all=expect_all,
                max_rank=max_rank,
            )
            if expect or expect_all:
                status = f"PASS@{rank}" if rank else "FAIL"
                passed += bool(rank)
                failed += not rank
            else:
                status = "-"
            lines.append(f"[{status}] {item['q']}")
            for i, c in enumerate(chunks, 1):
                lines.append(
                    f"   {i}. {c.score:.4f} {c.chunk_id} "
                    f"p{c.page_start}-{c.page_end} | {_preview(c.content)}"
                )
            lines.append("")
    finally:
        await pool.close()

    lines.append(f"SUMMARY pass={passed} fail={failed} total={len(queries)}")
    out = "\n".join(lines) + "\n"
    if args.output:
        args.output.write_text(out, encoding="utf-8")
    print(out)
    return 1 if failed else 0


def main() -> int:
    p = argparse.ArgumentParser(prog="smoke_compare")
    p.add_argument("-q", "--queries", type=Path, default=DEFAULT_QUERIES)
    p.add_argument("-o", "--output", type=Path, default=None)
    p.add_argument("--top-k", type=int, default=5)
    return asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
