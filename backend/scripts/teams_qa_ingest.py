"""Load reviewed past internship Q&A pairs (Teams export, task 2.15) into the KB.

Task 2.16 (#178). Run from ``backend/`` (or in the backend container)::

    python scripts/teams_qa_ingest.py --input /path/outside/git/teams_qa.jsonl
    python scripts/teams_qa_ingest.py --input ... --dry-run
    python scripts/teams_qa_ingest.py --input ... --replace
    python scripts/teams_qa_ingest.py --input ... --include-truncated

Rules, privacy and the stored format are in ``app/ingestion/teams_qa.py`` and
``docs/teams_qa_ingest.md``. The only model used is the local bge-m3 embedder
(set ``HF_HUB_OFFLINE=1`` once it is cached); nothing is sent to the LLM.
Output and logs contain record counts and ids only, never question or answer
text.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402
from app.ingestion.teams_qa import (  # noqa: E402
    TeamsQaInputError,
    TeamsQaSummary,
    dry_run_records,
    ingest_records,
    read_jsonl,
)

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="teams_qa_ingest",
        description=(
            "Embed reviewed, answered, index-split Teams Q&A pairs with bge-m3 "
            "and upsert them into campus_knowledge (source_type='teams_qa')."
        ),
    )
    parser.add_argument(
        "--input", required=True, type=Path, help="JSONL export from task 2.15."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count what would be indexed or skipped; no model, no database.",
    )
    parser.add_argument(
        "--include-truncated",
        action="store_true",
        help="Also index records whose reply thread was truncated (off by default).",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Delete every Teams Q&A row (and no other row) before loading.",
    )
    return parser


async def _real_run(args: argparse.Namespace, records: list) -> TeamsQaSummary:
    # Imported lazily so --dry-run needs neither the model nor a database.
    from app.ingestion.chunker import BgeM3Tokenizer
    from app.ingestion.embedder import BgeM3Embedder
    from app.ingestion.store import create_pool, migrate_database

    if settings.DATABASE_URL is None:
        raise RuntimeError("DATABASE_URL is not configured")
    await migrate_database(settings.DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL)
    try:
        return await ingest_records(
            records,
            pool=pool,
            embedder=BgeM3Embedder(),
            tokenizer=BgeM3Tokenizer(),
            include_truncated=args.include_truncated,
            replace=args.replace,
            batch_size=settings.EMBED_BATCH_SIZE,
        )
    finally:
        await pool.close()


def run_cli(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        records = read_jsonl(args.input)
    except TeamsQaInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if args.dry_run:
        summary = dry_run_records(records, include_truncated=args.include_truncated)
    else:
        summary = asyncio.run(_real_run(args, records))
    print("\n".join(summary.lines()))
    return EXIT_OK


if __name__ == "__main__":
    logging.basicConfig(level=settings.LOG_LEVEL, format="%(message)s")
    sys.exit(run_cli())
