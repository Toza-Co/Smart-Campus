"""Tests for the ingestion CLI argument parsing, file discovery, metadata
resolution and the dry-run path (no database required)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.ingestion.chunker import TokenCounter
from app.ingestion.embedder import FakeEmbedder
from app.ingestion.run import (
    EMBED_TEXT_VERSION,
    FileMetadata,
    _build_records,
    build_parser,
    discover_files,
    dry_run,
    ingest,
    record_hash,
    resolve_file_metadata,
    run_cli,
)
from app.ingestion.store import UpsertResult, content_hash


# --------------------------------------------------------------------------- #
# CLI / argparse
# --------------------------------------------------------------------------- #
def test_parser_parses_arguments() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "--input",
            "data",
            "--domain",
            "advising",
            "--department",
            "CS",
            "--academic-year",
            "2024-2025",
            "--no-prune",
            "--batch-size",
            "32",
        ]
    )
    assert args.input == Path("data")
    assert args.domain == "advising"
    assert args.department == "CS"
    assert args.academic_year == "2024-2025"
    assert args.no_prune is True
    assert args.batch_size == 32
    assert args.dry_run is False
    assert args.force_reembed is False


def test_parser_force_reembed_flag() -> None:
    parser = build_parser()
    args = parser.parse_args(["--input", "data", "--force-reembed"])
    assert args.force_reembed is True


def test_parser_rejects_bad_domain() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--input", "data", "--domain", "bogus"])


def test_cli_help_exits_zero() -> None:
    with pytest.raises(SystemExit) as exc:
        run_cli(["--help"])
    assert exc.value.code == 0


# --------------------------------------------------------------------------- #
# File discovery
# --------------------------------------------------------------------------- #
def test_discover_files_only_text(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    (tmp_path / "c.pdf").write_text("c", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "d.md").write_text("d", encoding="utf-8")
    files = discover_files(tmp_path)
    assert sorted(p.name for p in files) == ["a.md", "b.txt"]


# --------------------------------------------------------------------------- #
# Metadata resolution
# --------------------------------------------------------------------------- #
def test_resolve_metadata_from_flags(tmp_path: Path) -> None:
    path = tmp_path / "doc.md"
    path.write_text("hi", encoding="utf-8")
    meta = resolve_file_metadata(tmp_path, path, "advising", "CS", "2024-2025")
    assert meta.domain == "advising"
    assert meta.department == "CS"
    assert meta.academic_year == "2024-2025"


def test_resolve_metadata_sidecar_overrides(tmp_path: Path) -> None:
    path = tmp_path / "doc.md"
    path.write_text("hi", encoding="utf-8")
    (tmp_path / "doc.md.meta.json").write_text(
        '{"domain": "internships", "department": "IT"}', encoding="utf-8"
    )
    meta = resolve_file_metadata(tmp_path, path, "advising", "CS", "2023-2024")
    assert meta.domain == "internships"
    assert meta.department == "IT"
    # academic_year not in sidecar -> falls back to the flag.
    assert meta.academic_year == "2023-2024"


def test_resolve_metadata_missing_domain_raises(tmp_path: Path) -> None:
    path = tmp_path / "doc.md"
    path.write_text("hi", encoding="utf-8")
    with pytest.raises(ValueError, match="domain"):
        resolve_file_metadata(tmp_path, path, None, None, None)


def test_resolve_metadata_bad_domain_raises(tmp_path: Path) -> None:
    path = tmp_path / "doc.md"
    path.write_text("hi", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid domain"):
        resolve_file_metadata(tmp_path, path, "bogus", None, None)


# --------------------------------------------------------------------------- #
# Dry run
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_dry_run_counts(tmp_path: Path, tokenizer: TokenCounter) -> None:
    (tmp_path / "doc.md").write_text(
        "Sentence one. Sentence two. Sentence three.", encoding="utf-8"
    )
    stats = await dry_run(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2024-2025",
        tokenizer=tokenizer,
    )
    assert stats.files_processed == 1
    assert stats.files_failed == 0
    assert stats.chunks_total >= 1
    assert stats.tokens_total > 0


@pytest.mark.asyncio
async def test_dry_run_validates_without_db(
    tmp_path: Path, tokenizer: TokenCounter
) -> None:
    (tmp_path / "bad.md.meta.json").write_text(
        '{"domain": "invalid"}', encoding="utf-8"
    )
    (tmp_path / "bad.md").write_text("text", encoding="utf-8")
    stats = await dry_run(
        tmp_path,
        domain="advising",
        department=None,
        academic_year=None,
        tokenizer=tokenizer,
    )
    # The bad-domain file fails but does not abort the run.
    assert stats.files_failed == 1
    assert stats.failures


@pytest.mark.asyncio
async def test_force_reembed_reembeds_unchanged_chunks(
    tmp_path: Path, tokenizer: TokenCounter
) -> None:
    source = tmp_path / "doc.md"
    source.write_text(
        "Sentence one about the program. Sentence two about credits.",
        encoding="utf-8",
    )
    metadata = FileMetadata("advising", "CS", "2025-2026")
    records, _ = _build_records(
        "doc.md", metadata, tokenizer, source.read_text(encoding="utf-8")
    )
    existing = {record.chunk_id: record.content_hash for record in records}

    class RecordingStore:
        async def load_existing_hashes(self, source_file: str) -> dict[str, str]:
            return existing

        async def upsert_file(
            self, records, *, source_file, prune, new_chunk_count
        ) -> UpsertResult:
            embedded = sum(1 for r in records if r.embedding is not None)
            return UpsertResult(
                embedded=embedded,
                unchanged=len(records) - embedded,
                pruned=0,
            )

    embedder = FakeEmbedder()
    skipped = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2025-2026",
        store=RecordingStore(),
        tokenizer=tokenizer,
        embedder=embedder,
        prune=False,
        batch_size=8,
    )
    assert skipped.chunks_embedded == 0

    forced = await ingest(
        tmp_path,
        domain="advising",
        department="CS",
        academic_year="2025-2026",
        store=RecordingStore(),
        tokenizer=tokenizer,
        embedder=embedder,
        prune=False,
        batch_size=8,
        force_reembed=True,
    )
    assert forced.chunks_embedded == len(records)


# --------------------------------------------------------------------------- #
# Embedding-text hash (stale-vector guard)
# --------------------------------------------------------------------------- #
def test_record_hash_covers_embedding_text() -> None:
    base = record_hash("body", "Label. body")
    assert base == record_hash("body", "Label. body")
    # A change to the hoisted label changes the hash even when content is equal.
    assert base != record_hash("body", "Other label. body")
    # Content is still covered.
    assert base != record_hash("other body", "Label. body")
    # A content-only hash is not enough to detect a hoist change.
    assert base != content_hash("body")


def test_record_hash_includes_version() -> None:
    assert isinstance(EMBED_TEXT_VERSION, str) and EMBED_TEXT_VERSION
    # The version/separator is part of the digest, so plain concatenation is
    # not equivalent.
    assert record_hash("body", "body") != content_hash("bodybody")


def test_build_records_hash_changes_when_embedding_text_changes(
    tmp_path: Path, tokenizer: TokenCounter, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = (
        "| Code | Title | Credits |\n"
        "| --- | --- | --- |\n"
        "| C000 | Course 0 | 3 |\n"
        "| Pool 1 – General Pool |  |  |\n"
        "| P000 | Pool course 0 | 3 |\n"
    )
    metadata = FileMetadata("advising", "CS", "2025-2026")
    before, _ = _build_records("doc.md", metadata, tokenizer, source)

    import app.ingestion.chunker as chunker

    monkeypatch.setattr(
        chunker,
        "_embedding_label_lines",
        lambda content: ["Different hoisted label"],
    )
    after, _ = _build_records("doc.md", metadata, tokenizer, source)

    assert [r.content for r in before] == [r.content for r in after]
    assert [r.content_hash for r in before] != [r.content_hash for r in after]
