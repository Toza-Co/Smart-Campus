"""PDF -> clean Markdown extraction engine for the RAG ingestion pipeline.

Upgraded to use `pdfplumber` with native support for:
1. Bounding-box visual cropping (header, footer, and page-number stripping).
2. Bilingual & Unicode preservation for mixed Arabic and English documents,
   including Bidirectional (BiDi) reversal detection and presentation-form
   normalization.
3. Multi-column table detection and conversion to GitHub Flavored Markdown
   pipe tables, replacing table bounding boxes in page text to eliminate
   duplicate content.
4. Structural heading detection in both Arabic (المادة, الباب, الفصل) and English
   (Article, Chapter, Section, Roman numerals, numbered outlines).
5. Streaming page processing with cache flushing for memory-safe extraction
   of 100+ page bylaws and handbooks.

Public API: :func:`parse_pdf`, :func:`render_markdown`, :class:`ExtractionConfig`.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

import pdfplumber
import yaml
from bidi.algorithm import get_display
from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect

logger = logging.getLogger(__name__)

__all__ = [
    "CorruptedDocumentError",
    "DocumentParserError",
    "DocumentResult",
    "EmptyDocumentError",
    "EncryptedDocumentError",
    "ExtractionConfig",
    "PageResult",
    "PageStatus",
    "clean_page_lines",
    "detect_language",
    "fix_arabic_bidi",
    "format_markdown_table",
    "lines_to_markdown",
    "parse_pdf",
    "remove_recurring_lines",
    "render_markdown",
]


# =============================================================================
# Errors
# =============================================================================
class DocumentParserError(Exception):
    """Base class for every document-level extraction failure."""


class CorruptedDocumentError(DocumentParserError):
    """The file is not a readable PDF (truncated, malformed, not a PDF...)."""


class EncryptedDocumentError(DocumentParserError):
    """The PDF is encrypted and could not be decrypted."""


class EmptyDocumentError(DocumentParserError):
    """No page yielded extractable text (typically a scanned/image-only PDF)."""


# =============================================================================
# Configuration & results
# =============================================================================
@dataclass(frozen=True)
class ExtractionConfig:
    """Tunable knobs for :func:`parse_pdf`.

    Attributes:
        header_margin: Height in points, from the top of the visible page,
            whose content is discarded (running headers, letterheads, stamps).
        footer_margin: Height in points, from the bottom of the visible page,
            whose content is discarded (footers, page numbers).
        password: Optional password for encrypted PDFs.
        detect_tables: Extract tabular regions into clean Markdown pipe tables.
        detect_headings: Prefix heading-like lines with `#` markers.
        max_heading_length: Lines longer than this are never headings.
        recurring_min_pages: A line must appear on at least this many pages
            before it can be treated as a recurring letterhead/footer.
        recurring_page_ratio: ...and on at least this fraction of pages.
        recurring_edge_lines: Number of non-blank lines at page edges inspected.
        start_page: 1-indexed start page for subset extraction.
        end_page: 1-indexed end page for subset extraction.
    """

    header_margin: float = 50.0
    footer_margin: float = 50.0
    password: str | None = None
    detect_tables: bool = True
    detect_headings: bool = True
    max_heading_length: int = 120
    recurring_min_pages: int = 3
    recurring_page_ratio: float = 0.5
    recurring_edge_lines: int = 3
    start_page: int | None = None
    end_page: int | None = None

    def __post_init__(self) -> None:
        if self.header_margin < 0 or self.footer_margin < 0:
            raise ValueError("header_margin and footer_margin must be >= 0")
        if not 0 < self.recurring_page_ratio <= 1:
            raise ValueError("recurring_page_ratio must be in (0, 1]")
        if self.start_page is not None and self.start_page < 1:
            raise ValueError("start_page must be >= 1")
        if self.end_page is not None and self.end_page < 1:
            raise ValueError("end_page must be >= 1")
        if (
            self.start_page is not None
            and self.end_page is not None
            and self.start_page > self.end_page
        ):
            raise ValueError("start_page cannot be greater than end_page")


class PageStatus(str, Enum):
    """Outcome of extracting a single page."""

    OK = "ok"
    EMPTY = "empty"
    ERROR = "error"


@dataclass
class PageResult:
    """Extraction outcome for one page."""

    number: int
    status: PageStatus
    lines: list[str]
    markdown: str = ""
    message: str | None = None


@dataclass
class DocumentResult:
    """Extraction outcome for a PDF."""

    source_path: Path
    total_pages: int
    total_pages_extracted: int
    pages: list[PageResult]
    title: str | None
    sha256: str
    lang: str

    @property
    def empty_pages(self) -> list[int]:
        """1-based numbers of pages without extractable text."""
        return [p.number for p in self.pages if p.status is PageStatus.EMPTY]

    @property
    def failed_pages(self) -> list[int]:
        """1-based numbers of pages whose extraction raised an error."""
        return [p.number for p in self.pages if p.status is PageStatus.ERROR]

    @property
    def body(self) -> str:
        """Markdown body with `<!-- Page N -->` annotations between pages."""
        parts: list[str] = []
        for page in self.pages:
            if page.status is PageStatus.OK:
                parts.append(f"<!-- Page {page.number} -->\n\n{page.markdown}")
            else:
                reason = (
                    "no extractable text"
                    if page.status is PageStatus.EMPTY
                    else "extraction failed"
                )
                parts.append(f"<!-- Page {page.number}: {reason} -->")
        return "\n\n".join(parts).strip()


# =============================================================================
# Bilingual & Unicode helpers
# =============================================================================
ARABIC_CHAR_PATTERN = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)
_WS_RE = re.compile(r"\s+")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\u2060\ufeff\u00ad]")


def detect_language(text: str) -> str:
    """Classify text language as 'ar', 'en', or 'mixed' based on character frequency."""
    arabic_count = len(ARABIC_CHAR_PATTERN.findall(text))
    latin_count = len(re.findall(r"[a-zA-Z]", text))
    total = arabic_count + latin_count
    if total == 0:
        return "en"
    ar_ratio = arabic_count / total
    en_ratio = latin_count / total
    if ar_ratio >= 0.80:
        return "ar"
    if en_ratio >= 0.80:
        return "en"
    return "mixed"


def fix_arabic_bidi(text: str) -> str:
    """Normalize Arabic presentation forms and fix reversed visual-order text.

    If Arabic characters are stored in visual reversed order (common in certain
    PDF generation engines), this detects the reversal using morphological markers
    (e.g., initial Taa Marbuta ة or final Lam-Alif لا) and applies the Unicode
    Bidirectional Algorithm via `python-bidi` to restore natural logical order.
    """
    if not text:
        return ""
    # Normalize Arabic Presentation Forms (0xFE80-0xFEFC, 0xFB50-0xFDFF)
    # to standard Arabic
    normalized = unicodedata.normalize("NFKC", text)
    if not ARABIC_CHAR_PATTERN.search(normalized):
        return normalized

    # Check for visual letter reversal indicators
    words = re.findall(r"[\u0600-\u06FF]+", normalized)
    if not words:
        return normalized

    # In proper logical Arabic, words never begin with Taa Marbuta (ة)
    # and rarely end with isolated Lam-Alif (لا) without initial Alif-Lam (ال)
    reversed_count = sum(
        1
        for w in words
        if w.startswith("ة")
        or (len(w) > 2 and w.endswith("لا") and not w.startswith("ال"))
    )

    if reversed_count >= max(1, len(words) // 3):
        # Reverse visual text back into logical order
        restored = get_display(normalized)
        return unicodedata.normalize("NFKC", restored)

    return normalized


def _normalize_line(line: str) -> str:
    """Normalize Unicode, clean control characters, and restore Arabic order."""
    line = unicodedata.normalize("NFKC", line)
    line = _ZERO_WIDTH_RE.sub("", line)
    line = _CONTROL_RE.sub("", line.replace("\t", "    "))
    line = fix_arabic_bidi(line)
    return line.rstrip()


def _compact(text: str) -> str:
    """Whitespace-free text used for layout-insensitive line comparison."""
    return _WS_RE.sub("", unicodedata.normalize("NFKC", text))


# =============================================================================
# Page-number / footer artifacts
# =============================================================================
_PAGE_MARKER_RE = re.compile(
    r"""^\s*(?:
        (?:page|pg\.?|p\.|صفحة)\s*\d+(?:\s*(?:of|/|from|من)\s*\d+)?
      | \d+\s*(?:of|/|من)\s*\d+
      | [-\u2013\u2014]\s*\d+\s*[-\u2013\u2014]
      | \[\s*\d+\s*\]
    )\s*$""",
    re.IGNORECASE | re.VERBOSE,
)
_STANDALONE_NUMBER_RE = re.compile(r"^\s*(?:\d{1,4}|[ivxlc]{1,7})\s*$", re.IGNORECASE)


def _first_last_nonblank(lines: Sequence[str]) -> set[int]:
    indices = [i for i, line in enumerate(lines) if line.strip()]
    return {indices[0], indices[-1]} if indices else set()


def clean_page_lines(lines: Sequence[str]) -> list[str]:
    """Normalize characters and strip page-number artifacts from one page.

    Args:
        lines: Raw text lines of a page.

    Returns:
        Cleaned lines preserving paragraph structure.
    """
    normalized = [_normalize_line(line) for line in lines]
    edges = _first_last_nonblank(normalized)
    cleaned: list[str] = []
    for i, line in enumerate(normalized):
        if _PAGE_MARKER_RE.match(line):
            continue
        if i in edges and _STANDALONE_NUMBER_RE.match(line):
            continue
        cleaned.append(line)
    return cleaned


# =============================================================================
# Recurring letterheads / footers (document-level)
# =============================================================================
def _line_key(line: str) -> str:
    return _WS_RE.sub(" ", line).strip().lower()


def _edge_line_indices(lines: Sequence[str], edge: int) -> list[int]:
    indices = [i for i, line in enumerate(lines) if line.strip()]
    if len(indices) <= 2 * edge:
        return indices
    return indices[:edge] + indices[-edge:]


# =============================================================================
# Text-based Table Detection (multi-space/columnar fallback)
# =============================================================================
_CELL_RE = re.compile(r"\S+(?: \S+)*")
_MIN_GUTTER = 2


@dataclass(frozen=True)
class _Cell:
    start: int
    end: int
    text: str


def _cells(line: str) -> list[_Cell]:
    return [_Cell(m.start(), m.end(), m.group()) for m in _CELL_RE.finditer(line)]


def _column_spans(rows: Sequence[Sequence[_Cell]]) -> list[tuple[int, int]]:
    """Infer column extents from character positions shared across rows."""
    width = max((cell.end for row in rows for cell in row), default=0)
    if width == 0:
        return []
    filled = [False] * width
    for row in rows:
        for cell in row:
            for pos in range(cell.start, cell.end):
                filled[pos] = True

    spans: list[tuple[int, int]] = []
    start: int | None = None
    gap = 0
    for pos, is_filled in enumerate(filled):
        if is_filled:
            if start is None:
                start = pos
            elif gap >= _MIN_GUTTER:
                spans.append((start, pos - gap))
                start = pos
            gap = 0
        elif start is not None:
            gap += 1
    if start is not None:
        spans.append((start, width - gap))
    return spans


def _build_text_table(rows: Sequence[Sequence[_Cell]]) -> list[str] | None:
    """Render a text-based candidate block as a Markdown pipe table, or None."""
    spans = _column_spans(rows)
    if len(spans) < 2:
        return None

    grid: list[list[str]] = []
    for row in rows:
        values = [""] * len(spans)
        for cell in row:
            col = next(
                (j for j, (s, e) in enumerate(spans) if s <= cell.start < e),
                len(spans) - 1,
            )
            values[col] = f"{values[col]} {cell.text}".strip()
        filled = sum(1 for v in values if v)
        if grid and not values[0] and filled == 1:
            grid[-1] = [f"{a} {b}".strip() for a, b in zip(grid[-1], values)]
        else:
            grid.append(values)

    if sum(1 for r in grid if sum(1 for v in r if v) >= 2) < 2:
        return None

    def fmt(values: Sequence[str]) -> str:
        clean_vals = [
            fix_arabic_bidi(" ".join(v.split())).replace("|", r"\|").strip()
            for v in values
        ]
        return "| " + " | ".join(clean_vals) + " |"

    header, *body = grid
    return [fmt(header), "|" + "|".join(" --- " for _ in spans) + "|"] + [
        fmt(r) for r in body
    ]


def _find_table_blocks(lines: Sequence[str]) -> list[tuple[int, int]]:
    """Return [start, end) index ranges of candidate text-based table blocks."""
    blocks: list[tuple[int, int]] = []
    i, n = 0, len(lines)
    while i < n:
        if len(_cells(lines[i])) < 2:
            i += 1
            continue
        start = i
        first_cells = _cells(lines[i])
        left = first_cells[0].start if first_cells else 0
        multi = 1
        j = i + 1
        while j < n:
            cells = _cells(lines[j])
            if len(cells) >= 2:
                multi += 1
            elif len(cells) == 1 and cells[0].start > left + 2:
                pass  # indented continuation line
            else:
                break
            j += 1
        if multi >= 2:
            blocks.append((start, j))
        i = max(j, i + 1)
    return blocks


def remove_recurring_lines(
    pages: Sequence[list[str]], config: ExtractionConfig | None = None
) -> list[list[str]]:
    """Remove letterheads/footers repeated near the edges of most pages.

    A line qualifies when its exact text appears among the first/last
    `recurring_edge_lines` lines of enough pages. Headings and table rows
    are preserved.
    """
    config = config or ExtractionConfig()
    threshold = max(
        config.recurring_min_pages, math.ceil(config.recurring_page_ratio * len(pages))
    )
    if len(pages) < threshold:
        return [list(lines) for lines in pages]

    exact_counts: Counter[str] = Counter()
    for lines in pages:
        table_indices = {
            i for start, end in _find_table_blocks(lines) for i in range(start, end)
        }
        edge_indices = {
            i
            for i in _edge_line_indices(lines, config.recurring_edge_lines)
            if i not in table_indices
            and not lines[i].startswith("|")
            and _heading_level(lines[i].strip()) is None
        }
        exact_counts.update({_line_key(lines[i]) for i in edge_indices})

    exact = {k for k, n in exact_counts.items() if n >= threshold}
    if not exact:
        return [list(lines) for lines in pages]

    result: list[list[str]] = []
    for lines in pages:
        table_indices = {
            i for start, end in _find_table_blocks(lines) for i in range(start, end)
        }
        edge_indices = {
            i
            for i in _edge_line_indices(lines, config.recurring_edge_lines)
            if i not in table_indices
            and not lines[i].startswith("|")
            and _heading_level(lines[i].strip()) is None
        }
        kept: list[str] = []
        for i, line in enumerate(lines):
            if i in edge_indices and _line_key(line) in exact:
                logger.debug("Removing recurring line: %r", line.strip())
                continue
            kept.append(line)
        result.append(kept)
    return result


# =============================================================================
# Table extraction & Markdown conversion
# =============================================================================
def is_valid_table(data: list[list[Any]] | None) -> bool:
    """Verify that an extracted table has at least 2 rows and 2 non-empty columns."""
    if not data or len(data) < 2:
        return False
    valid_multi_cell_rows = 0
    for row in data:
        non_empty = [c for c in row if c is not None and str(c).strip()]
        if len(non_empty) >= 2:
            valid_multi_cell_rows += 1
    return valid_multi_cell_rows >= 2


def format_markdown_table(rows: list[list[Any]]) -> str:
    """Convert raw table rows from pdfplumber into clean Markdown pipe syntax.

    Cleans cell contents, handles None values, flattens internal newlines,
    escapes pipe delimiters, and fixes Arabic BiDi orientation per cell.
    """
    if not rows:
        return ""

    clean_rows: list[list[str]] = []
    for row in rows:
        clean_row: list[str] = []
        for cell in row:
            if cell is None:
                val = ""
            else:
                val = " ".join(str(cell).split())
                val = fix_arabic_bidi(val)
                val = val.replace("|", r"\|")
            clean_row.append(val)
        clean_rows.append(clean_row)

    max_cols = max((len(r) for r in clean_rows), default=0)
    if max_cols < 2:
        return ""

    for r in clean_rows:
        if len(r) < max_cols:
            r.extend([""] * (max_cols - len(r)))

    header = clean_rows[0]
    separator = ["---"] * max_cols
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(separator) + " |",
    ]
    for r in clean_rows[1:]:
        lines.append("| " + " | ".join(r) + " |")

    return "\n".join(lines)


def _filter_overlapping_tables(tables: list[Any]) -> list[Any]:
    """Filter out outer/overlapping table bounding boxes, keeping valid inner tables."""
    by_area = sorted(
        tables,
        key=lambda t: (t.bbox[2] - t.bbox[0]) * (t.bbox[3] - t.bbox[1]),
    )
    filtered: list[Any] = []
    for t in by_area:
        t_top, t_bottom = t.bbox[1], t.bbox[3]
        overlap = False
        for ex in filtered:
            e_top, e_bottom = ex.bbox[1], ex.bbox[3]
            intersect = max(0.0, min(t_bottom, e_bottom) - max(t_top, e_top))
            min_h = min(t_bottom - t_top, e_bottom - e_top)
            if min_h > 0 and (intersect / min_h) > 0.5:
                overlap = True
                break
        if not overlap:
            filtered.append(t)
    return sorted(filtered, key=lambda t: t.bbox[1])


# =============================================================================
# Structural headings & layout formatting
# =============================================================================
_ROMAN_HEADING_RE = re.compile(
    r"^(?P<num>M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))[.)]\s+"
    r"[A-Z0-9]"
)
_EN_HEADING_RULES: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"^(?:chapter|part)\s+(?:\d+|[ivxlcdm]+)\b", re.IGNORECASE), 1),
    (re.compile(r"^(?:article|section)\s+(?:\d+|[ivxlcdm]+)\b", re.IGNORECASE), 2),
    (re.compile(r"^\d{1,2}\.\d{1,2}\.\d{1,2}\.?\s+[A-Z]"), 4),
    (re.compile(r"^\d{1,2}\.\d{1,2}\.?\s+[A-Z]"), 3),
    (re.compile(r"^\d{1,2}[.)]\s+[A-Z]"), 2),
)
_AR_ORDINALS = "أولاً|ثانياً|ثالثاً|رابعاً|خامساً|" "سادساً|سابعاً|ثامناً|تاسعاً|عاشراً"
_AR_HEADING_RULES: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"^(?:الباب|الفصل)\s+(?:\d+|[\u0600-\u06FF]+)\b"), 1),
    (re.compile(r"^(?:المادة|اللائحة|القسم)\s+(?:\d+|[\u0600-\u06FF]+)\b"), 2),
    (re.compile(rf"^(?:{_AR_ORDINALS})\s*[:：]"), 3),
    (re.compile(r"^بند\s+(?:\d+|[\u0600-\u06FF]+)\b"), 3),
)
_BULLET_RE = re.compile(
    r"^[\u2022\u25cf\u25aa\u25e6\u2023\u2219\u00b7\u25a0\u2013\u2014*]\s+"
)


def _heading_level(line: str, max_length: int = 120) -> int | None:
    """Return the Markdown heading level (1-4) for `line`, or None."""
    if not line or len(line) > max_length or line.startswith("|") or line[-1] in ".,;":
        return None

    # Arabic heading patterns
    for pattern, level in _AR_HEADING_RULES:
        if pattern.match(line):
            return level

    # English Roman numerals
    roman = _ROMAN_HEADING_RE.match(line)
    if roman and roman.group("num") and roman.group("num") not in {"C", "D", "L", "M"}:
        return 1

    # English numbered outline and keyword rules
    for pattern, level in _EN_HEADING_RULES:
        if pattern.match(line):
            return level

    # Short ALL CAPS titles
    letters = sum(1 for ch in line if ch.isalpha())
    if line.isupper() and letters >= 3 and len(line.split()) <= 12:
        return 2

    return None


def lines_to_markdown(
    lines: Sequence[str], config: ExtractionConfig | None = None
) -> str:
    """Convert cleaned page lines into Markdown."""
    config = config or ExtractionConfig()
    out: list[str] = []

    def add_block(block: Sequence[str]) -> None:
        out.append("")
        out.extend(block)
        out.append("")

    tables = (
        {start: end for start, end in _find_table_blocks(lines)}
        if config.detect_tables
        else {}
    )
    i = 0
    while i < len(lines):
        if i in tables:
            end = tables[i]
            table = _build_text_table([_cells(line) for line in lines[i:end]])
            if table is not None:
                add_block(table)
                i = end
                continue
        text_line = lines[i].strip()
        i += 1
        if not text_line:
            out.append("")
            continue
        level = (
            _heading_level(text_line, config.max_heading_length)
            if config.detect_headings
            else None
        )
        if level is not None:
            add_block([f"{'#' * level} {_WS_RE.sub(' ', text_line)}"])
            continue
        # Collapse layout spacing inside prose and normalise bullets.
        out.append(_BULLET_RE.sub("- ", _WS_RE.sub(" ", text_line)))

    markdown = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", markdown).strip()


def format_text_block(text: str, config: ExtractionConfig) -> str:
    """Clean and format a text slice into normalized Markdown paragraphs."""
    if not text or not text.strip():
        return ""
    lines = clean_page_lines(text.splitlines())
    return lines_to_markdown(lines, config)


# =============================================================================
# Page & Document Orchestration with pdfplumber
# =============================================================================
def _extract_page(page: Any, config: ExtractionConfig) -> tuple[str, bool]:
    """Extract page content with visual bounding-box cropping and table replacement.

    Returns:
        tuple (markdown_content, has_extractable_text)
    """
    page_width = float(page.width)
    page_height = float(page.height)

    # 1. Visual Bounding-Box Cropping (strips header and footer margins)
    crop_top = min(config.header_margin, page_height / 3.0)
    crop_bottom = min(config.footer_margin, page_height / 3.0)
    if page_height > (crop_top + crop_bottom):
        cropped = page.crop((0.0, crop_top, page_width, page_height - crop_bottom))
    else:
        cropped = page

    # 2. Table Detection
    valid_tables: list[Any] = []
    if config.detect_tables:
        try:
            raw_tables = cropped.find_tables()
            candidate_tables = [t for t in raw_tables if is_valid_table(t.extract())]
            valid_tables = _filter_overlapping_tables(candidate_tables)
        except Exception as exc:
            logger.debug("Table detection error on page %s: %s", page.page_number, exc)
            valid_tables = []

    if valid_tables:
        parts: list[str] = []
        y_cursor = float(cropped.bbox[1])
        for table in valid_tables:
            t_top = float(table.bbox[1])
            t_bottom = float(table.bbox[3])
            if t_top > y_cursor + 1.0:
                try:
                    band = cropped.crop((0.0, y_cursor, page_width, t_top))
                    band_text = band.extract_text()
                    if band_text and band_text.strip():
                        formatted = format_text_block(band_text, config)
                        if formatted:
                            parts.append(formatted)
                except Exception as exc:
                    logger.debug("Error cropping band before table: %s", exc)

            table_data = table.extract()
            table_md = format_markdown_table(table_data)
            if table_md:
                parts.append(table_md)
            y_cursor = max(y_cursor, t_bottom)

        if y_cursor < float(cropped.bbox[3]) - 1.0:
            try:
                band = cropped.crop((0.0, y_cursor, page_width, float(cropped.bbox[3])))
                band_text = band.extract_text()
                if band_text and band_text.strip():
                    formatted = format_text_block(band_text, config)
                    if formatted:
                        parts.append(formatted)
            except Exception as exc:
                logger.debug("Error cropping band after tables: %s", exc)

        page_md = "\n\n".join(parts).strip()
    else:
        raw_text = cropped.extract_text()
        page_md = format_text_block(raw_text or "", config) if raw_text else ""

    has_text = bool(page_md)
    return page_md, has_text


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_pdf(
    path: str | Path, config: ExtractionConfig | None = None
) -> DocumentResult:
    """Extract a PDF into structured, cleaned Markdown pages using pdfplumber.

    Args:
        path: Path to the .pdf file.
        config: Extraction settings; defaults to :class:`ExtractionConfig`.

    Returns:
        The :class:`DocumentResult`; use :func:`render_markdown` to serialize.

    Raises:
        CorruptedDocumentError: The file cannot be parsed as a PDF.
        EncryptedDocumentError: The PDF is password-protected or cannot be decrypted.
        EmptyDocumentError: No page produced any extractable text.
    """
    config = config or ExtractionConfig()
    path = Path(path)
    name = path.name

    try:
        pdf = pdfplumber.open(path, password=config.password or "")
    except Exception as exc:
        is_pwd_err = isinstance(exc, (PDFPasswordIncorrect, PDFEncryptionError))
        if not is_pwd_err and hasattr(exc, "args"):
            is_pwd_err = any(
                isinstance(arg, (PDFPasswordIncorrect, PDFEncryptionError))
                for arg in exc.args
            )
        if not is_pwd_err and (
            "password" in str(exc).lower() or "encrypt" in str(exc).lower()
        ):
            is_pwd_err = True

        if is_pwd_err:
            hint = "wrong password" if config.password else "supply --password"
            raise EncryptedDocumentError(
                f"password-protected PDF ({hint}): {exc}"
            ) from exc
        raise CorruptedDocumentError(f"cannot read PDF: {exc}") from exc

    with pdf:
        total_pages = len(pdf.pages)
        if total_pages == 0:
            raise EmptyDocumentError("PDF has no pages")

        start_idx = max(0, (config.start_page - 1) if config.start_page else 0)
        end_idx = min(total_pages, config.end_page if config.end_page else total_pages)
        if start_idx >= total_pages or start_idx >= end_idx:
            raise ValueError(
                f"Invalid page range: start_page={config.start_page}, "
                f"end_page={config.end_page} for {total_pages}-page document"
            )

        pages_to_process = list(range(start_idx, end_idx))
        total_extracted = len(pages_to_process)
        logger.info(
            "Extracting %s (%d pages total, processing %d pages [%d-%d])",
            name,
            total_pages,
            total_extracted,
            start_idx + 1,
            end_idx,
        )

        pages: list[PageResult] = []
        for step, idx in enumerate(pages_to_process, start=1):
            page_num = idx + 1
            if step == 1 or step % 10 == 0 or step == total_extracted:
                logger.info(
                    "Processing %s: page %d/%d (step %d/%d)",
                    name,
                    page_num,
                    total_pages,
                    step,
                    total_extracted,
                )

            page = pdf.pages[idx]
            try:
                markdown_text, had_text = _extract_page(page, config)
                lines = [
                    line.strip() for line in markdown_text.splitlines() if line.strip()
                ]
            except Exception as exc:
                logger.warning(
                    "%s page %d/%d: extraction failed: %s",
                    name,
                    page_num,
                    total_pages,
                    exc,
                )
                pages.append(
                    PageResult(page_num, PageStatus.ERROR, [], message=str(exc))
                )
                continue
            finally:
                # Flush page cache to ensure memory safety for 100+ page documents
                if hasattr(page, "flush_cache"):
                    page.flush_cache()

            if not had_text:
                hint = "scanned/image page or blank content"
                logger.warning(
                    "%s page %d/%d: no extractable text - %s",
                    name,
                    page_num,
                    total_pages,
                    hint,
                )
                pages.append(PageResult(page_num, PageStatus.EMPTY, [], message=hint))
                continue

            pages.append(
                PageResult(page_num, PageStatus.OK, lines, markdown=markdown_text)
            )

        ok_pages = [p for p in pages if p.status is PageStatus.OK]
        if not ok_pages:
            raise EmptyDocumentError(
                f"no extractable text on any of {total_extracted} extracted page(s) - "
                "likely a scanned document that needs OCR"
            )

        # Remove recurring letterheads/footers across pages
        cleaned_page_lines = remove_recurring_lines([p.lines for p in ok_pages], config)
        for page_result, lines in zip(ok_pages, cleaned_page_lines):
            page_result.lines = lines
            # Update markdown if recurring lines were stripped
            if len(lines) < len(page_result.markdown.splitlines()):
                page_result.markdown = "\n\n".join(lines)
            if not page_result.markdown:
                page_result.status = PageStatus.EMPTY
                page_result.message = "only recurring header/footer content"

        # Determine language across the extracted text
        full_text = " ".join(p.markdown for p in ok_pages)
        detected_lang = detect_language(full_text)

        title = None
        if pdf.metadata and pdf.metadata.get("Title"):
            title = str(pdf.metadata.get("Title")).strip() or None

        return DocumentResult(
            source_path=path,
            total_pages=total_pages,
            total_pages_extracted=total_extracted,
            pages=pages,
            title=title,
            sha256=_sha256(path),
            lang=detected_lang,
        )


def render_markdown(
    result: DocumentResult,
    domain: str = "general",
    extracted_at: datetime | None = None,
) -> str:
    """Serialize a :class:`DocumentResult` as Markdown with YAML frontmatter.

    Args:
        result: Output of :func:`parse_pdf`.
        domain: Domain tag (e.g., advising, internships, regulations, bylaws).
        extracted_at: Timestamp to record; defaults to current UTC time.

    Returns:
        The complete .md file contents with frontmatter and body.
    """
    body = result.body
    timestamp = (extracted_at or datetime.now(timezone.utc)).isoformat(
        timespec="seconds"
    )
    metadata: dict[str, Any] = {
        "source_file": result.source_path.name,
        "domain": domain,
        "title": result.title or result.source_path.stem.replace("_", " ").strip(),
        "total_pages": result.total_pages,
        "total_pages_extracted": result.total_pages_extracted,
        "extracted_at": timestamp,
        "lang": result.lang,
        "char_count": len(body),
        "empty_pages": result.empty_pages,
        "failed_pages": result.failed_pages,
        "source_sha256": result.sha256,
        "extractor": f"pdfplumber {pdfplumber.__version__}",
    }
    frontmatter = yaml.safe_dump(
        metadata, sort_keys=False, allow_unicode=True, default_flow_style=None
    )
    return f"---\n{frontmatter}---\n\n{body}\n"
