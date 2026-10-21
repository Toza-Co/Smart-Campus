"""Tests for the ingestion CLI argument parsing, file discovery, metadata
resolution and the dry-run path (no database required)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.ingestion.chunker import TokenCounter
from app.ingestion.run import (
    build_parser,
    discover_files,
    dry_run,
    resolve_file_metadata,
    run_cli,
)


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
