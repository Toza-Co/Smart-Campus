"""Universal PDF -> Markdown extraction CLI for the Smart Campus RAG pipeline.

Converts a single PDF or a folder of PDFs into clean Markdown files with YAML
frontmatter, ready for semantic chunking. Powered by `pdfplumber` with native
support for visual bounding-box cropping, multi-column tables, Arabic/English
bidirectional text preservation, and page-range subset extraction.

Examples (from the repository root)::

    # Single file
    python -m backend.scripts.extract_documents \\
        -i backend/data/raw/internship_handbook.pdf -d internships \\
        -o backend/data/extracted/

    # Whole folder (add -r to recurse into sub-folders)
    python -m backend.scripts.extract_documents \\
        -i backend/data/raw/advising/ -d advising -o backend/data/extracted/

    # Page range (e.g., pages 1 to 20 of a 100+ page bylaws document)
    python -m backend.scripts.extract_documents \\
        -i backend/data/raw/academic_bylaws.pdf -d bylaws \\
        --start-page 1 --end-page 20

Inside the backend container (working dir ``/app``)::

    python -m scripts.extract_documents -i data/raw/advising/ -d advising

Exit codes:
    0  every document was extracted successfully
    1  at least one document failed (corrupted, encrypted, no text, I/O error)
    2  invalid invocation (bad arguments, input missing, no PDFs found,
       output directory not writable)
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

# Make the `app` package importable whether this file is run as
# `python -m backend.scripts.extract_documents` (repo root),
# `python -m scripts.extract_documents` (backend dir / container) or directly.
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.document_parser import (  # noqa: E402
    DocumentParserError,
    ExtractionConfig,
    parse_pdf,
    render_markdown,
)

logger = logging.getLogger("smartcampus.extract")

EXIT_OK = 0
EXIT_DOCUMENT_FAILURE = 1
EXIT_USAGE_ERROR = 2

DEFAULT_OUTPUT_DIR = BACKEND_DIR / "data" / "extracted"
_DOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


# =============================================================================
# Argument parsing
# =============================================================================
def _domain(value: str) -> str:
    """argparse type: lowercase slug such as ``internships`` or ``bylaws``."""
    slug = value.strip().lower()
    if not _DOMAIN_RE.match(slug):
        raise argparse.ArgumentTypeError(
            f"invalid domain {value!r}: use letters, digits, '-' or '_' (max 64 chars)"
        )
    return slug


def _margin(value: str) -> float:
    """argparse type: non-negative number of PDF points."""
    try:
        points = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from exc
    if points < 0:
        raise argparse.ArgumentTypeError("margin must be >= 0")
    return points


def _positive_int(value: str) -> int:
    """argparse type: integer >= 1."""
    try:
        val = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from exc
    if val < 1:
        raise argparse.ArgumentTypeError("page number must be >= 1")
    return val


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="extract_documents",
        description="Extract PDFs into clean Markdown (with YAML frontmatter) "
        "using pdfplumber for RAG ingestion.",
        epilog="Exit codes: 0 = success, 1 = some documents failed, "
        "2 = invalid invocation.",
    )
    parser.add_argument(
        "-i",
        "--input",
        required=True,
        type=Path,
        help="Path to a .pdf file or a directory containing PDFs.",
    )
    parser.add_argument(
        "-d",
        "--domain",
        type=_domain,
        default="general",
        help="Domain tag stored in the metadata, e.g. internships, advising, "
        "bylaws, parking (default: %(default)s).",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for the generated .md files (default: backend/data/extracted).",
    )
    parser.add_argument(
        "--header-margin",
        type=_margin,
        default=50.0,
        metavar="POINTS",
        help="Height in points cropped from the top of each page (default: 50).",
    )
    parser.add_argument(
        "--footer-margin",
        type=_margin,
        default=50.0,
        metavar="POINTS",
        help="Height in points cropped from the bottom of each page (default: 50).",
    )
    parser.add_argument(
        "--start-page",
        type=_positive_int,
        default=None,
        metavar="PAGE",
        help="1-based start page to extract (default: 1).",
    )
    parser.add_argument(
        "--end-page",
        type=_positive_int,
        default=None,
        metavar="PAGE",
        help="1-based end page to extract (default: last page).",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Recurse into sub-directories (output mirrors the folder structure).",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("PDF_PASSWORD"),
        help="Password for encrypted PDFs (default: $PDF_PASSWORD if set).",
    )
    parser.add_argument(
        "--no-tables", action="store_true", help="Disable Markdown table detection."
    )
    parser.add_argument(
        "--no-headings", action="store_true", help="Disable heading detection."
    )
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "-v", "--verbose", action="store_true", help="Enable debug logging."
    )
    verbosity.add_argument(
        "-q", "--quiet", action="store_true", help="Only log warnings and errors."
    )
    return parser


# =============================================================================
# File handling
# =============================================================================
def discover_pdfs(input_path: Path, recursive: bool = False) -> list[Path]:
    """Return the PDFs to process, sorted for deterministic output.

    Raises:
        FileNotFoundError: ``input_path`` does not exist.
        ValueError: ``input_path`` is a file without a ``.pdf`` extension.
    """
    if not input_path.exists():
        raise FileNotFoundError(f"input path does not exist: {input_path}")
    if input_path.is_file():
        if input_path.suffix.lower() != ".pdf":
            raise ValueError(f"not a PDF file: {input_path}")
        return [input_path]
    candidates = input_path.rglob("*") if recursive else input_path.iterdir()
    return sorted(p for p in candidates if p.is_file() and p.suffix.lower() == ".pdf")


def output_path_for(
    pdf: Path, input_root: Path, output_dir: Path, recursive: bool
) -> Path:
    """Map a source PDF to its ``.md`` destination.

    In recursive mode the sub-folder structure is mirrored so identically named
    files in different folders never overwrite each other.
    """
    if recursive and input_root.is_dir():
        relative = pdf.relative_to(input_root).with_suffix(".md")
        return output_dir / relative
    return output_dir / f"{pdf.stem}.md"


def write_atomic(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically (temp file + rename).

    Downstream jobs (chunking/embedding) never observe a half-written file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


# =============================================================================
# Entry point
# =============================================================================
def _configure_logging(verbose: bool, quiet: bool) -> None:
    level = logging.DEBUG if verbose else logging.WARNING if quiet else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        stream=sys.stderr,
    )
    # Silence verbose underlying parser libraries unless -v is passed
    logging.getLogger("pdfminer").setLevel(
        logging.WARNING if verbose else logging.ERROR
    )
    logging.getLogger("pdfplumber").setLevel(
        logging.WARNING if verbose else logging.ERROR
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    args = build_parser().parse_args(argv)
    _configure_logging(args.verbose, args.quiet)

    input_path: Path = args.input.expanduser().resolve()
    output_dir: Path = args.output_dir.expanduser().resolve()

    if (
        args.start_page is not None
        and args.end_page is not None
        and args.start_page > args.end_page
    ):
        logger.error(
            "start-page (%d) cannot be greater than end-page (%d)",
            args.start_page,
            args.end_page,
        )
        return EXIT_USAGE_ERROR

    try:
        pdfs = discover_pdfs(input_path, args.recursive)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("%s", exc)
        return EXIT_USAGE_ERROR
    if not pdfs:
        logger.error("No PDF files found in %s", input_path)
        return EXIT_USAGE_ERROR

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.error("Cannot create output directory %s: %s", output_dir, exc)
        return EXIT_USAGE_ERROR

    try:
        config = ExtractionConfig(
            header_margin=args.header_margin,
            footer_margin=args.footer_margin,
            password=args.password,
            detect_tables=not args.no_tables,
            detect_headings=not args.no_headings,
            start_page=args.start_page,
            end_page=args.end_page,
        )
    except ValueError as exc:
        logger.error("Invalid configuration: %s", exc)
        return EXIT_USAGE_ERROR

    logger.info(
        "Processing %d PDF(s) | domain=%s | margins top=%gpt bottom=%gpt | out=%s",
        len(pdfs),
        args.domain,
        config.header_margin,
        config.footer_margin,
        output_dir,
    )

    started = time.perf_counter()
    failures: list[tuple[Path, str]] = []
    total_pages = 0
    for index, pdf in enumerate(pdfs, start=1):
        logger.info("[%d/%d] %s", index, len(pdfs), pdf.name)
        try:
            result = parse_pdf(pdf, config)
            markdown = render_markdown(result, domain=args.domain)
            destination = output_path_for(pdf, input_path, output_dir, args.recursive)
            write_atomic(destination, markdown)
        except DocumentParserError as exc:
            logger.error("FAILED %s: %s (%s)", pdf.name, exc, type(exc).__name__)
            failures.append((pdf, str(exc)))
            continue
        except OSError as exc:
            logger.error("FAILED %s: I/O error: %s", pdf.name, exc)
            failures.append((pdf, str(exc)))
            continue
        except Exception as exc:  # never let one bad file abort a batch
            logger.exception("FAILED %s: unexpected error: %s", pdf.name, exc)
            failures.append((pdf, str(exc)))
            continue

        total_pages += result.total_pages_extracted
        if result.empty_pages or result.failed_pages:
            logger.warning(
                "%s: pages without text=%s, failed pages=%s",
                pdf.name,
                result.empty_pages,
                result.failed_pages,
            )
        logger.info("Wrote %s (lang=%s)", destination, result.lang)

    elapsed = time.perf_counter() - started
    succeeded = len(pdfs) - len(failures)
    logger.info(
        "Done in %.2fs: %d succeeded, %d failed, %d pages extracted",
        elapsed,
        succeeded,
        len(failures),
        total_pages,
    )
    for pdf, reason in failures:
        logger.error("  - %s: %s", pdf, reason)
    return EXIT_DOCUMENT_FAILURE if failures else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
