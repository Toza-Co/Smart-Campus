"""PDF -> clean Markdown extraction engine for the RAG ingestion pipeline.

The parser is domain-agnostic: the same logic handles academic bylaws, course
prerequisites, parking rules or internship guidelines. It produces Markdown
that is ready for semantic chunking (Task 2.4).

Pipeline (per document)
-----------------------
1. **Open & decrypt** - corrupted files and password-protected PDFs raise
   typed :class:`DocumentParserError` subclasses so callers can report them.
2. **Extract (per page)** - text is pulled with pypdf's *layout* mode, which
   keeps column alignment (needed for table detection). A pypdf *visitor*
   callback records the position of every text fragment so anything whose
   baseline lies inside the configured header/footer margins (measured from
   the page ``cropbox``, i.e. the visible area) is stripped.
3. **Clean** - Unicode normalisation (ligatures, NBSP, control characters),
   removal of page-number artefacts (``Page 3 of 12``, ``- 3 -``, ...) and of
   letterheads that recur at the top/bottom of most pages.
4. **Structure** - aligned multi-column blocks become Markdown pipe tables,
   numbered/titled lines become ``#`` headings, bullets are normalised and
   blank-line runs are collapsed to single paragraph breaks.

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

import yaml
from pypdf import PageObject, PasswordType, PdfReader
from pypdf import __version__ as PYPDF_VERSION
from pypdf.errors import DependencyError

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
            whose text is discarded (running headers, letterheads, stamps).
        footer_margin: Height in points, from the bottom of the visible page,
            whose text is discarded (footers, page numbers).
        password: Optional user password for encrypted PDFs. An empty password
            is always tried, which unlocks "permissions-only" encrypted files.
        detect_tables: Convert aligned multi-column blocks into pipe tables.
        detect_headings: Prefix heading-like lines with ``#`` markers.
        max_heading_length: Lines longer than this are never headings.
        recurring_min_pages: A line must appear on at least this many pages
            before it can be treated as a recurring letterhead/footer.
        recurring_page_ratio: ...and on at least this fraction of all pages.
        recurring_edge_lines: Only the first/last N non-blank lines of a page
            are candidates for recurring-line removal.
    """

    header_margin: float = 50.0
    footer_margin: float = 50.0
    password: str | None = None
    detect_tables: bool = True
    detect_headings: bool = True
    max_heading_length: int = 100
    recurring_min_pages: int = 3
    recurring_page_ratio: float = 0.5
    recurring_edge_lines: int = 3

    def __post_init__(self) -> None:
        if self.header_margin < 0 or self.footer_margin < 0:
            raise ValueError("header_margin and footer_margin must be >= 0")
        if not 0 < self.recurring_page_ratio <= 1:
            raise ValueError("recurring_page_ratio must be in (0, 1]")


class PageStatus(str, Enum):
    """Outcome of extracting a single page."""

    OK = "ok"
    EMPTY = "empty"
    ERROR = "error"


@dataclass
class PageResult:
    """Extraction outcome for one page.

    ``lines`` holds the cleaned, layout-preserving text lines until the
    document-level passes run; ``markdown`` is filled by the final pass.
    """

    number: int
    status: PageStatus
    lines: list[str]
    markdown: str = ""
    message: str | None = None


@dataclass
class DocumentResult:
    """Extraction outcome for a whole PDF."""

    source_path: Path
    total_pages: int
    pages: list[PageResult]
    title: str | None
    sha256: str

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
        """Markdown body with ``<!-- Page N -->`` annotations between pages."""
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
# Text normalisation helpers
# =============================================================================
_WS_RE = re.compile(r"\s+")
# C0/C1 control characters except tab and newline.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\u2060\ufeff\u00ad]")


def _compact(text: str) -> str:
    """Text with all whitespace removed - used for layout-insensitive matching."""
    return _WS_RE.sub("", unicodedata.normalize("NFKC", text))


def _normalize_line(line: str) -> str:
    """Normalise Unicode (ligatures, NBSP, full-width chars) and drop junk."""
    line = unicodedata.normalize("NFKC", line)
    line = _ZERO_WIDTH_RE.sub("", line)
    line = _CONTROL_RE.sub("", line.replace("\t", "    "))
    return line.rstrip()


# =============================================================================
# Page-number / footer artefacts
# =============================================================================
# Lines that are *only* a page marker, wherever they appear on the page.
_PAGE_MARKER_RE = re.compile(
    r"""^\s*(?:
        (?:page|pg\.?|p\.)\s*\d+(?:\s*(?:of|/|from)\s*\d+)?   # Page 3 / Page 3 of 12
      | \d+\s*(?:of|/)\s*\d+                               # 3 of 12 / 3/12
      | [-\u2013\u2014]\s*\d+\s*[-\u2013\u2014]           # - 3 -
      | \[\s*\d+\s*\]                                      # [3]
    )\s*$""",
    re.IGNORECASE | re.VERBOSE,
)
# A standalone number (or roman numeral) - only removed at a page's first/last
# non-blank line, where it is almost certainly a page number.
_STANDALONE_NUMBER_RE = re.compile(r"^\s*(?:\d{1,4}|[ivxlc]{1,7})\s*$", re.IGNORECASE)


def _first_last_nonblank(lines: Sequence[str]) -> set[int]:
    indices = [i for i, line in enumerate(lines) if line.strip()]
    return {indices[0], indices[-1]} if indices else set()


def clean_page_lines(lines: Sequence[str]) -> list[str]:
    """Normalise characters and strip page-number artefacts from one page.

    Args:
        lines: Raw text lines of a page (layout spacing preserved).

    Returns:
        Cleaned lines; blank lines are kept so paragraph structure survives.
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
# Header/footer stripping via text-fragment coordinates
# =============================================================================
@dataclass(frozen=True)
class _Fragment:
    """A text fragment positioned in *displayed* page space.

    Attributes:
        left: Distance from the displayed left edge (points).
        top: Distance from the displayed top edge (points).
        bottom: Distance from the displayed bottom edge (points).
        text: Fragment text as decoded by pypdf.
    """

    left: float
    top: float
    bottom: float
    text: str


def _to_display(x: float, y: float, page: PageObject) -> tuple[float, float, float]:
    """Map a user-space point to ``(left, top, bottom)`` distances.

    Distances are measured from the edges of the visible area (``cropbox``) as
    the page is *displayed*, i.e. honouring ``/Rotate`` (clockwise degrees).
    """
    box = page.cropbox
    x0, y0 = float(box.left), float(box.bottom)
    x1, y1 = float(box.right), float(box.top)
    rotation = (page.rotation or 0) % 360
    if rotation == 90:  # user left edge -> displayed top
        return y - y0, x - x0, x1 - x
    if rotation == 180:
        return x1 - x, y - y0, y1 - y
    if rotation == 270:  # user right edge -> displayed top
        return y1 - y, x1 - x, x - x0
    return x - x0, y1 - y, y - y0


def _collect_fragments(page: PageObject) -> list[_Fragment]:
    """Return every non-blank text fragment with its displayed position."""
    fragments: list[_Fragment] = []

    def visitor(
        text: str,
        cm: Sequence[float],
        tm: Sequence[float],
        _font_dict: Any,
        _font_size: Any,
    ) -> None:
        if not text or not text.strip():
            return
        # Origin of the text matrix mapped through the current transformation
        # matrix: [tx ty 1] x CTM.
        tx, ty = float(tm[4]), float(tm[5])
        x = tx * float(cm[0]) + ty * float(cm[2]) + float(cm[4])
        y = tx * float(cm[1]) + ty * float(cm[3]) + float(cm[5])
        left, top, bottom = _to_display(x, y, page)
        fragments.append(_Fragment(left=left, top=top, bottom=bottom, text=text))

    page.extract_text(visitor_text=visitor)
    return fragments


def _split_margin_fragments(
    fragments: Sequence[_Fragment], config: ExtractionConfig
) -> tuple[list[_Fragment], list[_Fragment], list[_Fragment]]:
    """Partition fragments into (header, body, footer) by baseline position."""
    header: list[_Fragment] = []
    body: list[_Fragment] = []
    footer: list[_Fragment] = []
    for fragment in fragments:
        if fragment.top < config.header_margin:
            header.append(fragment)
        elif fragment.bottom < config.footer_margin:
            footer.append(fragment)
        else:
            body.append(fragment)
    return header, body, footer


def _blob(fragments: Sequence[_Fragment]) -> str:
    """Whitespace-free text of fragments in reading order (top-down, LTR)."""
    ordered = sorted(fragments, key=lambda f: (round(f.top), f.left))
    return "".join(_compact(f.text) for f in ordered)


def _strip_margin_lines(
    lines: list[str], header_blob: str, footer_blob: str
) -> list[str]:
    """Drop leading/trailing layout lines whose text lives in the margins.

    Layout-mode output is ordered top-to-bottom, so header text can only be at
    the start and footer text at the end. Each candidate line is consumed from
    the margin "blob" so the same text is never matched twice.
    """
    start, end = 0, len(lines)

    remaining = header_blob
    while start < end and remaining:
        compact = _compact(lines[start])
        if compact:
            idx = remaining.find(compact)
            if idx < 0:
                break
            remaining = remaining[:idx] + remaining[idx + len(compact) :]
        start += 1

    remaining = footer_blob
    while end > start and remaining:
        compact = _compact(lines[end - 1])
        if compact:
            idx = remaining.find(compact)
            if idx < 0:
                break
            remaining = remaining[:idx] + remaining[idx + len(compact) :]
        end -= 1

    return lines[start:end]


def _fragments_to_lines(
    fragments: Sequence[_Fragment], tolerance: float = 2.0
) -> list[str]:
    """Rebuild text lines from positioned fragments (no column alignment).

    Used for rotated pages and when layout mode fails on exotic fonts.
    """

    def join(line: Sequence[_Fragment]) -> str:
        return " ".join(f.text.strip() for f in sorted(line, key=lambda f: f.left))

    lines: list[str] = []
    current: list[_Fragment] = []
    for fragment in sorted(fragments, key=lambda f: (f.top, f.left)):
        if current and abs(current[0].top - fragment.top) > tolerance:
            lines.append(join(current))
            current = []
        current.append(fragment)
    if current:
        lines.append(join(current))
    return lines


def _page_has_images(page: PageObject) -> bool:
    """Best-effort check for image XObjects (hint for scanned pages)."""
    try:
        resources = page.get("/Resources")
        resources = resources.get_object() if resources is not None else None
        return bool(resources and "/XObject" in resources)
    except Exception:  # pragma: no cover - purely diagnostic
        return False


def _extract_page_lines(
    page: PageObject, config: ExtractionConfig
) -> tuple[list[str], bool]:
    """Extract margin-stripped text lines from a page.

    Returns:
        ``(lines, had_any_text)`` - ``had_any_text`` is False when the page
        contains no text operators at all (e.g. a scanned image).
    """
    fragments = _collect_fragments(page)
    if not fragments:
        return [], False

    header, body, footer = _split_margin_fragments(fragments, config)

    # Layout mode renders lines in *user-space* orientation, so on rotated
    # pages its lines no longer match what a reader sees (and margin lines
    # cannot be peeled off the top/bottom). Rebuild from fragments instead.
    if (page.rotation or 0) % 360:
        logger.debug(
            "Rotated page (%s deg): using fragment reconstruction", page.rotation
        )
        return _fragments_to_lines(body), True

    try:
        layout = page.extract_text(extraction_mode="layout")
    except Exception as exc:  # layout mode is stricter about odd fonts
        logger.debug("Layout extraction failed (%s); using fragment fallback", exc)
        return _fragments_to_lines(body), True

    lines = _strip_margin_lines(layout.splitlines(), _blob(header), _blob(footer))
    return lines, True


# =============================================================================
# Recurring letterheads / footers (document-level)
# =============================================================================
def _line_key(line: str) -> str:
    return _WS_RE.sub(" ", line).strip().lower()


def _digit_key(line: str) -> str:
    return re.sub(r"\d+", "#", _line_key(line))


def _edge_line_indices(lines: Sequence[str], edge: int) -> list[int]:
    indices = [i for i, line in enumerate(lines) if line.strip()]
    if len(indices) <= 2 * edge:
        return indices
    return indices[:edge] + indices[-edge:]


def remove_recurring_lines(
    pages: Sequence[list[str]], config: ExtractionConfig | None = None
) -> list[list[str]]:
    """Remove letterheads/footers repeated near the edges of most pages.

    A line qualifies when its exact text appears among the first/last
    ``recurring_edge_lines`` lines of enough pages. Headings and table rows
    are preserved.

    Args:
        pages: Cleaned lines for each page.
        config: Thresholds; defaults to :class:`ExtractionConfig` defaults.

    Returns:
        New per-page line lists with recurring lines removed.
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
            if i not in table_indices and _heading_level(lines[i].strip()) is None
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
            if i not in table_indices and _heading_level(lines[i].strip()) is None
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
# Table detection
# =============================================================================
# A "cell" is a run of words separated by single spaces; 2+ spaces delimit cells.
_CELL_RE = re.compile(r"\S+(?: \S+)*")
_MIN_GUTTER = 2  # columns must be separated by at least this many blank chars


@dataclass(frozen=True)
class _Cell:
    start: int
    end: int
    text: str


def _cells(line: str) -> list[_Cell]:
    return [_Cell(m.start(), m.end(), m.group()) for m in _CELL_RE.finditer(line)]


def _column_spans(rows: Sequence[Sequence[_Cell]]) -> list[tuple[int, int]]:
    """Infer column extents from character positions shared across rows.

    Every position covered by any cell is "filled"; columns are maximal filled
    runs separated by gutters of at least ``_MIN_GUTTER`` blank positions in
    *all* rows. Free-flowing prose fills the gutters and collapses to a single
    column, which is how false positives are rejected.
    """
    width = max(cell.end for row in rows for cell in row)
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


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|").strip()


def _build_table(rows: Sequence[Sequence[_Cell]]) -> list[str] | None:
    """Render a candidate block as a Markdown pipe table, or ``None``."""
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
        # Wrapped text from a single cell -> continuation of the previous row.
        if grid and not values[0] and filled == 1:
            grid[-1] = [f"{a} {b}".strip() for a, b in zip(grid[-1], values)]
        else:
            grid.append(values)

    if sum(1 for r in grid if sum(1 for v in r if v) >= 2) < 2:
        return None

    def fmt(values: Sequence[str]) -> str:
        return "| " + " | ".join(_escape_cell(v) for v in values) + " |"

    header, *body = grid
    return [fmt(header), "|" + "|".join(" --- " for _ in spans) + "|"] + [
        fmt(r) for r in body
    ]


def _find_table_blocks(lines: Sequence[str]) -> list[tuple[int, int]]:
    """Return ``[start, end)`` index ranges of candidate table blocks.

    A block is a run of lines with 2+ cells. Single-cell lines indented past
    the block's left edge (wrapped cell text) are allowed inside a block.
    """
    blocks: list[tuple[int, int]] = []
    i, n = 0, len(lines)
    while i < n:
        if len(_cells(lines[i])) < 2:
            i += 1
            continue
        start = i
        left = _cells(lines[i])[0].start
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


# =============================================================================
# Headings & Markdown assembly
# =============================================================================
_ROMAN_HEADING_RE = re.compile(
    r"^(?P<num>M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))[.)]\s+"
    r"[A-Z0-9]"
)
_HEADING_RULES: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"^(?:chapter|part)\s+(?:\d+|[ivxlcdm]+)\b", re.IGNORECASE), 1),
    (re.compile(r"^(?:article|section)\s+(?:\d+|[ivxlcdm]+)\b", re.IGNORECASE), 2),
    (re.compile(r"^\d{1,2}\.\d{1,2}\.\d{1,2}\.?\s+[A-Z]"), 4),
    (re.compile(r"^\d{1,2}\.\d{1,2}\.?\s+[A-Z]"), 3),
    (re.compile(r"^\d{1,2}[.)]\s+[A-Z]"), 2),
)
_BULLET_RE = re.compile(
    r"^[\u2022\u25cf\u25aa\u25e6\u2023\u2219\u00b7\u25a0\u2013\u2014*]\s+"
)


def _heading_level(line: str, max_length: int = 100) -> int | None:
    """Return the Markdown heading level for ``line`` or ``None``.

    Rules (first match wins):
      * ``Chapter 2`` / ``Part IV`` / ``II. Admission``      -> ``#``
      * ``Article 5`` / ``Section 3`` / ``1. Introduction``   -> ``##``
      * ``ALL CAPS SHORT TITLE``                               -> ``##``
      * ``1.1 Eligibility``                                    -> ``###``
      * ``1.1.1 Required Documents``                           -> ``####``

    Sentences (ending in ``.``, ``,`` or ``;``) and long lines are rejected.
    """
    if not line or len(line) > max_length or line[-1] in ".,;" or line.startswith("|"):
        return None
    roman = _ROMAN_HEADING_RE.match(line)
    # Single C/D/L/M are far more often outline letters ("C. Fees") than numerals.
    if roman and roman.group("num") and roman.group("num") not in {"C", "D", "L", "M"}:
        return 1
    for pattern, level in _HEADING_RULES:
        if pattern.match(line):
            return level
    letters = sum(1 for ch in line if ch.isalpha())
    if line.isupper() and letters >= 3 and len(line.split()) <= 12:
        return 2
    return None


def lines_to_markdown(
    lines: Sequence[str], config: ExtractionConfig | None = None
) -> str:
    """Convert cleaned page lines into Markdown.

    Detects tables (when enabled), headings and bullets, strips layout
    indentation (which Markdown would otherwise treat as code blocks) and
    collapses blank-line runs into single paragraph breaks.
    """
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
            table = _build_table([_cells(line) for line in lines[i:end]])
            if table is not None:
                add_block(table)
                i = end
                continue
        text = lines[i].strip()
        i += 1
        if not text:
            out.append("")
            continue
        level = (
            _heading_level(text, config.max_heading_length)
            if config.detect_headings
            else None
        )
        if level is not None:
            add_block([f"{'#' * level} {_WS_RE.sub(' ', text)}"])
            continue
        # Collapse layout spacing inside prose and normalise bullets.
        out.append(_BULLET_RE.sub("- ", _WS_RE.sub(" ", text)))

    markdown = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", markdown).strip()


# =============================================================================
# Document-level orchestration
# =============================================================================
def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _open_reader(path: Path, config: ExtractionConfig) -> PdfReader:
    """Open (and decrypt if needed) a PDF, mapping failures to typed errors."""
    try:
        reader = PdfReader(path, strict=False)
    except Exception as exc:  # pypdf raises many types on malformed input
        raise CorruptedDocumentError(f"cannot read PDF: {exc}") from exc

    if reader.is_encrypted:
        try:
            outcome = reader.decrypt(config.password or "")
        except DependencyError as exc:
            raise EncryptedDocumentError(
                f"AES-encrypted PDF needs the 'cryptography' package: {exc}"
            ) from exc
        except Exception as exc:
            raise EncryptedDocumentError(f"decryption failed: {exc}") from exc
        if outcome == PasswordType.NOT_DECRYPTED:
            hint = "wrong password" if config.password else "supply --password"
            raise EncryptedDocumentError(f"password-protected PDF ({hint})")
        logger.info("Decrypted %s (%s)", path.name, outcome.name.lower())
    return reader


def _document_title(reader: PdfReader) -> str | None:
    try:
        title = reader.metadata.title if reader.metadata else None
    except Exception:  # malformed /Info dictionaries are common
        return None
    if not title:
        return None
    return str(title).strip() or None


def parse_pdf(
    path: str | Path, config: ExtractionConfig | None = None
) -> DocumentResult:
    """Extract a PDF into structured, cleaned Markdown pages.

    Page-level failures are logged and recorded (the page is marked
    :attr:`PageStatus.ERROR`) without aborting the document.

    Args:
        path: Path to the ``.pdf`` file.
        config: Extraction settings; defaults to :class:`ExtractionConfig`.

    Returns:
        The :class:`DocumentResult`; use :func:`render_markdown` to serialise.

    Raises:
        CorruptedDocumentError: The file cannot be parsed as a PDF.
        EncryptedDocumentError: The PDF is encrypted and cannot be decrypted.
        EmptyDocumentError: No page produced any text (scanned/image-only).
    """
    config = config or ExtractionConfig()
    path = Path(path)
    name = path.name
    reader = _open_reader(path, config)
    try:
        total = len(reader.pages)
    except Exception as exc:
        raise CorruptedDocumentError(f"broken page tree: {exc}") from exc
    if total == 0:
        raise EmptyDocumentError("PDF has no pages")

    logger.info("Extracting %s (%d pages)", name, total)
    pages: list[PageResult] = []
    for number in range(1, total + 1):
        try:
            page = reader.pages[number - 1]
            raw_lines, had_text = _extract_page_lines(page, config)
            lines = clean_page_lines(raw_lines)
        except Exception as exc:
            logger.warning(
                "%s page %d/%d: extraction failed: %s", name, number, total, exc
            )
            pages.append(PageResult(number, PageStatus.ERROR, [], message=str(exc)))
            continue

        if not any(line.strip() for line in lines):
            if not had_text:
                hint = (
                    "image-only page (scanned? OCR required)"
                    if _page_has_images(page)
                    else "blank page"
                )
            else:
                hint = "only header/footer content"
            logger.warning(
                "%s page %d/%d: no extractable text - %s", name, number, total, hint
            )
            pages.append(PageResult(number, PageStatus.EMPTY, [], message=hint))
            continue

        chars = sum(len(line.strip()) for line in lines)
        logger.info("%s page %d/%d: %d chars", name, number, total, chars)
        pages.append(PageResult(number, PageStatus.OK, lines))

    ok_pages = [p for p in pages if p.status is PageStatus.OK]
    if not ok_pages:
        raise EmptyDocumentError(
            f"no extractable text on any of {total} page(s) - "
            "likely a scanned document that needs OCR"
        )

    for page_result, lines in zip(
        ok_pages, remove_recurring_lines([p.lines for p in ok_pages], config)
    ):
        page_result.lines = lines
        page_result.markdown = lines_to_markdown(lines, config)
        if not page_result.markdown:
            page_result.status = PageStatus.EMPTY
            page_result.message = "only recurring header/footer content"

    return DocumentResult(
        source_path=path,
        total_pages=total,
        pages=pages,
        title=_document_title(reader),
        sha256=_sha256(path),
    )


def render_markdown(
    result: DocumentResult,
    domain: str = "general",
    extracted_at: datetime | None = None,
) -> str:
    """Serialise a :class:`DocumentResult` as Markdown with YAML frontmatter.

    Args:
        result: Output of :func:`parse_pdf`.
        domain: Domain tag (``internships``, ``advising``, ``parking``, ...).
        extracted_at: Timestamp to record; defaults to the current UTC time.

    Returns:
        The complete ``.md`` file contents.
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
        "extracted_at": timestamp,
        "char_count": len(body),
        "empty_pages": result.empty_pages,
        "failed_pages": result.failed_pages,
        "source_sha256": result.sha256,
        "extractor": f"pypdf {PYPDF_VERSION}",
    }
    frontmatter = yaml.safe_dump(
        metadata, sort_keys=False, allow_unicode=True, default_flow_style=None
    )
    return f"---\n{frontmatter}---\n\n{body}\n"
