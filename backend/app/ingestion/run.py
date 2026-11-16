"""Ingestion CLI: split parsed text into chunks, embed, and upsert into Postgres.

Usage (from ``backend/``)::

    python -m app.ingestion.run --input data/extracted --domain advising
    python -m app.ingestion.run --input data/extracted --domain internships \\
        --department CS --academic-year 2024-2025 --dry-run

Metadata defaults come from the CLI flags and may be overridden by an optional
``<filename>.meta.json`` sidecar next to each source file.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import settings
from app.ingestion.chunker import BgeM3Tokenizer, TokenCounter, chunk_text
from app.ingestion.embedder import Embedder, assert_embedding_dim
from app.ingestion.normalize import detect_language, normalize_text
from app.ingestion.store import (
    ChunkRecord,
    KnowledgeStore,
    chunk_id,
    content_hash,
)
import re

logger = logging.getLogger("smartcampus.ingest")

_DOMAINS = ("advising", "internships")
_TEXT_SUFFIXES = (".md", ".txt")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
_FRONTMATTER_RE = re.compile(r"\A---\nsource_file:.*?\n---\n\n?", re.DOTALL)

# Bump when the embedder, its normalization, or the way a vector is derived
# changes.  It is part of ``record_hash`` so every stored row is re-embedded
# automatically instead of silently keeping a stale vector.
EMBED_TEXT_VERSION = "2"


def record_hash(content: str, embedding_text: str) -> str:
    """Hash everything that determines the stored vector.

    A content-only hash misses a change to ``Chunk.embedding_text`` (the
    label-hoisting logic), so the pipeline would mark every row "unchanged"
    and keep stale vectors.  This digest covers the chunk body, the text that
    is actually embedded, and ``EMBED_TEXT_VERSION``.
    """
    return content_hash(
        f"{EMBED_TEXT_VERSION}\x00{content}\x00{embedding_text}"
    )


def read_source_text(path: Path) -> str:
    """Read a source file, dropping the extractor's YAML frontmatter."""
    return _FRONTMATTER_RE.sub("", path.read_text(encoding="utf-8"), count=1)


@dataclass
class FileMetadata:
    """Resolved metadata for one source file."""

    domain: str
    department: str | None
    academic_year: str | None


@dataclass
class LanguageCounts:
    """Per-language chunk tallies for the run report."""

    ar: int = 0
    en: int = 0
    mixed: int = 0

    def add(self, language: str) -> None:
        if language in ("ar", "en", "mixed"):
            setattr(self, language, getattr(self, language) + 1)

    def as_dict(self) -> dict[str, int]:
        return {"ar": self.ar, "en": self.en, "mixed": self.mixed}


@dataclass
class RunStats:
    """Aggregate counters for a run (real or dry)."""

    files_processed: int = 0
    files_failed: int = 0
    chunks_total: int = 0
    chunks_embedded: int = 0
    chunks_skipped: int = 0
    chunks_pruned: int = 0
    tokens_total: int = 0
    languages: LanguageCounts = field(default_factory=LanguageCounts)
    failures: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# CLI parsing
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    """Construct the ingestion CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="app.ingestion.run",
        description="Chunk parsed text files, embed with bge-m3, and upsert "
        "into campus_knowledge.",
    )
    parser.add_argument(
        "-i", "--input", required=True, type=Path, help="Directory of .md/.txt files."
    )
    parser.add_argument(
        "--domain",
        choices=list(_DOMAINS),
        default=None,
        help="Knowledge domain (required unless provided via a sidecar).",
    )
    parser.add_argument("--department", default=None, help="Department tag.")
    parser.add_argument("--academic-year", default=None, help="e.g. 2024-2025.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chunk and report only; write nothing and load no embedding model.",
    )
    parser.add_argument(
        "--no-prune",
        action="store_true",
        help="Do not delete stale chunks when a document shrinks.",
    )
    parser.add_argument(
        "--force-reembed",
        action="store_true",
        help="Re-embed every chunk even when its content hash is unchanged.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Embedding batch size (default: EMBED_BATCH_SIZE).",
    )
    return parser


# --------------------------------------------------------------------------- #
# File discovery & metadata
# --------------------------------------------------------------------------- #
def discover_files(input_dir: Path) -> list[Path]:
    """Return the ingestible files in ``input_dir``, sorted for determinism."""
    if not input_dir.is_dir():
        raise FileNotFoundError(f"input directory not found: {input_dir}")
    files = [
        p
        for p in sorted(input_dir.iterdir())
        if p.is_file() and p.suffix.lower() in _TEXT_SUFFIXES
    ]
    return files


def resolve_file_metadata(
    input_dir: Path,
    path: Path,
    domain_flag: str | None,
    department_flag: str | None,
    academic_year_flag: str | None,
) -> FileMetadata:
    """Merge CLI flag defaults with an optional ``<filename>.meta.json`` sidecar."""
    domain = domain_flag
    department = department_flag
    academic_year = academic_year_flag

    sidecar = path.with_name(path.name + ".meta.json")
    if sidecar.is_file():
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"sidecar {sidecar.name!r} must be a JSON object")
        if "domain" in data:
            domain = data["domain"]
        if "department" in data:
            department = data["department"]
        if "academic_year" in data:
            academic_year = data["academic_year"]

    if domain is None:
        raise ValueError(
            f"missing 'domain' for {path.name!r}: pass --domain or set it in "
            "the sidecar"
        )
    if domain not in _DOMAINS:
        raise ValueError(
            f"invalid domain {domain!r} for {path.name!r}: must be one of "
            f"{_DOMAINS}"
        )
    return FileMetadata(
        domain=domain,
        department=department,
        academic_year=academic_year,
    )


# --------------------------------------------------------------------------- #
# Core ingestion
# --------------------------------------------------------------------------- #
def _embed_batched(
    embedder: Embedder, texts: list[str], batch_size: int
) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        batch_vectors = embedder.embed(batch)
        for vector in batch_vectors:
            assert_embedding_dim(vector, embedder.dim)
        vectors.extend(batch_vectors)
    return vectors


def _build_records(
    source_file: str,
    metadata: FileMetadata,
    tokenizer: TokenCounter,
    text: str,
) -> tuple[list[ChunkRecord], list[tuple[int, str]]]:
    """Chunk ``text`` and build records. Returns ``(records, to_embed)`` where
    ``to_embed`` is a list of ``(record_index, normalized_text)`` pairs for
    chunks that still need an embedding (assigned by the caller after hashing
    existing rows)."""
    chunks = chunk_text(
        text,
        tokenizer,
        chunk_tokens=settings.CHUNK_TOKENS,
        overlap_tokens=settings.CHUNK_OVERLAP_TOKENS,
        max_tokens=settings.CHUNK_MAX_TOKENS,
    )
    records: list[ChunkRecord] = []
    to_embed: list[tuple[int, str]] = []
    for chunk in chunks:
        cid = chunk_id(source_file, chunk.index)
        records.append(
            ChunkRecord(
                chunk_id=cid,
                domain=metadata.domain,
                department=metadata.department,
                academic_year=metadata.academic_year,
                source_file=source_file,
                chunk_index=chunk.index,
                content=chunk.content,
                content_hash=record_hash(chunk.content, chunk.embedding_text),
                language=detect_language(chunk.content),
                token_count=chunk.token_count,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                embedding=None,
            )
        )
        to_embed.append((len(records) - 1, normalize_text(chunk.embedding_text)))
    return records, to_embed


async def dry_run(
    input_dir: Path,
    *,
    domain: str | None,
    department: str | None,
    academic_year: str | None,
    tokenizer: TokenCounter,
) -> RunStats:
    """Chunk and validate every file without touching the DB or a model."""
    stats = RunStats()
    for path in discover_files(input_dir):
        rel = path.relative_to(input_dir).as_posix()
        try:
            resolve_file_metadata(input_dir, path, domain, department, academic_year)
            text = read_source_text(path)
            chunks = chunk_text(
                text,
                tokenizer,
                chunk_tokens=settings.CHUNK_TOKENS,
                overlap_tokens=settings.CHUNK_OVERLAP_TOKENS,
                max_tokens=settings.CHUNK_MAX_TOKENS,
            )
            lang_counts = LanguageCounts()
            file_tokens = 0
            for chunk in chunks:
                lang_counts.add(detect_language(chunk.content))
                file_tokens += chunk.token_count
            stats.files_processed += 1
            stats.chunks_total += len(chunks)
            stats.tokens_total += file_tokens
            stats.languages.ar += lang_counts.ar
            stats.languages.en += lang_counts.en
            stats.languages.mixed += lang_counts.mixed
            logger.info(
                "%s: %d chunks, %d tokens, languages=%s",
                rel,
                len(chunks),
                file_tokens,
                lang_counts.as_dict(),
            )
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the rest
            stats.files_failed += 1
            stats.failures.append(f"{rel}: {exc}")
            logger.error("failed to process %s: %s", rel, exc)
    return stats


async def ingest(
    input_dir: Path,
    *,
    domain: str | None,
    department: str | None,
    academic_year: str | None,
    store: KnowledgeStore,
    tokenizer: TokenCounter,
    embedder: Embedder,
    prune: bool,
    batch_size: int,
    force_reembed: bool = False,
) -> RunStats:
    """Full ingestion: chunk, embed changed chunks, and upsert into Postgres."""
    stats = RunStats()
    for path in discover_files(input_dir):
        rel = path.relative_to(input_dir).as_posix()
        try:
            metadata = resolve_file_metadata(
                input_dir, path, domain, department, academic_year
            )
            text = read_source_text(path)
            records, to_embed = _build_records(rel, metadata, tokenizer, text)

            existing = await store.load_existing_hashes(rel)
            pending_records: list[int] = []
            pending_texts: list[str] = []
            for idx, normalized in to_embed:
                record = records[idx]
                if force_reembed or existing.get(record.chunk_id) != record.content_hash:
                    pending_records.append(idx)
                    pending_texts.append(normalized)

            vectors = _embed_batched(embedder, pending_texts, batch_size)
            for idx, vector in zip(pending_records, vectors):
                records[idx].embedding = vector

            result = await store.upsert_file(
                records,
                source_file=rel,
                prune=prune,
                new_chunk_count=len(records),
            )

            stats.files_processed += 1
            stats.chunks_total += len(records)
            stats.chunks_embedded += result.embedded
            stats.chunks_skipped += result.unchanged
            stats.chunks_pruned += result.pruned
            for record in records:
                stats.tokens_total += record.token_count
                stats.languages.add(record.language)
            logger.info(
                "%s: %d chunks (%d embedded, %d unchanged, %d pruned)",
                rel,
                len(records),
                result.embedded,
                result.unchanged,
                result.pruned,
            )
        except Exception as exc:  # noqa: BLE001 - log & continue; summarize at end
            stats.files_failed += 1
            stats.failures.append(f"{rel}: {exc}")
            logger.error("failed to process %s: %s", rel, exc)
    return stats


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def print_report(stats: RunStats, elapsed: float, dry_run: bool) -> None:
    """Print a human-readable summary of the run."""
    mode = "DRY RUN" if dry_run else "INGEST"
    print(f"\n=== {mode} REPORT ===")
    print(f"  files processed : {stats.files_processed}")
    if stats.files_failed:
        print(f"  files failed    : {stats.files_failed}")
    print(f"  chunks total    : {stats.chunks_total}")
    if not dry_run:
        print(f"  chunks embedded : {stats.chunks_embedded}")
        print(f"  chunks skipped  : {stats.chunks_skipped}")
        print(f"  chunks pruned   : {stats.chunks_pruned}")
    print(f"  total tokens    : {stats.tokens_total}")
    print(
        "  languages       : ar={} en={} mixed={}".format(
            stats.languages.ar, stats.languages.en, stats.languages.mixed
        )
    )
    print(f"  elapsed         : {elapsed:.2f}s")
    if stats.failures:
        print("\nFailures:")
        for failure in stats.failures:
            print(f"  - {failure}")


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #
def run_cli(argv: list[str] | None = None) -> int:
    """Parse args and dispatch to a dry run or a full ingestion run."""
    args = build_parser().parse_args(argv)
    batch_size = (
        args.batch_size if args.batch_size is not None else settings.EMBED_BATCH_SIZE
    )

    start = time.perf_counter()
    tokenizer: TokenCounter = BgeM3Tokenizer()

    if args.dry_run:
        stats = asyncio.run(
            dry_run(
                args.input,
                domain=args.domain,
                department=args.department,
                academic_year=args.academic_year,
                tokenizer=tokenizer,
            )
        )
        print_report(stats, time.perf_counter() - start, dry_run=True)
        return EXIT_FAILURE if stats.files_failed else EXIT_OK

    # Real run requires a live database.
    async def _real_run() -> RunStats:
        # Imported lazily so --dry-run never needs an embedder or store.
        from app.ingestion.embedder import BgeM3Embedder
        from app.ingestion.store import create_pool, migrate_database

        assert settings.DATABASE_URL is not None
        await migrate_database(settings.DATABASE_URL)
        pool = await create_pool(settings.DATABASE_URL)
        try:
            store = KnowledgeStore(pool)
            return await ingest(
                args.input,
                domain=args.domain,
                department=args.department,
                academic_year=args.academic_year,
                store=store,
                tokenizer=tokenizer,
                embedder=BgeM3Embedder(),
                prune=not args.no_prune,
                batch_size=batch_size,
                force_reembed=args.force_reembed,
            )
        finally:
            await pool.close()

    stats = asyncio.run(_real_run())
    print_report(stats, time.perf_counter() - start, dry_run=False)
    return EXIT_FAILURE if stats.files_failed else EXIT_OK


if __name__ == "__main__":
    logging.basicConfig(level=settings.LOG_LEVEL, format="%(message)s")
    sys.exit(run_cli())
