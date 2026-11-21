"""document_parser.py - PDF -> clean Markdown extraction engine.

OVERVIEW
--------
Turns one PDF into Markdown with YAML frontmatter, ready for chunking
(``app.ingestion.run``) or for the academic loader (``app.ingestion.load_academic_plan``).
It is built for bilingual (Arabic + English) university bylaws and handbooks.
The CLI wrapper is ``scripts/extract_documents.py``, and all behaviour is
controlled by the frozen ``ExtractionConfig``.

Handles:
* Arabic (RTL, BiDi repair, presentation-form normalisation)
* Bilingual (Arabic + English) documents
* Academic-plan / prerequisite-table pages (ruled tables, with a word-position
  fallback)
* Ruled tables via pdfplumber, plus whitespace-column tables in plain text
* Running header/footer removal (margin crop + recurring-line suppression)
* Page-marker stripping (Page N of M, صفحة N, roman numerals, ...)

HOW IT WORKS (``parse_pdf``)
----------------------------
1. Hash the file (SHA-256), open it (password if given), and map failures to
   ``CorruptedDocumentError`` / ``EncryptedDocumentError``.
2. Validate and clamp the ``start_page`` / ``end_page`` range.
3. BiDi sampling: if ``bidi_mode == "auto"``, read up to 5 pages that contain
   Arabic and decide whether the PDF stores text in visual (reversed) or logical
   order (``detect_bidi_mode``). The decision is pooled over the whole document.
4. Per page (``_extract_page``): crop the header/footer margins (each capped at
   1/3 of the page height), find ruled tables, drop overlapping ones, validate
   them. A page that fails is marked ERROR and never sinks the document. A page
   with no text and no tables is marked EMPTY (probably a scan).
5. ``remove_recurring_lines``: drop letterheads and footers that repeat at the
   page edges across many pages.
6. Detect the document language (``ar`` / ``en`` / ``mixed``).
7. Per page, build the Markdown:
   * plan-tree page -> ``_extract_plan_tree``
   * page with ruled tables -> ``_build_page_content`` (text bands between tables
     plus pipe tables, in reading order)
   * otherwise -> ``clean_page_lines`` + ``lines_to_markdown``
8. If no page produced content, raise ``EmptyDocumentError`` (needs OCR).
9. ``render_markdown`` writes frontmatter + body. Each page starts with a
   ``<!-- Page N -->`` marker, which downstream loaders use to track pages.

OUTPUT TYPES
------------
    PageStatus      OK | EMPTY | ERROR
    PageResult      one page: number, status, lines, markdown, message
    DocumentResult  whole document: pages, sha256, lang, bidi_mode, title,
                    plus ``empty_pages``, ``failed_pages`` and ``body``

FUNCTION GUIDE
--------------
Configuration and errors
    ExtractionConfig     margins, password, table/heading switches, recurring-line
                         thresholds, page range, bidi_mode (validated on creation)
    DocumentParserError  base class of CorruptedDocumentError,
                         EncryptedDocumentError, EmptyDocumentError

Unicode and BiDi
    _normalize_unicode   NFKC, strip zero-width chars, soft hyphen, tatweel, controls
    detect_language      'ar' / 'en' / 'mixed' (80 % threshold)
    _ar_logical_score    score words against common logical-order Arabic words
    looks_visual_order   True when Arabic text appears reversed
    fix_arabic_bidi      normalise and, if needed, reorder with python-bidi
    detect_bidi_mode     pool samples -> 'visual' or 'logical'

Line cleaning
    clean_page_lines     normalise, fix BiDi, remove page markers, remove
                         standalone page numbers at the page edges

Headings
    _heading_level       level 1-4 or None: Chapter/Part, Article/Section,
                         numbered outlines, roman outlines, ALL CAPS, and the
                         Arabic الباب / الفصل / المادة / أولاً forms

Text tables (whitespace columns)
    _cells               split on 2+ spaces
    _find_table_blocks   find runs of multi-column lines
    _build_text_table    render such a block as a pipe table

Ruled tables (pdfplumber)
    format_markdown_table  rows -> pipe table (escapes pipes, fixes BiDi)
    is_valid_table         at least 2 rows with 2+ non-empty cells
    _filter_overlapping_tables  keep the inner table when two overlap
    _valid_tables          valid tables only, then overlap resolution
    _chars_to_table_data   rebuild rows from characters if ``extract()`` fails
    _dedupe_nested_cells   drop text repeated by merged/nested pdfplumber cells
    _extract_table_data    extract + dedupe one table

Recurring content
    remove_recurring_lines  drop repeated headers/footers (never headings or
                            table rows)

Markdown rendering
    lines_to_markdown    lines -> headings, bullets, tables, paragraphs
    format_text_block    raw text -> Markdown
    _build_page_content  merge text bands and ruled tables for one page

Page extraction
    _crop_body           crop header/footer, falls back to the full page
    _extract_page        crop + find tables for one page
    _is_plan_tree_page   heuristic: does the page look like an academic plan?
    _extract_plan_tree   ruled tables first, then word-position fallback

Entry points
    parse_pdf            PDF path -> DocumentResult
    render_markdown      DocumentResult -> frontmatter + Markdown string
    _sha256, _is_encryption_error  small helpers

FRONTMATTER KEYS
----------------
source_file, domain, title, total_pages, total_pages_extracted, extracted_at,
lang, char_count, empty_pages, failed_pages, source_sha256, extractor, bidi_mode

DEPENDENCIES
------------
Required: pdfplumber, PyYAML. Optional: python-bidi (visual-order repair),
pdfminer (precise encryption errors).
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # package layout
    from app.services.course_codes import parse_course_codes
except ImportError:  # flat layout (tests / direct script import)
    from course_codes import parse_course_codes  # type: ignore[no-redef]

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
    "detect_bidi_mode",
    "detect_language",
    "fix_arabic_bidi",
    "format_markdown_table",
    "lines_to_markdown",
    "looks_visual_order",
    "parse_pdf",
    "remove_recurring_lines",
    "repair_arabic_word_spacing",
    "render_markdown",
    "EnrollmentRow",
    "StudentRecordResult",
    "StudentRecordError",
    "parse_student_records",
    "parse_student_records_yaml",
    "render_student_records_yaml",
    "write_student_records_yaml",
]

_BIDI_SAMPLE_PAGES = 5

# ---------------------------------------------------------------------------
# Optional / third-party imports exposed at module level for monkeypatching
# ---------------------------------------------------------------------------
try:
    import pdfplumber

    _PDFPLUMBER_VERSION = getattr(pdfplumber, "__version__", "unknown")
except ImportError:  # pragma: no cover
    pdfplumber = None  # type: ignore[assignment]
    _PDFPLUMBER_VERSION = "unknown"

try:
    from pdfminer.pdfdocument import PDFPasswordIncorrect, PDFEncryptionError
except ImportError:  # pragma: no cover

    class PDFPasswordIncorrect(Exception):  # type: ignore[no-redef]
        """Stand-in when pdfminer is unavailable."""

    class PDFEncryptionError(Exception):  # type: ignore[no-redef]
        """Stand-in when pdfminer is unavailable."""


try:
    import yaml as _yaml
except ImportError:  # pragma: no cover
    _yaml = None  # type: ignore[assignment]

try:
    from bidi.algorithm import get_display as _bidi_get_display
except ImportError:  # pragma: no cover
    _bidi_get_display = None

try:
    import openpyxl

    _OPENPYXL_VERSION = getattr(openpyxl, "__version__", "unknown")
except ImportError:  # pragma: no cover
    openpyxl = None
    _OPENPYXL_VERSION = "unknown"

# ===========================================================================
# Exceptions
# ===========================================================================


class DocumentParserError(Exception):
    """Base class for all document-parser errors."""


class CorruptedDocumentError(DocumentParserError):
    """Raised when a PDF cannot be opened due to structural damage."""


class EncryptedDocumentError(DocumentParserError):
    """Raised when encrypted and no/wrong password was supplied."""


class EmptyDocumentError(DocumentParserError):
    """Raised when no text could be extracted from any page."""


class StudentRecordError(DocumentParserError):
    """Raised when a student-enrollment workbook cannot be parsed."""


# ===========================================================================
# Configuration
# ===========================================================================


@dataclass(frozen=True)
class ExtractionConfig:
    """Immutable extraction settings."""

    header_margin: float = 50.0
    footer_margin: float = 50.0
    password: Optional[str] = None
    detect_tables: bool = True
    detect_headings: bool = True
    max_heading_length: int = 120
    recurring_min_pages: int = 3
    recurring_page_ratio: float = 0.5
    recurring_edge_lines: int = 3
    start_page: Optional[int] = None
    end_page: Optional[int] = None
    bidi_mode: str = "auto"

    def __post_init__(self) -> None:
        if self.header_margin < 0:
            raise ValueError("header_margin must be >= 0")
        if self.footer_margin < 0:
            raise ValueError("footer_margin must be >= 0")
        if not (0 < self.recurring_page_ratio <= 1):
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
            raise ValueError("start_page must be <= end_page")
        if self.bidi_mode not in ("auto", "visual", "logical"):
            raise ValueError("bidi_mode must be 'auto', 'visual', or 'logical'")


# ===========================================================================
# Data classes
# ===========================================================================


class PageStatus(str, Enum):
    OK = "ok"
    EMPTY = "empty"
    ERROR = "error"


@dataclass
class PageResult:
    number: int
    status: PageStatus
    lines: List[str] = field(default_factory=list)
    markdown: str = ""
    message: Optional[str] = None


@dataclass
class DocumentResult:
    source_path: Path
    total_pages: int
    total_pages_extracted: int
    pages: List[PageResult] = field(default_factory=list)
    sha256: str = ""
    lang: str = "en"
    bidi_mode: str = "logical"
    title: Optional[str] = None

    @property
    def empty_pages(self) -> List[int]:
        return [p.number for p in self.pages if p.status == PageStatus.EMPTY]

    @property
    def failed_pages(self) -> List[int]:
        return [p.number for p in self.pages if p.status == PageStatus.ERROR]

    @property
    def body(self) -> str:
        parts: List[str] = []
        for p in self.pages:
            if p.status == PageStatus.OK:
                parts.append(f"<!-- Page {p.number} -->")
                if p.markdown:
                    parts.append(p.markdown)
            elif p.status == PageStatus.EMPTY:
                parts.append(f"<!-- Page {p.number}: no extractable text -->")
            else:
                parts.append(f"<!-- Page {p.number}: extraction failed -->")
        return "\n\n".join(parts).strip()


# ===========================================================================
# Unicode / BiDi helpers
# ===========================================================================

# Arabic-script ranges.  U+FEFF (BOM / zero-width no-break space) is excluded
# even though it sits in the Presentation Forms-B block.
_AR_RE = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-\ufefe]")
_LATIN_RE = re.compile(r"[A-Za-z]")
# A run of Arabic-script letters (a single word).
_ARABIC_TOKEN_RE = re.compile(
    r"[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-\ufefe]+"
)
# Two Arabic tokens separated by spaces/tabs (never across a line break or a
# table-cell pipe). PDF extraction sometimes inserts a space inside a word.
_ARABIC_PAIR_RE = re.compile(
    r"([؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-\ufefe]+)"
    r"[ \t]+"
    r"([؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-\ufefe]+)"
)

# Common Arabic words in logical (reading) order used to score BiDi detection.
_COMMON_AR_WORDS = frozenset(
    {
        "في",
        "من",
        "على",
        "إلى",
        "الى",
        "عن",
        "مع",
        "أو",
        "التي",
        "الذي",
        "الذين",
        "هذا",
        "هذه",
        "كل",
        "غير",
        "بعد",
        "قبل",
        "عند",
        "حتى",
        "يجب",
        "يجوز",
        "المادة",
        "الباب",
        "الفصل",
        "القسم",
        "اللائحة",
        "الطالب",
        "الجامعة",
        "الكلية",
        "الدراسة",
        "البرنامج",
        "مجلس",
    }
)


def _normalize_unicode(text: str) -> str:
    """NFKC + strip zero-width / soft-hyphen / BOM / C0-C1 controls."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub("[\u200b-\u200d\u2060\ufeff\u00ad\u0640]", "", text)
    text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F-\x9F]", "", text)
    return text


def detect_language(text: str) -> str:
    """Return 'ar', 'en', or 'mixed'.  Threshold: >= 80 % one script."""
    ar = len(_AR_RE.findall(text))
    la = len(_LATIN_RE.findall(text))
    total = ar + la
    if total == 0:
        return "en"
    ratio = ar / total
    if ratio >= 0.80:
        return "ar"
    if ratio <= 0.20:
        return "en"
    return "mixed"


def _ar_logical_score(words: List[str]) -> int:
    """Score Arabic words for logical (reading) order.  Higher = more logical."""
    score = 0
    for w in words:
        if w in _COMMON_AR_WORDS:
            score += 3
        elif len(w) > 3 and w.startswith("ال"):
            score += 1
        # ة cannot start a word in logical order
        if w.startswith("ة"):
            score -= 3
        # reversed "ال" prefix appears at word END in visual order
        elif len(w) > 3 and w.endswith("لا"):
            score -= 1
    return score


_WS_RE = re.compile(r"\s+")


def _compact(text: str) -> str:
    """Whitespace-free text used for layout-insensitive line comparison."""
    return _WS_RE.sub("", unicodedata.normalize("NFKC", text))


def looks_visual_order(text: str) -> bool:
    """True when Arabic text appears to be stored in visual (reversed) order.

    Uses two complementary checks:
    1. Word-scoring against a vocabulary of common logical-order words
       (fast, works without bidi library).
    2. Round-trip through get_display as a tie-breaker when scores are close
       (requires python-bidi).
    """
    if not _AR_RE.search(text):
        return False
    clean = re.sub(r"[ً-ٰٟـ]", "", text)
    words = [w for w in clean.split() if len(_AR_RE.findall(w)) >= 2]
    if len(words) < 3:
        return False

    as_is = _ar_logical_score(words)
    flipped = _ar_logical_score([w[::-1] for w in words])

    # Strong word-score signal — trust it directly.
    if flipped > 0 and (flipped - as_is) >= max(4, len(words) // 10):
        return True
    if as_is > 0 and (as_is - flipped) >= max(4, len(words) // 10):
        return False

    # Weak signal: assume logical order.  A get_display round-trip cannot act
    # as a tie-breaker here because get_display converts *any* logical Arabic
    # to visual order, so "output changed" is true for both logical and visual
    # input.  Assuming logical is the safe default: it leaves text untouched,
    # whereas a false positive would reverse a correct page.
    logger.debug(
        "Weak BiDi word-score signal (as_is=%d, flipped=%d, words=%d); "
        "assuming logical order",
        as_is,
        flipped,
        len(words),
    )
    return False


# Lam-alef ligatures (لا لأ لإ لآ) are single glyphs whose extracted text is TWO
# characters, already in logical order. Reversing a visual-order line char by char
# would flip that pair too (لا -> ال, لأ -> أل), so in visual mode the pair must be
# stored reversed first and the line reversal then restores it.
_LAM_ALEF_LIGATURES = frozenset({"لا", "لأ", "لإ", "لآ"})


def prepare_ligature_chars(page: Any) -> int:
    """Reverse lam-alef ligature chars on ``page`` in place (visual-order PDFs only).

    Only chars whose text is exactly a two-character ligature are touched, so a real
    alef followed by lam (the definite article) is never altered. Returns the number
    of chars changed. Never raises: a page without a usable ``chars`` list is skipped.
    """
    try:
        chars = page.chars
        changed = 0
        for c in chars:
            text = c.get("text")
            if text in _LAM_ALEF_LIGATURES:
                c["text"] = text[::-1]
                changed += 1
        return changed
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("ligature prep skipped: %s", exc)
        return 0


def fix_arabic_bidi(text: str, mode: str = "auto") -> str:
    """NFKC-normalise and optionally repair BiDi visual order."""
    text = unicodedata.normalize("NFKC", text)
    if not _AR_RE.search(text):
        return text
    if mode == "logical":
        return text
    if _bidi_get_display is None:
        return text
    if mode == "visual" or (mode == "auto" and looks_visual_order(text)):
        return _bidi_get_display(text)
    return text


# Function words that can legitimately stand alone.  Used only by the spacing
# repair: a pair of two of these is a genuine phrase, not a split word.  This
# is a curated list rather than a corpus frequency count because single-letter
# fragments (ة, ت, د, ...) are frequent *precisely because* the PDF split words.
_AR_STANDALONE_WORDS = frozenset(
    {
        "في",
        "من",
        "على",
        "إلى",
        "الى",
        "عن",
        "مع",
        "أو",
        "كل",
        "ما",
        "لم",
        "لن",
        "إن",
        "أن",
        "قد",
        "ثم",
        "بل",
        "هل",
        "هذا",
        "هذه",
        "ذلك",
        "التي",
        "الذي",
        "الذين",
        "كما",
        "حيث",
        "بين",
        "بعد",
        "قبل",
        "عند",
        "حتى",
        "غير",
        "يجب",
        "يجوز",
    }
)


def _arabic_token_frequencies(text: str) -> Counter[str]:
    """Count every Arabic word in ``text`` (used to validate re-joinings)."""
    return Counter(_ARABIC_TOKEN_RE.findall(text))


def _arabic_bigram_frequencies(text: str) -> Counter[Tuple[str, str]]:
    """Count adjacent pairs of genuine standalone words.

    Used as a second guard in :func:`_repair_arabic_spacing_with_freq`: a pair
    that repeatedly occurs as two words in the corpus is a genuine phrase, not
    an extraction artifact.  Only pairs where *both* tokens are curated
    standalone function words are counted, so split fragments (``ف ي``,
    ``البرمجيا ت``) can never make the guard block their own repair.
    """
    matches = list(_ARABIC_TOKEN_RE.finditer(text))
    counts: Counter[Tuple[str, str]] = Counter()
    for left, right in zip(matches, matches[1:]):
        if (
            left.group(0) not in _AR_STANDALONE_WORDS
            or right.group(0) not in _AR_STANDALONE_WORDS
        ):
            continue
        between = text[left.end() : right.start()]
        if not between.strip(" \t"):
            counts[(left.group(0), right.group(0))] += 1
    return counts


def _repair_arabic_spacing_with_freq(
    text: str,
    freq: Counter[str],
    *,
    min_frequency: int = 2,
    max_passes: int = 2,
    bigram_freq: Optional[Counter[Tuple[str, str]]] = None,
) -> str:
    """Join Arabic tokens only when the joined form is an attested word.

    The corpus itself is the dictionary: a space is removed only when the
    concatenated form appears at least ``min_frequency`` times elsewhere in the
    document. This keeps real word boundaries (``من على``) intact while fixing
    extraction artifacts such as ``المعلوما ت`` -> ``المعلومات``.

    Two additional guards protect genuine two-word phrases: a pair is never
    joined when *both* words are independently common standalone words (e.g.
    ``كل ما``, ``في ما``, ``من ما``, ``عن ما``), nor when the pair itself is an
    attested bigram in the corpus.
    """
    if not text or not _AR_RE.search(text):
        return text

    def _join_once(value: str) -> str:
        # Scan token by token (not with re.sub) so a token can be the right
        # half of one pair and the left half of the next. re.sub consumes
        # the right token, which is why a chain such as
        # امن المعلوما ت needs this explicit walk.
        matches = list(_ARABIC_TOKEN_RE.finditer(value))
        if not matches:
            return value
        out: list[str] = []
        cursor = 0
        i = 0
        while i < len(matches):
            token = matches[i]
            out.append(value[cursor : token.start()])
            word = token.group(0)
            j = i
            while j + 1 < len(matches):
                nxt = matches[j + 1]
                between = value[matches[j].end() : nxt.start()]
                if between.strip(" 	"):
                    break
                left_token = matches[j].group(0)
                right_token = nxt.group(0)
                # Two genuine standalone function words -> real phrase
                # (كل ما, في ما, من ما), not a split word.  Single-letter
                # fragments are never standalone words.
                if (
                    len(left_token) >= 2
                    and len(right_token) >= 2
                    and left_token in _AR_STANDALONE_WORDS
                    and right_token in _AR_STANDALONE_WORDS
                ):
                    break
                # The pair itself is an attested bigram -> real phrase.
                if bigram_freq is not None and (
                    bigram_freq.get((left_token, right_token), 0) >= min_frequency
                ):
                    break
                candidate = word + right_token
                if freq.get(candidate, 0) < min_frequency:
                    break
                word = candidate
                j += 1
            out.append(word)
            cursor = matches[j].end()
            i = j + 1
        out.append(value[cursor:])
        return "".join(out)

    for _ in range(max_passes):
        updated = _join_once(text)
        if updated == text:
            break
        text = updated
    return text


def repair_arabic_word_spacing(
    text: str, *, min_frequency: int = 2, max_passes: int = 2
) -> str:
    """Repair spaces accidentally inserted inside Arabic words (P3).

    Uses the document's own Arabic vocabulary as the dictionary, so it never
    invents a word: a pair ``A B`` becomes ``AB`` only when ``AB`` occurs at
    least ``min_frequency`` times in ``text``. English text, table pipes and
    line breaks are never touched.
    """
    freq = _arabic_token_frequencies(text)
    bigram_freq = _arabic_bigram_frequencies(text)
    return _repair_arabic_spacing_with_freq(
        text,
        freq,
        min_frequency=min_frequency,
        max_passes=max_passes,
        bigram_freq=bigram_freq,
    )


def detect_bidi_mode(samples: Iterable[str]) -> str:
    """Pool evidence across samples; return 'visual' or 'logical'."""
    pooled = " ".join(samples)
    if not pooled:
        return "logical"
    return "visual" if looks_visual_order(pooled) else "logical"


# ===========================================================================
# Page-marker / noise cleaning
# ===========================================================================

_PAGE_MARKER_RE = re.compile(
    r"""
    (?:
        (?:page|pg\.?|p\.)\s*[\d٠-٩]+(?:\s*(?:of|من|/)\s*[\d٠-٩]+)?
      | صفحة\s*[\d٠-٩]+(?:\s*(?:من|/)\s*[\d٠-٩]+)?
      | [\d٠-٩]+\s*(?:صفحة|ص\.?)
      | [\d٠-٩]+\s*(?:of|من)\s*[\d٠-٩]+
      | [\d٠-٩]+\s*/\s*[\d٠-٩]+
      | [-–—]\s*[\d٠-٩]+\s*[-–—]
      | \[\s*[\d٠-٩]+\s*\]
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
# Eastern Arabic digits ٠١٢٣٤٥٦٧٨٩ (U+0660–U+0669)
_STANDALONE_NUM_RE = re.compile(r"^(?:\d{1,4}|[٠-٩]{1,4})$")
_ROMAN_RE = re.compile(
    r"^(?=[MDCLXVI])M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$",
    re.IGNORECASE,
)

_BULLET_CHARS = "•●▪◦‣∙·■–—*"
_BULLET_RE = re.compile(rf"^[{re.escape(_BULLET_CHARS)}]\s+")


# Tokens that are valid Roman numerals but also ordinary abbreviations/words.
# They must survive page-edge cleaning (``MD``/``CD``/``MM`` are common
# programme or degree abbreviations; ``mix`` is an English word).
_ROMAN_EDGE_STOPWORDS = frozenset(
    {"mix", "md", "cd", "dc", "mm", "cm", "cc", "mds", "cds"}
)


def _strip_edge_noise(lines: List[str]) -> List[str]:
    """Remove a standalone page number / Roman numeral at the page edges.

    This is a page-level operation: call it once on the whole page, never on
    the text bands between tables, or a legitimate standalone number inside the
    page (for example a year between two tables) would be discarded.
    """
    nb = [i for i, line in enumerate(lines) if line.strip()]
    if not nb:
        return lines
    edge = {nb[0], nb[-1]}
    out: List[str] = []
    for i, line in enumerate(lines):
        if i in edge:
            s = line.strip()
            if _STANDALONE_NUM_RE.fullmatch(s):
                continue
            if (
                _ROMAN_RE.fullmatch(s)
                and len(s) <= 6
                and (s.isupper() or s.islower())
                and s.lower() not in _ROMAN_EDGE_STOPWORDS
            ):
                continue
        out.append(line)
    return out


def clean_page_lines(
    lines: List[str], bidi_mode: str = "auto", strip_edges: bool = True
) -> List[str]:
    """Clean raw text lines from one PDF page (normalise → BiDi → strip markers).

    ``strip_edges`` should be left at its default for a whole page.  Pass
    ``False`` for a text band between tables and strip the assembled page once
    instead (see :func:`_strip_edge_noise`).
    """
    result: List[str] = []
    for raw in lines:
        line = _normalize_unicode(raw)
        line = line.replace("\t", "    ").rstrip()
        if _AR_RE.search(line):
            line = fix_arabic_bidi(line, bidi_mode)
        result.append(line)

    # Remove page-marker lines (full-line match only)
    result = [ln for ln in result if not _PAGE_MARKER_RE.fullmatch(ln.strip())]

    if strip_edges:
        result = _strip_edge_noise(result)
    return result


# ===========================================================================
# Heading detection
# ===========================================================================

_EN_KW_L1 = re.compile(
    r"^(chapter|part)\s+(\d+|[IVXLCDM]+)(?=\s|$|[:：\-–—.)])", re.IGNORECASE
)
_EN_KW_L2 = re.compile(
    r"^(article|section)\s+(\d+|[IVXLCDM]+)(?=\s|$|[:：\-–—.)])", re.IGNORECASE
)

# Roman numeral outline: I. Title  IV) Overview  XII. Appendix
# Uppercase only: ``i) The student must ...`` is prose/a list item, not a
# heading.  The lookahead prevents the numeral group from matching the empty
# string (e.g. a wrapped line that starts with ") Notes").
_ROMAN_OUTLINE_RE = re.compile(
    r"^(?=[IVXLCDM])(X{0,3}(?:IX|IV|V?I{0,3}))[.)]\s+(.+)$"
)

# Numbered outlines (require uppercase or Arabic start after number).
# ``\d{1,3}`` keeps a year such as ``2024.`` from becoming a heading.
_NUM1_RE = re.compile(r"^(\d{1,3})[.)]\s+([A-Z].+)$")
_NUM2_RE = re.compile(r"^(\d+\.\d+)\.?\s+([A-Z؀-ۿ].+)$")
_NUM3_RE = re.compile(r"^(\d+\.\d+\.\d+)\.?\s+([A-Z؀-ۿ].+)$")

# A bare course code is an ALL-CAPS-looking line but is table data, not a title.
_COURSE_CODE_LINE_RE = re.compile(r"^[A-Z]{2,5}\s*\d{3,4}$")
# Lower-case words allowed inside a title (``1. Approval by Dean``).
_TITLE_SMALL_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "at",
        "by",
        "for",
        "from",
        "in",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)


def _title_like(rest: str) -> bool:
    """True when ``rest`` looks like a heading title, not a sentence.

    Numbered outline detection is inherently ambiguous (``12. Approval by Dean
    required`` is a sentence).  Require every word to be capitalised (or a
    small connector word), or the whole title to be upper-case.  Arabic words
    have no case and are accepted as-is.
    """
    words = rest.split()
    if not words:
        return False
    if rest.isupper():
        return True
    for index, word in enumerate(words):
        core = word.strip(".,;:()[]{}'\"،؛")
        if not core:
            continue
        if _AR_RE.search(core):
            continue
        if core[0].isupper():
            continue
        if index > 0 and core.lower() in _TITLE_SMALL_WORDS:
            continue
        return False
    return True


_AR_ORD = (
    r"(?:(?:الحادي|الثاني|الثالث|الرابع|الخامس|السادس|السابع|الثامن|التاسع)\s+عشر"
    r"|ال[أا]ول|الثاني|الثالث|الرابع|الخامس|السادس|السابع|الثامن|التاسع|العاشر)"
)
_AR_L1 = re.compile(
    rf"^(?:الباب|الفصل)\s+(?:{_AR_ORD}|[\d٠-٩]+)\s*(?:$|[:：\-–—]\s*\S)"
)
_AR_ARTICLE_RE = re.compile(
    r"^\s*(?:"
    r"[(\[]?\s*(?:ال)?مادة\s*[)\]]?\s*[(\[]?\s*[\d٠-٩]+\s*[)\]]?"
    r"|[(\[]?\s*[\d٠-٩]+\s*[)\]]?\s*[:：]?\s*[(\[]?\s*(?:ال)?مادة\s*[)\]]?"
    r")"
)
_AR_L2 = re.compile(r"^(المادة|اللائحة|القسم)\s+")
_AR_L3 = re.compile(
    r"^(أولاً|ثانياً|ثالثاً|رابعاً|خامساً|سادساً|سابعاً|"
    r"ثامناً|تاسعاً|عاشراً|بند)\s*[:：]?\s*"
)

_ALL_CAPS_RE = re.compile(r"^[A-Z][A-Z0-9 /\-&:،,.()\']+$")
_BAD_ENDINGS = re.compile(r"[.,;:،؛]$")
_TABLE_ROW_RE = re.compile(r"^\|.+\|$")

_EN_HEADING_DELIMS = ":：-–—.)](["
_AR_HEADING_DELIMS = ":：-–—.)]؛،(["


def _en_heading_remainder_ok(rest: str) -> bool:
    """Reject wrapped sentence continuations after an English keyword.

    ``Article 15 requires approval`` is prose, while ``Article 15: Approval``
    and ``Chapter 12 Introduction`` are headings.
    """
    rest = rest.strip()
    if not rest:
        return True
    if rest[0] in _EN_HEADING_DELIMS:
        return True
    return rest[0].isupper() or rest[0].isdigit() or bool(_AR_RE.search(rest[0]))


def _ar_heading_remainder_ok(rest: str, *, allow_ordinal: bool = False) -> bool:
    """Require an Arabic article heading remainder to be a delimiter/end.

    A one-word Arabic remainder is accepted because document titles such as
    ``اللائحة الداخلية`` are headings, while a wrapped sentence always has a
    verb/object continuation (two or more words).
    """
    rest = rest.strip()
    if not rest:
        return True
    if rest[0] in _AR_HEADING_DELIMS:
        return True
    if allow_ordinal and re.match(
        rf"^(?:{_AR_ORD}[ةه]?|[\d٠-٩]+)\s*(?:$|[:：\-–—.)\]])",
        rest,
    ):
        return True
    if " " not in rest and bool(_AR_RE.search(rest)):
        return True
    return False


def _heading_level(
    line: str, max_length: int = 120, allow_all_caps: bool = True
) -> Optional[int]:
    """Return heading level 1-4 or None."""
    s = line.strip()
    if not s or len(s) > max_length:
        return None
    if _TABLE_ROW_RE.match(s):
        return None
    # Article headings may legitimately end in ':' ("مادة (17):"), so test them
    # before the generic trailing-punctuation rejection.  A wrapped sentence
    # such as "المادة 5 تنص على..." must not become a heading: the remainder
    # after the number has to be empty or start with a delimiter.
    article = _AR_ARTICLE_RE.match(s)
    if article and not re.search(r"[.,;،؛]$", s):
        # Visual-order headings put the number before the article
        # ("23 :(مادة )تقديرات"); the remainder is then the title, not a
        # sentence continuation, so accept it.
        number_first = bool(re.search(r"[\d٠-٩].*مادة", article.group(0)))
        if number_first or _ar_heading_remainder_ok(s[article.end() :]):
            return 2
    if _BAD_ENDINGS.search(s):
        return None

    # English keyword headings
    m = _EN_KW_L1.match(s)
    if (
        m
        and re.match(r"^(\d+|[IVXLCDM]+)$", m.group(2), re.IGNORECASE)
        and _en_heading_remainder_ok(s[m.end() :])
    ):
        return 1

    m = _EN_KW_L2.match(s)
    if (
        m
        and re.match(r"^(\d+|[IVXLCDM]+)$", m.group(2), re.IGNORECASE)
        and _en_heading_remainder_ok(s[m.end() :])
    ):
        return 2

    # Roman numeral outlines (uppercase only; see _ROMAN_OUTLINE_RE)
    m = _ROMAN_OUTLINE_RE.match(s)
    if m:
        rest = m.group(2).strip()
        if rest and rest[0].isupper():
            return 1

    # Numbered outlines (must start uppercase after the number).  Require a
    # title-like remainder so a sentence such as "2.0 GPA required" or
    # "12. Approval by Dean required" stays prose.
    m = _NUM3_RE.match(s)
    if m and _title_like(m.group(2)):
        return 4
    m = _NUM2_RE.match(s)
    if m and not m.group(1).endswith(".0") and _title_like(m.group(2)):
        return 3
    m = _NUM1_RE.match(s)
    if (
        m
        and re.search(r"[A-Za-z؀-ۿ]", m.group(2))
        and _title_like(m.group(2))
    ):
        return 2

    # Arabic keywords
    if _AR_L1.match(s):
        return 1
    m = _AR_L2.match(s)
    if m and _ar_heading_remainder_ok(s[m.end() :], allow_ordinal=True):
        return 2
    # Short keyword headings only: a wrapped "ثانياً: يشترط ..." line is prose.
    if _AR_L3.match(s) and len(s) <= 60:
        return 3

    # ALL-CAPS (≥ 3 chars, ≤ 12 words).  A bare course code such as
    # "CSC 101" also matches _ALL_CAPS_RE but is table data, not a heading.
    if (
        allow_all_caps
        and _ALL_CAPS_RE.match(s)
        and len(s) >= 3
        and not _COURSE_CODE_LINE_RE.fullmatch(s)
    ):
        if len(s.split()) <= 12:
            return 2

    return None


# ===========================================================================
# Whitespace-column table helpers
# ===========================================================================


def _cells(line: str) -> List[str]:
    """Split on 2+ spaces → non-empty cell strings.

    Using 2+ spaces (not single space) avoids splitting Arabic prose words
    that are naturally separated by single spaces.
    """
    return [c.strip() for c in re.split(r"  +", line.strip()) if c.strip()]


def _find_table_blocks(lines: List[str]) -> List[Tuple[int, int]]:
    """Return (start, end) pairs for contiguous multi-column line runs."""
    is_multi = [len(_cells(ln)) >= 2 for ln in lines]
    blocks: List[Tuple[int, int]] = []
    i = 0
    while i < len(lines):
        if is_multi[i]:
            j = i + 1
            while j < len(lines):
                if is_multi[j]:
                    j += 1
                elif lines[j].startswith("  ") and lines[j].strip():
                    j += 1  # indented continuation
                else:
                    break
            if j - i >= 2:
                blocks.append((i, j))
            i = j
        else:
            i += 1
    return blocks


def _build_text_table(rows: List[List[str]]) -> Optional[str]:
    """Render whitespace-column rows as a Markdown table, or None if not table-like."""
    if not rows:
        return None
    multi_rows = sum(1 for r in rows if len(r) >= 2)
    if multi_rows < 2 or max(len(r) for r in rows) < 2:
        return None
    return format_markdown_table(rows)


_CODE_PREFIX_RE = re.compile(r"^[A-Z]{2,5}$")
_CODE_SUFFIX_RE = re.compile(r"^\d{3,4}$")
_PARTIAL_CODE_RE = re.compile(r"^([A-Z]{2,5})\s*(\d{1,2})$")
# A complete course-data cell: full code (``CSC 313``), partial/track code
# (``CSC/AIS 4xx``), or the placeholder form used for electives.
_COURSE_DATA_CELL_RE = re.compile(
    r"^[A-Z]{2,5}(?:\s*/\s*[A-Z]{2,5})?\s*\d{1,4}(?:xx)?$|^XXXX\s+XXX$"
)


def _course_prefix(value: str) -> str:
    """Return the department prefix of a course-like cell."""
    return value.split()[0].split("/")[0].upper()

# Summary / non-course prefixes that must never be treated as course codes.
_NON_CODE_PREFIXES = frozenset(
    {
        "TOTAL",
        "SUBTOTAL",
        "SUM",
        "GRAND",
        "AVG",
        "AVERAGE",
        "NET",
        "CREDIT",
        "CREDITS",
        "HOURS",
        "COUNT",
        "NUM",
        "NUMBER",
        "NO",
        "ALL",
        "MIN",
        "MAX",
    }
)


def _join_code_fragments(left: str, right: str) -> Optional[str]:
    """Return a rejoined course code when ``left`` + ``right`` form one.

    Handles ``MATH`` + ``202`` and ``CSEC 29`` + ``1`` (both observed in the
    2025 bylaws tables). Returns ``None`` when the pair is not a split code.
    """
    if _CODE_PREFIX_RE.match(left) and _CODE_SUFFIX_RE.match(right):
        return f"{left} {right}"
    match = _PARTIAL_CODE_RE.match(left)
    if match and re.fullmatch(r"\d{1,2}", right):
        digits = match.group(2) + right
        if 3 <= len(digits) <= 4:
            return f"{match.group(1)} {digits}"
    return None


def _course_code_prefixes(data: List[List[Any]]) -> set:
    """Collect course-code prefixes attested in a table's first three columns."""
    prefixes: set = set()
    for row in data:
        cells = [_norm_cell(str(c)) if c is not None else "" for c in row]
        for i in range(min(3, len(cells) - 1)):
            left, right = cells[i], cells[i + 1]
            if _CODE_PREFIX_RE.fullmatch(left) and _CODE_SUFFIX_RE.fullmatch(right):
                if left not in _NON_CODE_PREFIXES:
                    prefixes.add(left)
                continue
            partial = _PARTIAL_CODE_RE.fullmatch(left)
            if partial and re.fullmatch(r"\d{1,2}", right):
                if partial.group(1) not in _NON_CODE_PREFIXES:
                    prefixes.add(partial.group(1))
                continue
            full = re.fullmatch(r"([A-Z]{2,5})\s+\d{3,4}", left)
            if full and full.group(1) not in _NON_CODE_PREFIXES:
                prefixes.add(full.group(1))
    return prefixes


def _looks_like_course_table(data: List[List[Any]]) -> bool:
    """True when a table is a course table rather than a summary/info table.

    A summary table such as ``| Subject | Credits | / | CS | 138 |`` must not
    have its numeric column merged into the label cell.  A real course table is
    identified by a strong column header (``Code`` / ``Course Title`` /
    ``Prerequisite``) plus repeated course-code evidence.  Headers are sometimes
    spread over several rows (``Course`` / ``Course Title`` / ``Code``), so the
    first few rows are inspected rather than only the first row.
    """
    if not data or len(data) < 2:
        return False
    header = " ".join(
        _norm_cell(str(c))
        for row in data[:6]
        for c in row
        if c is not None
    ).lower()
    header_hit = bool(
        re.search(r"\bcode\b|\bcourse\s+title\b|\bprereq\w*", header)
    )

    complete = 0
    partial = 0
    suffix_pairs = 0
    course_like = 0
    for row in data:
        cells = [_norm_cell(str(c)) if c is not None else "" for c in row]
        for i in range(min(3, len(cells) - 1)):
            left, right = cells[i], cells[i + 1]
            full = re.fullmatch(r"([A-Z]{2,5})\s+\d{3,4}", left)
            if full:
                if full.group(1) not in _NON_CODE_PREFIXES:
                    complete += 1
                continue
            if _CODE_PREFIX_RE.fullmatch(left) and _CODE_SUFFIX_RE.fullmatch(right):
                if left not in _NON_CODE_PREFIXES:
                    suffix_pairs += 1
                continue
            if _PARTIAL_CODE_RE.fullmatch(left) and re.fullmatch(r"\d{1,2}", right):
                partial += 1

        # Track codes that use the partial/track/placeholder forms
        # (``CSC/AIS 4xx``, ``XXXX XXX``) or are split across cells.
        for cell in cells[:3]:
            if (
                _COURSE_DATA_CELL_RE.fullmatch(cell)
                and _course_prefix(cell) not in _NON_CODE_PREFIXES
            ):
                course_like += 1
                break
        else:
            for i in range(min(3, len(cells) - 1)):
                joined = _join_code_fragments(cells[i], cells[i + 1])
                if joined and _course_prefix(joined) not in _NON_CODE_PREFIXES:
                    course_like += 1
                    break

    if complete >= 2:
        return True
    return header_hit and (
        complete >= 1
        or partial >= 1
        or suffix_pairs >= 1
        or course_like >= 1
    )


def _join_split_code_cells(
    cells: List[str], allowed_prefixes: Optional[set] = None
) -> List[str]:
    """Rejoin a course code split over two adjacent cells (P1).

    The second cell is blanked rather than removed, so the remaining columns
    keep their original positions. Only the first three cells are considered,
    which avoids touching credit/workload columns. ``allowed_prefixes`` limits
    the repair to prefixes attested in the same table; summary prefixes such as
    ``TOTAL`` are always rejected.
    """
    out = list(cells)
    for i in range(min(3, len(out) - 1)):
        left = re.sub(r"\s+", " ", out[i]).strip()
        right = re.sub(r"\s+", " ", out[i + 1]).strip()
        if not left or not right:
            continue
        joined = _join_code_fragments(left, right)
        if not joined:
            continue
        prefix = joined.split()[0]
        if prefix in _NON_CODE_PREFIXES:
            continue
        if allowed_prefixes is not None and prefix not in allowed_prefixes:
            continue
        out[i] = joined
        out[i + 1] = ""
        break
    return out


def _is_course_data_row(row: Sequence[Any]) -> bool:
    """True when the row carries a real course code in its first three cells."""
    cells = [_norm_cell(str(value)) if value is not None else "" for value in row]
    for text in cells[:3]:
        if (
            text
            and _COURSE_DATA_CELL_RE.fullmatch(text)
            and _course_prefix(text) not in _NON_CODE_PREFIXES
        ):
            return True
    # The code may be split across two cells (``AIS`` + ``291``), which is
    # exactly the case the table renderer repairs later.
    for i in range(min(3, len(cells) - 1)):
        joined = _join_code_fragments(cells[i], cells[i + 1])
        if joined and _course_prefix(joined) not in _NON_CODE_PREFIXES:
            return True
    return False


_HEADER_WORD_SET = (
    "course",
    "code",
    "title",
    "credit",
    "credits",
    "hour",
    "hours",
    "lecture",
    "tutorial",
    "lab",
    "prerequisite",
    "prerequisites",
    "contact",
    "weekly",
    "student",
    "workload",
    "number",
    "weeks",
)
_HEADER_FILLER_RE = re.compile(
    r"\b(?:course|code|title|credits?|hours?|lecture|tutorial|lab|prereq\w*"
    r"|contact|weekly|student|workload|number|weeks|in|of|and|per|the|a)\b",
    re.IGNORECASE,
)


def _row_text_cells(row: Sequence[Any]) -> List[str]:
    return [
        re.sub(r"\s+", " ", str(cell)).strip()
        for cell in row
        if cell is not None and str(cell).strip()
    ]


def _is_blank_row(row: Sequence[Any]) -> bool:
    return not _row_text_cells(row)


def _is_header_only_row(row: Sequence[Any]) -> bool:
    """True for a row made only of column-header words."""
    nonempty = _row_text_cells(row)
    if not nonempty or any(_COURSE_DATA_CELL_RE.fullmatch(c) for c in nonempty):
        return False
    for cell in nonempty:
        remainder = _HEADER_FILLER_RE.sub("", cell)
        remainder = re.sub(r"[\s\d.,:;/()\-–—]+", "", remainder)
        # ``C.H.`` is a common abbreviation for the credit-hours column.
        if remainder and remainder.lower() != "ch":
            return False
    return True


def _is_header_fragment_row(row: Sequence[Any]) -> bool:
    """True for a row holding only part of a split header word.

    The BMD tables extract ``Lecture`` as ``Lect`` + ``ure`` and ``Tutorial``
    as ``Tutor`` + ``ial``.  Both halves are header material and must not be
    mistaken for a prose title or a data row.
    """
    nonempty = [cell.lower() for cell in _row_text_cells(row)]
    if not nonempty or any(_COURSE_DATA_CELL_RE.fullmatch(c) for c in nonempty):
        return False
    for cell in nonempty:
        if not cell.isalpha() or len(cell) > 5:
            return False
        if not any(
            word.startswith(cell) or word.endswith(cell)
            for word in _HEADER_WORD_SET
        ):
            return False
    return True


def _join_header_fragments(parts: Sequence[str]) -> str:
    """Join header cells, closing a word split across rows without a space."""
    out = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if out:
            prev = out.split()[-1].lower()
            nxt = part.lower()
            if (
                prev.isalpha()
                and nxt.isalpha()
                and any(
                    word.startswith(prev) and word == prev + nxt
                    for word in _HEADER_WORD_SET
                )
            ):
                out += part
                continue
        out = (out + " " + part).strip()
    return out


def _merge_course_header_rows(rows: Sequence[Sequence[Any]]) -> List[str]:
    """Combine a multi-row course-table header into one Markdown header row.

    Plan tables commonly spread their column labels over several rows and
    leave the very first row blank::

        |  |  |  |  |
        | Course |  |  |  |
        |  | Course Title | Credit | Prerequisites |
        | Code |  |  |  |

    Markdown has only one header row.  Without this merge the blank first row
    becomes the header, so every continuation chunk repeats ``|  |  |  |``
    instead of the real column labels.  A word split over two rows
    (``Lect`` / ``ure``) is closed without inserting a space.
    """
    ncols = max(len(row) for row in rows)
    merged: List[str] = []
    for col in range(ncols):
        parts: List[str] = []
        for row in rows:
            value = row[col] if col < len(row) else None
            text = _norm_cell(str(value)) if value is not None else ""
            if not text:
                continue
            if parts and parts[-1].casefold() == text.casefold():
                continue
            parts.append(text)
        merged.append(_join_header_fragments(parts))
    return merged


def _first_course_row_index(data: Sequence[Sequence[Any]]) -> Optional[int]:
    for index, row in enumerate(data):
        if _is_course_data_row(row):
            return index
    return None


def _split_course_table_leading(
    data: Sequence[Sequence[Any]],
) -> Tuple[List[Sequence[Any]], List[Sequence[Any]], int]:
    """Split the rows above the first course into titles, header and body.

    A single-cell row that is not header vocabulary is a prose title such as
    ``Basic Computing Sciences (38 credit hours)`` or
    ``Compulsory: 38 credit hours``.  It belongs above the table, not in its
    header.  A multi-cell non-header row is a half-row continued from the
    previous page, so it stays in the body for the cross-page repair.
    """
    first = _first_course_row_index(data)
    if first is None:
        return [], [], len(data)
    titles: List[Sequence[Any]] = []
    header_rows: List[Sequence[Any]] = []
    body_start = first
    for index, row in enumerate(data[:first]):
        if (
            _is_blank_row(row)
            or _is_header_only_row(row)
            or _is_header_fragment_row(row)
        ):
            header_rows.append(row)
        elif len(_row_text_cells(row)) == 1:
            titles.append(row)
        else:
            body_start = index
            break
    return titles, header_rows, body_start


def _is_description_table(data: Sequence[Sequence[Any]]) -> bool:
    head = " ".join(
        str(cell) for row in data[:2] for cell in row if cell is not None
    ).lower()
    return "course code:" in head or "course title:" in head


def _is_study_plan_table(data: Sequence[Sequence[Any]]) -> bool:
    head = " ".join(
        str(cell) for row in data[:4] for cell in row if cell is not None
    ).lower()
    if "study plan" in head:
        return True
    # Side-by-side semester columns always carry a year title; a requirement
    # table titled "Summer Semester" must not be mistaken for a study plan.
    return "semester" in head and "year" in head


def _course_header_row_count(data: List[List[Any]]) -> int:
    """Return how many leading rows make up a course-table header.

    ``1`` keeps the historical behaviour (first row is the header).  A larger
    value means the table has a multi-row header before its first course row.
    """
    for index, row in enumerate(data):
        if _is_course_data_row(row):
            return max(1, index)
    return 1


def format_markdown_table(data: List[List[Any]], bidi_mode: str = "auto") -> str:
    """Render list-of-rows as a GitHub Markdown pipe table."""
    if not data:
        return ""
    ncols = max(len(row) for row in data)
    if ncols < 2:
        return ""

    course_table = _looks_like_course_table(data)
    allowed_prefixes = _course_code_prefixes(data) if course_table else None

    special = _is_description_table(data) or _is_study_plan_table(data)
    title_rows: List[Sequence[Any]] = []
    first_course = _first_course_row_index(data) if course_table else None

    if course_table and not special and first_course is not None:
        title_rows, header_rows, body_start = _split_course_table_leading(data)
        if header_rows:
            header_row: List[Any] = _merge_course_header_rows(header_rows)
        else:
            # A continuation table can start directly with course data.
            # Markdown needs a header row, so use an empty one rather than
            # promoting a data row to the header (issue #1).
            header_row = [""] * ncols
        rows = [header_row] + list(data[body_start:])
    else:
        header_row_count = _course_header_row_count(data) if course_table else 1
        if header_row_count > 1:
            header_row = _merge_course_header_rows(data[:header_row_count])
            rows = [header_row] + data[header_row_count:]
        else:
            rows = data

    def _cell(v: Any) -> str:
        if v is None:
            return ""
        s = re.sub(r"\s+", " ", str(v)).strip()
        if _AR_RE.search(s):
            s = fix_arabic_bidi(s, bidi_mode)
        return s.replace("|", r"\|")

    def _pad(row: List[Any]) -> List[str]:
        cells = [_cell(v) for v in row]
        if course_table:
            cells = _join_split_code_cells(cells, allowed_prefixes)
        while len(cells) < ncols:
            cells.append("")
        return cells

    out: List[str] = []
    for i, row in enumerate(rows):
        out.append("| " + " | ".join(_pad(row)) + " |")
        if i == 0:
            out.append("| " + " | ".join(["---"] * ncols) + " |")
    table = "\n".join(out)

    prefix: List[str] = []
    for row in title_rows:
        text = " ".join(
            _cell(cell)
            for cell in row
            if cell is not None and str(cell).strip()
        )
        if text:
            prefix.append(text)
    return "\n\n".join(prefix + [table]) if prefix else table


def is_valid_table(data: Optional[List[List[Any]]]) -> bool:
    """True when data has ≥ 2 rows each with ≥ 2 non-empty cells."""
    if not data or len(data) < 2:
        return False

    def _real(c: Any) -> bool:
        return c is not None and bool(str(c).strip())

    return sum(1 for row in data if sum(1 for c in row if _real(c)) >= 2) >= 2


# ===========================================================================
# Overlap filtering
# ===========================================================================


def _filter_overlapping_tables(tables: List[Any]) -> List[Any]:
    if not tables:
        return []

    def _area(t: Any) -> float:
        x0, y0, x1, y1 = t.bbox
        return max(0.0, x1 - x0) * max(0.0, y1 - y0)

    def _overlap_ratio(a: Any, b: Any) -> float:
        ax0, ay0, ax1, ay1 = a.bbox
        bx0, by0, bx1, by1 = b.bbox
        ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
        iy = max(0.0, min(ay1, by1) - max(ay0, by0))
        min_a = min(_area(a), _area(b))
        return ix * iy / min_a if min_a > 0 else 0.0

    kept: List[Any] = []
    for t in sorted(tables, key=_area):  # smallest first -> inner wins
        if not any(_overlap_ratio(t, k) > 0.3 for k in kept):
            kept.append(t)
    kept.sort(key=lambda t: t.bbox[1])
    return kept


# ===========================================================================
# Recurring-line removal
# ===========================================================================


def _norm(line: str) -> str:
    """Layout- and Unicode-insensitive key for recurring-line matching.

    ``_normalize_unicode`` folds presentation forms / tatweel / zero-width
    characters; ``_compact`` removes every whitespace run so a letterhead that
    differs only by spacing still matches across pages.
    """
    return _compact(_normalize_unicode(line)).lower()


def _recurring_norm(line: str, bidi_mode: str = "auto") -> str:
    """Normalized key for a *raw* line, applying the same BiDi repair as render.

    Rendered Markdown has already been through ``fix_arabic_bidi``.  In visual
    mode a raw visual-order letterhead and its rendered logical-order form
    normalize differently unless the key is repaired the same way.
    """
    text = _normalize_unicode(line)
    if _AR_RE.search(text):
        text = fix_arabic_bidi(text, bidi_mode)
    return _compact(text).lower()


def _recurring_line_keys(
    pages: List[List[str]],
    cfg: Optional[ExtractionConfig] = None,
    bidi_mode: str = "auto",
) -> set:
    """Return the normalized edge-line keys that recur across ``pages``."""
    if cfg is None:
        cfg = ExtractionConfig()
    n = len(pages)
    if n == 0 or n < cfg.recurring_min_pages:
        return set()

    threshold = max(cfg.recurring_min_pages, math.ceil(n * cfg.recurring_page_ratio))
    edge = cfg.recurring_edge_lines

    def _edge_keys(page: List[str]) -> set:
        nb = [ln for ln in page if ln.strip()]
        cands = nb[:edge] + nb[-edge:] if len(nb) > 2 * edge else nb
        return {
            _recurring_norm(ln, bidi_mode) for ln in cands if ln.strip()
        }

    counts: Counter = Counter()
    for page in pages:
        for k in _edge_keys(page):
            counts[k] += 1

    return {k for k, c in counts.items() if c >= threshold}


def _drop_recurring_markdown_lines(
    markdown: str,
    keys: set,
    cfg: ExtractionConfig,
) -> str:
    """Remove rendered lines whose normalized text is a recurring edge line.

    Table pages are rebuilt from the raw cropped body, so a letterhead that
    survived the margin crop has to be filtered out again here.
    """
    if not markdown or not keys:
        return markdown
    kept: List[str] = []
    for line in markdown.splitlines():
        stripped = line.strip()
        # Compare the rendered text, not its Markdown decoration.
        candidate = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)
        candidate = re.sub(r"^\s*[-*+]\s+", "", candidate)
        if (
            stripped
            and _norm(candidate) in keys
            and not _TABLE_ROW_RE.match(stripped)
            and _heading_level(
                candidate,
                max_length=cfg.max_heading_length,
                allow_all_caps=False,
            )
            is None
        ):
            continue
        kept.append(line)
    return "\n".join(kept)


def remove_recurring_lines(
    pages: List[List[str]],
    cfg: Optional[ExtractionConfig] = None,
    bidi_mode: str = "auto",
) -> List[List[str]]:
    """Remove lines that recur at page edges across many pages. Never mutates input."""
    if cfg is None:
        cfg = ExtractionConfig()
    n = len(pages)
    if n == 0:
        return []
    if n < cfg.recurring_min_pages:
        return [list(p) for p in pages]

    edge = cfg.recurring_edge_lines
    recurring = _recurring_line_keys(pages, cfg, bidi_mode)

    def _edge_keys(page: List[str]) -> set:
        nb = [ln for ln in page if ln.strip()]
        cands = nb[:edge] + nb[-edge:] if len(nb) > 2 * edge else nb
        return {
            _recurring_norm(ln, bidi_mode) for ln in cands if ln.strip()
        }

    def _clean(page: List[str]) -> List[str]:
        keys = _edge_keys(page)
        # Only protect lines inside a real multi-line table block, not any
        # single line that happens to contain a double space.
        in_table = {i for s, e in _find_table_blocks(page) for i in range(s, e)}
        out: List[str] = []
        for i, line in enumerate(page):
            k = _recurring_norm(line, bidi_mode)
            drop = (
                k in recurring
                and k in keys
                and i not in in_table
                # A recurring ALL-CAPS line is a letterhead, not a heading.
                and _heading_level(
                    line, max_length=cfg.max_heading_length, allow_all_caps=False
                )
                is None
                and not _TABLE_ROW_RE.match(line.strip())
            )
            if not drop:
                out.append(line)
        return out

    return [_clean(p) for p in pages]


# ===========================================================================
# Markdown rendering
# ===========================================================================


def format_text_block(text: str, cfg: ExtractionConfig) -> str:
    """Format a raw text string → Markdown (heading + table detection)."""
    if not text or not text.strip():
        return ""
    return lines_to_markdown(text.splitlines(), cfg)


def lines_to_markdown(
    lines: Sequence[str],
    cfg: Optional[ExtractionConfig] = None,
) -> str:
    """Convert cleaned text lines to Markdown."""
    if cfg is None:
        cfg = ExtractionConfig()
    lines = list(lines)
    if not any(ln.strip() for ln in lines):
        return ""

    max_hl = cfg.max_heading_length
    table_ranges: Dict[int, int] = {}
    table_mds: Dict[int, str] = {}

    if cfg.detect_tables:
        for start, end in _find_table_blocks(lines):
            rows: List[List[str]] = []
            for bl in lines[start:end]:
                if bl.startswith("  ") and bl.strip() and rows:
                    rows[-1][-1] = (
                        (rows[-1][-1] + " " + bl.strip()) if rows[-1] else bl.strip()
                    )
                else:
                    rows.append(_cells(bl))
            md = _build_text_table(rows)
            if md:
                for i in range(start, end):
                    table_ranges[i] = end
                table_mds[start] = md

    out: List[str] = []
    i = 0
    while i < len(lines):
        if i in table_mds:
            out.extend(["", table_mds[i], ""])  # blank lines around tables
            i = table_ranges[i]
            continue
        if i in table_ranges:
            i += 1
            continue

        s = lines[i].strip()
        if not s:
            out.append("")
            i += 1
            continue

        if cfg.detect_headings:
            level = _heading_level(s, max_length=max_hl)
            if level is not None:
                out.extend(["", "#" * level + " " + re.sub(r"\s+", " ", s), ""])
                i += 1
                continue

        m = _BULLET_RE.match(s)
        if m:
            out.append("- " + s[m.end() :])
            i += 1
            continue

        out.append(re.sub(r"\s+", " ", s))  # always collapse all whitespace
        i += 1

    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ===========================================================================
# Cross-page table repair
# ===========================================================================

_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
_CONTINUATION_NOTE_PREFIX = "*Table continues from page"


def _is_table_line(line: str) -> bool:
    return bool(_TABLE_LINE_RE.match(line))


def _is_table_separator_line(line: str) -> bool:
    if not _is_table_line(line):
        return False
    cells = _table_cells(line)
    return bool(cells) and all(_TABLE_SEPARATOR_CELL_RE.match(c) for c in cells)


def _table_cells(line: str) -> List[str]:
    r"""Split a rendered Markdown row into cells (honours escaped ``\|``)."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]


def _render_table_row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _looks_like_course_row(cells: Sequence[str]) -> bool:
    """True when the first cell is a course code (full or partial).

    The suffix must contain at least one digit.  Without that requirement a
    header word such as ``Course`` or ``Credit`` (2-5 letters, no digits) was
    treated as course data, which could mislabel a schema change across pages.
    """
    return bool(cells) and bool(
        re.fullmatch(
            r"[A-Z]{2,5}(?:\s*/\s*[A-Z]{2,5})?\s*\d{1,4}(?:xx)?",
            cells[0].strip(),
        )
    )


def _last_table_line_index(lines: Sequence[str]) -> Optional[int]:
    for index in range(len(lines) - 1, -1, -1):
        if _is_table_line(lines[index]):
            return index
        if lines[index].strip():
            return None
    return None


def _first_table_line_index(lines: Sequence[str]) -> Optional[int]:
    for index, line in enumerate(lines):
        if _is_table_line(line):
            return index
        if line.strip() and not line.lstrip().startswith(_CONTINUATION_NOTE_PREFIX):
            return None
    return None


def _is_blank_table_line(line: str) -> bool:
    return _is_table_line(line) and not any(
        cell.strip() for cell in _table_cells(line)
    )


def _first_table_body_line_index(lines: Sequence[str]) -> Optional[int]:
    """First table row that carries data, skipping an empty header row.

    Tables whose first row is course data are rendered with a blank header
    (issue #1).  Cross-page repairs must inspect the first real row, not the
    placeholder header.
    """
    start = _first_table_line_index(lines)
    if start is None:
        return None
    if (
        start + 2 < len(lines)
        and _is_table_separator_line(lines[start + 1])
        and _is_blank_table_line(lines[start])
    ):
        return start + 2
    return start


def _repair_split_table_row(
    prev_markdown: str, curr_markdown: str, prev_page: int
) -> tuple[str, str, bool]:
    """Merge one logical table row split across a page break (P1).

    Example: page 24 ends with ``| MATH | Probability ... | Analytical |`` and
    page 25 starts with ``| 202 | ... | Geometry |``. The two halves are joined
    on the page where the row started, and the half-row (plus the separator the
    renderer added after it) is removed from the continuation page.
    """
    prev_lines = prev_markdown.splitlines()
    curr_lines = curr_markdown.splitlines()
    pi = _last_table_line_index(prev_lines)
    ci = _first_table_line_index(curr_lines)
    bi = _first_table_body_line_index(curr_lines)
    if pi is None or ci is None or bi is None:
        return prev_markdown, curr_markdown, False
    if ci + 1 >= len(curr_lines) or not _is_table_separator_line(curr_lines[ci + 1]):
        return prev_markdown, curr_markdown, False

    prev_cells = _table_cells(prev_lines[pi])
    curr_cells = _table_cells(curr_lines[bi])
    if len(prev_cells) != len(curr_cells) or not prev_cells or not curr_cells:
        return prev_markdown, curr_markdown, False
    if not _CODE_PREFIX_RE.match(prev_cells[0]) or not re.fullmatch(
        r"\d{1,4}", curr_cells[0]
    ):
        return prev_markdown, curr_markdown, False

    merged: List[str] = []
    for left, right in zip(prev_cells, curr_cells):
        if not right:
            merged.append(left)
        elif not left:
            merged.append(right)
        else:
            merged.append(f"{left} {right}".strip())
    if not re.fullmatch(r"[A-Z]{2,5}\s+\d{3,4}", merged[0]):
        return prev_markdown, curr_markdown, False

    prev_lines[pi] = _render_table_row(merged)
    if bi == ci:
        del curr_lines[ci : ci + 2]
    else:
        # Keep the empty header and its separator; only the half-row moves.
        del curr_lines[bi]
    note = f"*Table continues from page {prev_page}.*"
    curr_lines[ci:ci] = [note, ""]
    return "\n".join(prev_lines), "\n".join(curr_lines), True


def _label_table_schema_change(
    prev_markdown: str, curr_markdown: str, prev_page: int
) -> str:
    """Label a continuation table whose column layout changed (P2)."""
    prev_lines = prev_markdown.splitlines()
    curr_lines = curr_markdown.splitlines()
    pi = _last_table_line_index(prev_lines)
    ci = _first_table_line_index(curr_lines)
    bi = _first_table_body_line_index(curr_lines)
    if pi is None or ci is None or bi is None:
        return curr_markdown
    if any(line.lstrip().startswith(_CONTINUATION_NOTE_PREFIX) for line in curr_lines[:ci]):
        return curr_markdown

    # Only label a genuine continuation: both the previous page's last row
    # and the current page's first row must look like course data rows. This
    # avoids labelling a new table that merely starts after another table.
    if not _looks_like_course_row(_table_cells(prev_lines[pi])):
        return curr_markdown
    if not _looks_like_course_row(_table_cells(curr_lines[bi])):
        return curr_markdown

    # The header is the first row of the last contiguous table block.
    start = pi
    while start - 1 >= 0 and _is_table_line(prev_lines[start - 1]):
        start -= 1
    prev_columns = len(_table_cells(prev_lines[start]))
    curr_columns = len(_table_cells(curr_lines[bi]))
    if prev_columns == curr_columns:
        return curr_markdown

    note = (
        f"*Table continues from page {prev_page}; column layout changed from "
        f"{prev_columns} to {curr_columns} columns.*"
    )
    curr_lines[ci:ci] = [note, ""]
    return "\n".join(curr_lines)


def _repair_cross_page_tables(pages: Sequence[PageResult]) -> None:
    """Run the cross-page table repairs over adjacent OK pages."""
    for index in range(len(pages) - 1):
        prev, curr = pages[index], pages[index + 1]
        if (
            prev.status != PageStatus.OK
            or curr.status != PageStatus.OK
            or not prev.markdown
            or not curr.markdown
            or curr.number != prev.number + 1
        ):
            continue
        prev_md, curr_md, changed = _repair_split_table_row(
            prev.markdown, curr.markdown, prev.number
        )
        if changed:
            prev.markdown = prev_md
            curr.markdown = curr_md
        curr.markdown = _label_table_schema_change(
            prev.markdown, curr.markdown, prev.number
        )
        # Keep PageResult.lines consistent with the repaired markdown.
        prev.lines = [ln for ln in prev.markdown.splitlines() if ln.strip()]
        curr.lines = [ln for ln in curr.markdown.splitlines() if ln.strip()]


def _repair_arabic_spacing_in_pages(pages: Sequence[PageResult]) -> None:
    """Apply the corpus-dictionary Arabic spacing repair to every page."""
    corpus = "\n\n".join(page.markdown for page in pages if page.markdown)
    if not corpus:
        return
    freq = _arabic_token_frequencies(corpus)
    bigram_freq = _arabic_bigram_frequencies(corpus)
    for page in pages:
        if not page.markdown:
            continue
        repaired = _repair_arabic_spacing_with_freq(
            page.markdown, freq, bigram_freq=bigram_freq
        )
        if repaired != page.markdown:
            page.markdown = repaired
            page.lines = [line for line in repaired.splitlines() if line.strip()]


# ===========================================================================
# Core page extraction helpers
# ===========================================================================


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _crop_body(page: Any, cfg: ExtractionConfig) -> Any:
    """Return the page cropped to the body zone (header/footer stripped).
    Returns the original page unchanged on degenerate or failed crops."""
    try:
        bbox = getattr(page, "bbox", None)
        if bbox is not None:
            x0, y0, x1, y1 = (float(v) for v in bbox)
        else:
            x0, y0 = 0.0, 0.0
            x1, y1 = float(page.width), float(page.height)
        h = y1 - y0
        w = x1 - x0
        if h <= 0 or w <= 0:
            return page
        cap = h / 3.0
        top = y0 + min(cfg.header_margin, cap)
        bottom = y1 - min(cfg.footer_margin, cap)
        if bottom <= top:
            return page
        return page.within_bbox((x0, top, x1, bottom), relative=False)
    except Exception:
        return page


def _chars_to_table_data(body: Any, table: Any) -> Optional[List[List[Optional[str]]]]:
    """Reconstruct table rows from body chars when t.extract() fails."""
    try:
        chars = list(body.chars)
    except Exception:
        return None
    rows: List[List[Optional[str]]] = []
    for row in getattr(table, "rows", ()) or ():
        row_cells = getattr(row, "cells", ()) or ()
        row_data: List[Optional[str]] = []
        for cell in row_cells:
            if cell is None:
                row_data.append(None)
                continue
            x0, top, x1, bottom = cell
            cell_chars = sorted(
                [
                    c
                    for c in chars
                    if x0 <= c.get("x0", 0) < x1 and top <= c.get("top", 0) < bottom
                ],
                key=lambda c: (c.get("top", 0), c.get("x0", 0)),
            )
            # Reconstruct words, not a single glued run: pdfplumber reports
            # separate chars, so a horizontal gap is a word boundary.
            parts: List[str] = []
            previous_x1: Optional[float] = None
            for char in cell_chars:
                char_text = char.get("text", "")
                char_x0 = float(char.get("x0", 0.0))
                if (
                    previous_x1 is not None
                    and char_x0 - previous_x1 > 1.0
                    and parts
                    and not parts[-1].endswith(" ")
                    and char_text
                    and not char_text[0].isspace()
                ):
                    parts.append(" ")
                parts.append(char_text)
                previous_x1 = float(
                    char.get("x1", char_x0 + float(char.get("width", 0.0)))
                )
            text = "".join(parts).strip()
            row_data.append(text if text else None)
        rows.append(row_data)
    return rows if rows else None


def _norm_cell(value: Optional[str]) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _boxes_overlap(a: Any, b: Any) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _dedupe_nested_cells(
    table: Any, data: List[List[Optional[str]]]
) -> List[List[Optional[str]]]:
    """Blank duplicate text caused by pdfplumber's nested (merged) cells.

    pdfplumber sometimes reports both a merged cell and an inner cell that
    covers part of it.  Both contain the same characters, so a naive
    ``extract()`` repeats the text (e.g. ``Prerequisite: | Prerequisite:``).
    Keep the larger (merged) cell and blank the nested duplicate.
    """
    rows = getattr(table, "rows", ()) or ()
    if len(rows) != len(data):
        return data

    for row_idx, row in enumerate(rows):
        cells = list(getattr(row, "cells", ()) or ())
        vals = data[row_idx]
        if not cells or len(cells) != len(vals):
            continue
        for i in range(len(cells)):
            for j in range(i + 1, len(cells)):
                a, b = cells[i], cells[j]
                if not a or not b or not _boxes_overlap(a, b):
                    continue
                text = _norm_cell(vals[i])
                if not text or text != _norm_cell(vals[j]):
                    continue
                area_a = (a[2] - a[0]) * (a[3] - a[1])
                area_b = (b[2] - b[0]) * (b[3] - b[1])
                if area_a >= area_b:
                    vals[j] = None
                else:
                    vals[i] = None
    return data


_COURSE_CODE_PREFIX = re.compile(r"^[A-Z]{2,5}\s*\d{3,4}$")
_HEADER_LIKE = re.compile(
    r"(Compulsory|Elective|Track|Pool|Requirements|"
    r"Credit\s+Hours?|Select\s+\d+|Choose\s+\d+|"
    r"Course\s+(?:Code|Title|Aim|Contents?)|Prerequisite|"
    r"^Aim\b)",
    re.IGNORECASE,
)


def _looks_like_data_row(row: List[Any]) -> bool:
    """Course-code in col 0 AND ≥ 5 non-blank cells (excludes headers/info-boxes)."""
    if not row:
        return False
    first = str(row[0]).strip() if row[0] is not None else ""
    if not _COURSE_CODE_PREFIX.match(first):
        return False
    return sum(1 for v in row if v is not None and str(v).strip()) >= 5


def _merge_wrapped_prereq(data: List[List[Any]]) -> List[List[Any]]:
    """Merge prerequisite text that pdfplumber split across rows.

    Only touches the *last column* (prerequisite) of ≥6-column tables where
    the adjacent row is a course data row. Everything else (headers, info-box
    labels, track separators) is left alone.
    """
    if not data or len(data) < 2:
        return data
    ncols = max(len(r) for r in data)
    if ncols < 6:
        return data

    result = [list(r) for r in data]
    merged = [False] * len(result)

    for i, row in enumerate(result):
        if merged[i]:
            continue
        non_blank = [j for j, v in enumerate(row) if v is not None and str(v).strip()]
        if len(non_blank) != 1:
            continue
        frag_col = non_blank[0]
        if frag_col != ncols - 1:  # only the prerequisite column
            continue
        frag_text = str(row[frag_col]).strip()
        if not frag_text or _HEADER_LIKE.search(frag_text):
            continue  # never merge section headers

        # A wrapped prerequisite normally continues *below* its row, so try
        # the previous row first.  Trying the next row first prepends the tail
        # of row A to row B.  Only fall back to prepending when the previous
        # row is not a data row.
        for k in (i - 1, i + 1):
            if not (0 <= k < len(result)) or merged[k]:
                continue
            neighbor = result[k]
            if not _looks_like_data_row(neighbor):
                continue
            while len(neighbor) <= frag_col:
                neighbor.append(None)
            existing = neighbor[frag_col]
            has_existing = existing is not None and str(existing).strip()
            if k == i + 1:  # fragment is above the data row
                neighbor[frag_col] = (
                    f"{frag_text} {existing}".strip() if has_existing else frag_text
                )
            else:  # fragment is below the data row
                neighbor[frag_col] = (
                    f"{existing} {frag_text}".strip() if has_existing else frag_text
                )
            merged[i] = True
            break

    return [row for i, row in enumerate(result) if not merged[i]]


def _extract_table_data(body: Any, table: Any) -> Optional[List[List[Optional[str]]]]:
    """Extract table data and drop nested-cell duplicates."""
    try:
        data = table.extract()
    except Exception:
        data = _chars_to_table_data(body, table)
    if data is not None:
        data = _dedupe_nested_cells(table, data)
        data = _merge_wrapped_prereq(data)
    return data


def _valid_tables(body: Any) -> List[Tuple[Any, List[List[Any]]]]:
    """Return ``(table, data)`` pairs that are valid and non-overlapping.

    Validity is checked *before* overlap resolution so tiny 1-column header
    fragments (e.g. "Course / Code", "Credit / Hours") cannot suppress the
    real table that contains them.
    """
    candidates: List[Tuple[Any, List[List[Any]]]] = []
    for table in body.find_tables():
        data = _extract_table_data(body, table)
        if data is not None and is_valid_table(data):
            candidates.append((table, data))

    kept = _filter_overlapping_tables([table for table, _ in candidates])
    kept_ids = {id(table) for table in kept}
    result = [(table, data) for table, data in candidates if id(table) in kept_ids]
    result.sort(key=lambda item: item[0].bbox[1])
    return result


def _merge_bands_and_tables(
    body: Any,
    sorted_tables: List[Tuple],  # [(bbox, data), ...] sorted by top-y
    cfg: ExtractionConfig,
    bidi_mode: str = "logical",
) -> str:
    """Merge text bands (above, between, beside and below tables) and tables.

    Text is never discarded.  The page is partitioned at every table edge in
    both axes, so text that sits beside a narrow table is captured in the
    horizontal gap rather than being lost.  Items are emitted in reading order
    ``(top, left)``, which also fixes the left/right order of side-by-side
    tables.
    """
    # Table bboxes and crop() use ABSOLUTE page coordinates, so the bands must
    # be computed inside the cropped body's own bbox.
    bx0, btop, bx1, bbottom = getattr(
        body, "bbox", (0.0, 0.0, body.width, body.height)
    )
    bx0, btop, bx1, bbottom = float(bx0), float(btop), float(bx1), float(bbottom)

    def _clamp_y(value: float) -> float:
        return max(btop, min(float(value), bbottom))

    # Every table top/bottom edge splits the page vertically.
    y_edges = {btop, bbottom}
    for bbox, _ in sorted_tables:
        y_edges.add(_clamp_y(bbox[1]))
        y_edges.add(_clamp_y(bbox[3]))
    ordered_y = sorted(y_edges)

    # (top, left, kind, content)
    text_items: List[Tuple[float, float, str, str]] = []

    for y0, y1 in zip(ordered_y, ordered_y[1:]):
        if y1 <= y0:
            continue
        band_tables = [
            bbox for bbox, _ in sorted_tables if bbox[1] < y1 and bbox[3] > y0
        ]
        if not band_tables:
            x_ranges = [(bx0, bx1)]
        else:
            x_ranges: List[Tuple[float, float]] = []
            cursor = bx0
            for x0, _t, x1, _b in sorted(band_tables, key=lambda b: b[0]):
                x0c = max(bx0, min(float(x0), bx1))
                x1c = max(bx0, min(float(x1), bx1))
                if x0c > cursor + 1:
                    x_ranges.append((cursor, x0c))
                cursor = max(cursor, x1c)
            if cursor < bx1 - 1:
                x_ranges.append((cursor, bx1))

        for gx0, gx1 in x_ranges:
            if gx1 <= gx0:
                continue
            try:
                band = body.crop((gx0, y0, gx1, y1), relative=False)
                text = band.extract_text(x_tolerance=3, y_tolerance=3) or ""
                if text.strip():
                    text_items.append((y0, gx0, "text", text))
            except Exception as exc:
                logger.debug(
                    "band crop failed (%s-%s, %s-%s): %s", gx0, y0, gx1, y1, exc
                )

    # Table items are emitted once, at their own top-left corner.
    for bbox, data in sorted_tables:
        tmd = format_markdown_table(data, bidi_mode)
        if tmd:
            text_items.append((float(bbox[1]), float(bbox[0]), "table", tmd))

    text_items.sort(key=lambda item: (item[0], item[1]))

    parts: List[str] = []
    pending_lines: List[str] = []

    for _top, _left, kind, content in text_items:
        if kind == "text":
            # Edge-number stripping is a page-level operation; doing it per
            # band would drop a standalone number between two tables.
            cleaned = clean_page_lines(
                content.splitlines(), bidi_mode, strip_edges=False
            )
            pending_lines.extend(cleaned)
        else:
            if pending_lines:
                md = lines_to_markdown(pending_lines, cfg)
                if md:
                    parts.append(md)
                pending_lines = []
            parts.append(content)

    if pending_lines:
        md = lines_to_markdown(pending_lines, cfg)
        if md:
            parts.append(md)

    merged = "\n\n".join(p for p in parts if p)
    if not merged:
        return ""
    return "\n".join(_strip_edge_noise(merged.splitlines()))


def _build_page_content(
    body: Any,
    tables: List[Tuple],  # [(bbox, data), ...]
    cfg: ExtractionConfig,
    bidi_mode: str = "logical",
) -> str:
    """Merge text bands and ruled tables into a single Markdown string."""
    if not tables:
        try:
            text = body.extract_text(x_tolerance=3, y_tolerance=3) or ""
        except Exception:
            text = ""
        cleaned = clean_page_lines(text.splitlines(), bidi_mode)
        return lines_to_markdown(cleaned, cfg)

    sorted_tables = sorted(tables, key=lambda x: x[0][1])  # by top-y
    return _merge_bands_and_tables(body, sorted_tables, cfg, bidi_mode)


# ===========================================================================
# Single-page extractor
# ===========================================================================


def _extract_page(page: Any, cfg: ExtractionConfig) -> Dict[str, Any]:
    """Extract raw content from one pdfplumber page.  Raises on failure."""
    body = _crop_body(page, cfg)

    tables: List[Tuple] = []
    if cfg.detect_tables:
        try:
            tables = [(table.bbox, data) for table, data in _valid_tables(body)]
        except Exception as exc:
            logger.debug("Table detection skipped p%d: %s", page.page_number, exc)

    return {"body": body, "tables": tables}


# ===========================================================================
# Plan-tree / academic-plan extractor
# ===========================================================================

# Summary rows in credit-hour tables (``TOTAL 138``, ``GRAND 136``) look like
# course codes but are department/credit totals.  Exclude the summary labels;
# the department-prefix form (``CS 138``) is ambiguous and is left to the
# plan-table header/structure checks.
_COURSE_CODE_RE = re.compile(
    r"\b(?!TOTAL\b|SUBTOTAL\b|GRAND\b|SUM\b|CREDIT\b|CREDITS\b|"
    r"HOURS?\b|GPA\b)([A-Z]{2,5}\s+\d{3,4}|XXXX\s+XXX)\b"
)
_TRACK_TITLE_RE = re.compile(
    r"(General\s+Track|Big\s+Data\s*(?:&|and)\s+Data\s+Science|"
    r"Media\s+Informatics|Computer\s+Science\s+Track)",
    re.IGNORECASE,
)
# Headers that label columns in the academic plan tables.  ``CREDIT`` alone is
# too common in prose, so the strong form requires a CODE/COURSE TITLE plus a
# second plan column.
_PLAN_HEADER_RE = re.compile(
    r"\b(CODE|COURSE\s+TITLE|PREREQUISITE|C\.?H\.?|CREDIT)\b",
    re.IGNORECASE,
)
_PLAN_HEADER_STRONG_RE = re.compile(
    r"\bCODE\b.*\b(?:COURSE\s+TITLE|PREREQUISITE|C\.?H\.?)\b"
    r"|\b(?:COURSE\s+TITLE|PREREQUISITE)\b.*\bC\.?H\.?\b",
    re.IGNORECASE | re.DOTALL,
)


def _plan_code_count(text: str) -> int:
    """Count course codes that are not course-description entries.

    A course-description page writes ``MATH 112: Calculus II``; a plan table
    writes ``MATH 112  Calculus II``.  Codes followed by a colon are ignored so
    a description list is not mistaken for a plan tree.
    """
    count = 0
    for match in _COURSE_CODE_RE.finditer(text):
        after = text[match.end() : match.end() + 2].lstrip()
        if after.startswith(":"):
            continue
        count += 1
    return count


def _is_plan_tree_page(text: str) -> bool:
    """Heuristic: does this page look like an academic plan / prerequisite table?

    At least one *strong* signal is required: a track title, a real plan table
    header, or four non-description course codes.  ``Electives`` + ``credit``
    alone is ordinary prose and must never trigger the plan-tree extractor.
    """
    return bool(
        _TRACK_TITLE_RE.search(text)
        or _PLAN_HEADER_STRONG_RE.search(text)
        or _plan_code_count(text) >= 4
    )


def _extract_plan_code_list(body: Any) -> Optional[str]:
    """Fallback: word-position bucketing that returns only a code list."""
    try:
        words = body.extract_words(x_tolerance=5, y_tolerance=5, keep_blank_chars=False)
    except Exception:
        return None
    if not words:
        return None

    # Bucket words into rows by Y coordinate (15pt bands)
    rows_by_y: Dict[int, List[str]] = {}
    for w in words:
        y = round(w["top"] / 15) * 15
        rows_by_y.setdefault(y, []).append(w["text"])

    codes: List[str] = []
    title_line: Optional[str] = None
    for y in sorted(rows_by_y):
        row_text = " ".join(rows_by_y[y])
        m = _TRACK_TITLE_RE.search(row_text)
        if m and title_line is None:
            title_line = row_text.strip()
        for cm in _COURSE_CODE_RE.finditer(row_text):
            code = re.sub(r"\s+", " ", cm.group(0).strip())
            if code not in codes:
                codes.append(code)

    if not codes:
        return None

    lines: List[str] = []
    if title_line:
        lines += [f"## {title_line}", ""]
    lines += ["**Courses (as listed):**", ""]
    lines += [f"- {code}" for code in codes]
    return "\n".join(lines)


def _extract_plan_tree(
    body: Any,
    cfg: ExtractionConfig,
    bidi_mode: str,
    *,
    allow_fallback: bool = True,
) -> Optional[str]:
    """Extract an academic-plan page.

    Strategy:
    1. Try pdfplumber ruled-table extraction first (most plan pages are
       bordered tables — CODE | COURSE TITLE | PREREQUISITE | C.H.).
    2. Fall back to word-position bucketing when no tables are found
       (rare cases where the table has no explicit borders).  The caller may
       disable the fallback so a prose page is never replaced by a bare list.
    """
    # --- Strategy 1: ruled tables ---
    # Honour ``--no-tables`` here too: the normal page path skips table
    # detection, so the plan-tree path must not silently re-enable it.
    if cfg.detect_tables:
        try:
            valid_tbls = _valid_tables(body)
            plan_tables = [(table.bbox, data) for table, data in valid_tbls]
            if plan_tables:
                # Keep every text band (above, between and below the tables)
                # so headings between tables are not lost.
                md = _merge_bands_and_tables(body, plan_tables, cfg, bidi_mode)
                if md:
                    return md
        except Exception as exc:
            logger.debug("Plan-tree ruled-table extraction failed: %s", exc)

    if not allow_fallback:
        return None
    return _extract_plan_code_list(body)


# ===========================================================================
# Main parse_pdf
# ===========================================================================


def _is_encryption_error(exc: Exception) -> bool:
    # A bare ``Exception`` sentinel (pdfminer missing) would match everything.
    enc_types = tuple(
        t for t in (PDFPasswordIncorrect, PDFEncryptionError) if t is not Exception
    )
    if enc_types and isinstance(exc, enc_types):
        return True
    msg = str(exc).lower()
    if any(w in msg for w in ("password", "encrypt", "decrypt")):
        return True
    for arg in getattr(exc, "args", ()):
        if enc_types and isinstance(arg, enc_types):
            return True
    return False


def parse_pdf(
    path: "Path | str",
    cfg: Optional[ExtractionConfig] = None,
) -> DocumentResult:
    """Parse a PDF and return a :class:`DocumentResult`.

    Raises
    ------
    CorruptedDocumentError   – file is not a valid / readable PDF
    EncryptedDocumentError   – encrypted with no/wrong password
    EmptyDocumentError       – no extractable text on any page
    ValueError               – page range outside the document
    """
    if pdfplumber is None:
        raise ImportError("pdfplumber is required: pip install pdfplumber")
    if cfg is None:
        cfg = ExtractionConfig()

    path = Path(path)

    try:
        sha = _sha256(path)
    except OSError as exc:
        raise CorruptedDocumentError(f"cannot read PDF: {exc}") from exc

    open_kw: Dict[str, Any] = {}
    if cfg.password:
        open_kw["password"] = cfg.password
    try:
        pdf_obj = pdfplumber.open(path, **open_kw)
    except Exception as exc:
        if _is_encryption_error(exc):
            if cfg.password is None:
                raise EncryptedDocumentError(
                    f"supply --password to open {path.name}"
                ) from exc
            raise EncryptedDocumentError(f"wrong password for {path.name}") from exc
        raise CorruptedDocumentError(f"cannot read PDF: {exc}") from exc

    with pdf_obj as pdf:
        try:
            total = len(pdf.pages)
        except Exception as exc:
            raise CorruptedDocumentError(f"cannot read PDF: {exc}") from exc

        if total == 0:
            raise EmptyDocumentError(f"no pages in {path.name}")

        title: Optional[str] = None
        try:
            raw_t = (pdf.metadata or {}).get("Title") or ""
            title = raw_t.strip() or None
        except Exception:
            pass

        # Validate & clamp page range
        s1 = cfg.start_page or 1
        e1 = cfg.end_page or total
        if s1 > total:
            raise ValueError(f"Invalid page range {s1}–{e1} for {total}-page document")
        e1 = min(e1, total)

        logger.info("Extracting %s (%d pages)", path.name, total)

        # ---- BiDi sampling pre-pass ----
        if cfg.bidi_mode == "auto":
            samples: List[str] = []
            for idx in range(s1 - 1, e1):
                if len(samples) >= _BIDI_SAMPLE_PAGES:
                    break
                try:
                    body = _crop_body(pdf.pages[idx], cfg)
                    text = body.extract_text(x_tolerance=3, y_tolerance=3) or ""
                    if _AR_RE.search(text):
                        samples.append(text)
                except Exception:
                    pass
            resolved_bidi = detect_bidi_mode(samples) if samples else "logical"
        else:
            resolved_bidi = cfg.bidi_mode

        logger.info("bidi_mode resolved to %s", resolved_bidi)

        # ---- Per-page extraction ----
        # We collect (PageResult, raw_body, tables, raw_lines) together so that
        # the markdown pass can use body/tables without storing them on the
        # dataclass (which would break type checkers and frozen-dataclass safety).
        page_results: List[PageResult] = []
        # Parallel list: raw text lines per page (for recurring-line removal).
        # Every entry corresponds to one entry in page_results (including errors).
        raw_lines_per_page: List[List[str]] = []
        # Pending data for OK pages only: (result_index, body, tables)
        pending_ok: List[Tuple[int, Any, List]] = []

        log_every = max(10, total // 5) if total > 10 else 1

        for idx in range(s1 - 1, e1):
            pnum = idx + 1
            ppage = pdf.pages[idx]

            if pnum == 1 or pnum % log_every == 0 or pnum == e1:
                logger.info("Processing %s: page %d/%d", path.name, pnum, total)

            if resolved_bidi == "visual":
                prepare_ligature_chars(ppage)

            try:
                raw = _extract_page(ppage, cfg)
            except Exception as exc:
                logger.warning(
                    "Extraction failed for %s page %d/%d: %s",
                    path.name,
                    pnum,
                    total,
                    exc,
                )
                page_results.append(
                    PageResult(pnum, PageStatus.ERROR, message=str(exc))
                )
                raw_lines_per_page.append([])
                ppage.flush_cache()
                continue

            body = raw["body"]
            tables = raw["tables"]

            try:
                raw_text = body.extract_text(x_tolerance=3, y_tolerance=3) or ""
            except Exception:
                raw_text = ""

            if not raw_text.strip() and not tables:
                logger.warning(
                    "Empty (possibly scanned) page %d/%d in %s",
                    pnum,
                    total,
                    path.name,
                )
                page_results.append(
                    PageResult(
                        pnum,
                        PageStatus.EMPTY,
                        message="possibly scanned image page",
                    )
                )
                raw_lines_per_page.append([])
                ppage.flush_cache()
                continue

            result_index = len(page_results)
            page_results.append(PageResult(pnum, PageStatus.OK))
            raw_lines_per_page.append(raw_text.splitlines())
            pending_ok.append((result_index, body, tables))
            ppage.flush_cache()

        # ---- Recurring-line removal ----
        # cleaned_lines[i] corresponds 1-to-1 with page_results[i] and
        # raw_lines_per_page[i].  No separate ok_idx needed.
        cleaned_lines = remove_recurring_lines(
            raw_lines_per_page, cfg, resolved_bidi
        )
        recurring_keys = _recurring_line_keys(
            raw_lines_per_page, cfg, resolved_bidi
        )
        edge_window = cfg.recurring_edge_lines

        def _page_recurring_keys(index: int) -> set:
            page_lines = raw_lines_per_page[index]
            nb = [ln for ln in page_lines if ln.strip()]
            cands = (
                nb[:edge_window] + nb[-edge_window:]
                if len(nb) > 2 * edge_window
                else nb
            )
            return {
                _recurring_norm(ln, resolved_bidi)
                for ln in cands
                if ln.strip()
            } & recurring_keys

        # ---- Language detection ----
        all_text = " ".join(" ".join(ls) for ls in cleaned_lines)
        lang = detect_language(all_text)

        # ---- Per-page markdown pass ----
        # pending_ok carries (result_index, body, tables) for every OK page.
        for result_index, body, tables in pending_ok:
            pr = page_results[result_index]
            page_cleaned = cleaned_lines[result_index]
            joined_raw = "\n".join(page_cleaned)
            page_recurring = _page_recurring_keys(result_index)

            # In visual mode pdfplumber may have re-parsed the page after the
            # earlier flush_cache(); re-apply the lam-alef fix before the
            # markdown/table pass.
            if resolved_bidi == "visual":
                prepare_ligature_chars(body)

            is_plan = _is_plan_tree_page(joined_raw)

            # Plan-tree pages: replace the page only when a real ruled table
            # was extracted.  The code-list fallback is appended below.
            if is_plan:
                try:
                    tree_md = _extract_plan_tree(
                        body, cfg, resolved_bidi, allow_fallback=False
                    )
                    if tree_md:
                        tree_md = _drop_recurring_markdown_lines(
                            tree_md, page_recurring, cfg
                        )
                        pr.markdown = tree_md.strip()
                        pr.lines = [
                            ln for ln in pr.markdown.splitlines() if ln.strip()
                        ]
                        continue
                except Exception as exc:
                    logger.debug("Plan-tree extraction failed p%d: %s", pr.number, exc)

            # Normal path: text + ruled-table integration.
            if tables:
                md = _build_page_content(body, tables, cfg, resolved_bidi)
            else:
                cleaned = clean_page_lines(page_cleaned, resolved_bidi)
                md = lines_to_markdown(cleaned, cfg)

            # Table pages are rebuilt from raw body text, so drop any
            # recurring edge line that the margin crop did not remove.
            md = _drop_recurring_markdown_lines(md, page_recurring, cfg)

            # A code-list fallback must never replace the prose page; append it
            # so the prose survives and the codes gain a structured list.
            if is_plan:
                try:
                    fallback_md = _extract_plan_code_list(body)
                    if fallback_md:
                        md = (md.rstrip() + "\n\n" + fallback_md).strip()
                except Exception as exc:
                    logger.debug(
                        "Plan-tree code-list fallback failed p%d: %s", pr.number, exc
                    )

            pr.markdown = md.strip()
            pr.lines = [ln for ln in md.splitlines() if ln.strip()]

            if not pr.markdown:
                pr.status = PageStatus.EMPTY
                pr.message = "only recurring header/footer content"

        # ---- Cross-page table repair + Arabic spacing repair ----
        _repair_cross_page_tables(page_results)
        for pr in page_results:
            if pr.status == PageStatus.OK and pr.markdown:
                pr.lines = [ln for ln in pr.markdown.splitlines() if ln.strip()]
        _repair_arabic_spacing_in_pages(page_results)

        # ---- Empty-document guard ----
        has_content = any(
            pr.status == PageStatus.OK and pr.markdown for pr in page_results
        )
        if not has_content:
            raise EmptyDocumentError(
                f"No extractable text found in {path.name}. "
                "The document may be a scanned image requiring OCR."
            )

    return DocumentResult(
        source_path=path,
        total_pages=total,
        total_pages_extracted=sum(1 for p in page_results if p.status == PageStatus.OK),
        pages=page_results,
        sha256=sha,
        lang=lang,
        bidi_mode=resolved_bidi,
        title=title,
    )


# ===========================================================================
# render_markdown
# ===========================================================================


def render_markdown(
    result: DocumentResult,
    domain: str = "general",
    extracted_at: Optional[datetime] = None,
) -> str:
    """Render a DocumentResult to YAML-frontmatter + body string."""
    if _yaml is None:
        raise ImportError("PyYAML is required: pip install pyyaml")

    if extracted_at is None:
        extracted_at = datetime.now(timezone.utc)
    ts = extracted_at.replace(microsecond=0).isoformat()

    title = result.title
    if not title:
        title = re.sub(r"[_\-]+", " ", result.source_path.stem).strip()

    body = result.body

    meta = {
        "source_file": result.source_path.name,
        "domain": domain,
        "title": title,
        "total_pages": result.total_pages,
        "total_pages_extracted": result.total_pages_extracted,
        "extracted_at": ts,
        "lang": result.lang,
        "char_count": len(body),
        "empty_pages": result.empty_pages,
        "failed_pages": result.failed_pages,
        "source_sha256": result.sha256,
        "extractor": f"pdfplumber {_PDFPLUMBER_VERSION}",
        "bidi_mode": result.bidi_mode,
    }

    fm = _yaml.dump(
        meta, allow_unicode=True, default_flow_style=False, sort_keys=False
    ).rstrip()
    return f"---\n{fm}\n---\n\n{body}\n"


# ===========================================================================
# Student-enrollment workbook parser (ActiveStudentsAllProg-style .xlsx)
# ===========================================================================
#
# One source row  =  one (student, course, sub-type, section) attempt.
#
# Layout expected (in any order — the header is scanned for these names):
#
#   Student ID | Year | Term | Curriculum | Department |
#   Course ID  | Course Sub Type | Course Section | Credits | Grade
#
# Conventions:
#   * ``Year`` is the academic year (2023..).
#   * ``Term``  is FALL | SPRG | SUMMER (case-insensitive in the sheet).
#   * ``Course Sub Type`` is LECT | TUT | LAB | PRAC | PROJ.  Only LECT,
#     PRAC and PROJ are credit-bearing; TUT and LAB rows carry 0 credits and
#     usually no grade — they are sub-components of the parent lecture.
#   * ``Grade`` is one of the codes below, or empty for in-progress rows.
#
# Grades observed in the source: A+ A A- B+ B B- C+ C C- D+ D F
#                                P W WP WF TR I  (INC accepted defensively)
#
# The output is intentionally DB-ready:  ``StudentRecordResult.rows`` is a
# list of ``EnrollmentRow`` whose ``as_dict()`` maps 1:1 to a column-row in
# a relational table.  ``render_student_records_yaml`` serialises the entire
# result — header + provenance + rows — into a self-contained YAML document.


@dataclass
class EnrollmentRow:
    """One (student, course, sub-type, section) enrollment attempt."""

    student_id: int
    academic_year: int
    term: str
    curriculum: str
    department: str
    course_id: str
    course_sub_type: str
    course_section: str
    credits: float
    grade: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        """Flat dict ready for ``INSERT`` / ``COPY`` / ``mongoimport``."""
        return {
            "student_id": self.student_id,
            "academic_year": self.academic_year,
            "term": self.term,
            "curriculum": self.curriculum,
            "department": self.department,
            "course_id": self.course_id,
            "course_sub_type": self.course_sub_type,
            "course_section": self.course_section,
            "credits": self.credits,
            "grade": self.grade,
        }


@dataclass
class StudentRecordResult:
    """Everything extracted from one workbook."""

    source_path: Path
    sha256: str
    sheet_name: str
    total_rows: int = 0
    valid_rows: int = 0
    skipped_rows: int = 0
    rows: List[EnrollmentRow] = field(default_factory=list)
    row_errors: List[Tuple[int, str]] = field(default_factory=list)

    @property
    def primary_rows(self) -> List[EnrollmentRow]:
        """Credit-bearing rows only — the "course attempts" a transcript shows."""
        return [r for r in self.rows if r.course_sub_type in _PRIMARY_SUBTYPES]

    @property
    def distinct_students(self) -> int:
        return len({r.student_id for r in self.rows})


_TERM_VALUES = frozenset({"FALL", "SPRG", "SUMMER"})
_SUBTYPE_VALUES = frozenset({"LECT", "TUT", "LAB", "PRAC", "PROJ"})
_PRIMARY_SUBTYPES = frozenset({"LECT", "PRAC", "PROJ"})
_GRADE_VALUES = frozenset(
    {
        "A+",
        "A",
        "A-",
        "B+",
        "B",
        "B-",
        "C+",
        "C",
        "C-",
        "D+",
        "D",
        "F",
        "P",
        "W",
        "WP",
        "WF",
        "TR",
        "I",
        "INC",
    }
)

_REQUIRED_COLUMNS: Tuple[str, ...] = (
    "Student ID",
    "Year",
    "Term",
    "Curriculum",
    "Department",
    "Course ID",
    "Course Sub Type",
    "Course Section",
    "Credits",
    "Grade",
)

# Header spellings observed in exported workbooks.  Keys are lowercased,
# punctuation-free forms; values are the canonical column names above.
_HEADER_ALIASES: Dict[str, str] = {
    "student id": "Student ID",
    "studentid": "Student ID",
    "student no": "Student ID",
    "student number": "Student ID",
    "id": "Student ID",
    "year": "Year",
    "academic year": "Year",
    "term": "Term",
    "semester": "Term",
    "curriculum": "Curriculum",
    "plan": "Curriculum",
    "program": "Curriculum",
    "department": "Department",
    "dept": "Department",
    "course id": "Course ID",
    "courseid": "Course ID",
    "course code": "Course ID",
    "course": "Course ID",
    "course sub type": "Course Sub Type",
    "course subtype": "Course Sub Type",
    "sub type": "Course Sub Type",
    "subtype": "Course Sub Type",
    "course section": "Course Section",
    "section": "Course Section",
    "credits": "Credits",
    "credit": "Credits",
    "credit hours": "Credits",
    "c h": "Credits",
    "ch": "Credits",
    "grade": "Grade",
    "final grade": "Grade",
}


def _canonical_header(name: str) -> str:
    """Map a header spelling to its canonical column name (or return it)."""
    key = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    key = re.sub(r"\s+", " ", key)
    return _HEADER_ALIASES.get(key, name.strip())


def _normalize_section(value: Any) -> str:
    """Normalize numeric section cells (``6.0`` -> ``"6"``)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    text = str(value).strip()
    match = re.fullmatch(r"(\d+)\.0+", text)
    return match.group(1) if match else text


def _find_header_row(
    ws: Any, max_scan: int = 20
) -> Tuple[Optional[int], Dict[str, int]]:
    """Locate the header row within the first ``max_scan`` rows.

    Returns ``(1-based row index, {column name -> 0-based column index})``
    or ``(None, {})`` if no header is found.  A valid header must contain
    at least ``Student ID`` and ``Course ID`` so we never mistake a title
    row for the data header.  Header spellings are canonicalized so
    ``Student Id`` / ``Course Code`` work too.
    """
    for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if row_idx > max_scan:
            break
        cells = [str(c).strip() if c is not None else "" for c in row]
        header_map: Dict[str, int] = {}
        # Exact canonical names win over aliases (e.g. "Course ID" beats
        # "Course" when both columns are present).
        for index, name in enumerate(cells):
            if name in _REQUIRED_COLUMNS:
                header_map[name] = index
        for index, name in enumerate(cells):
            if not name:
                continue
            header_map.setdefault(_canonical_header(name), index)
        if "Student ID" in header_map and "Course ID" in header_map:
            return row_idx, header_map
    return None, {}


def _parse_student_row(row: Sequence[Any], header_map: Dict[str, int]) -> EnrollmentRow:
    """Convert one worksheet row into a validated ``EnrollmentRow``.

    Raises ``ValueError`` with a precise reason for each rejected row so
    ``StudentRecordResult.row_errors`` is actionable without re-opening
    the workbook.
    """

    def get(name: str) -> Any:
        i = header_map[name]
        return row[i] if i < len(row) else None

    # ---- Student ID ------------------------------------------------------
    raw_id = get("Student ID")
    if raw_id is None or not str(raw_id).strip():
        raise ValueError("empty Student ID")
    if isinstance(raw_id, bool):
        raise ValueError(f"invalid Student ID: {raw_id!r}")
    if isinstance(raw_id, int):
        # Keep large IDs exact instead of routing them through float.
        student_id = raw_id
    elif isinstance(raw_id, float):
        if not math.isfinite(raw_id) or not raw_id.is_integer():
            raise ValueError(f"invalid Student ID: {raw_id!r}")
        student_id = int(raw_id)
    else:
        text = str(raw_id).strip()
        if re.fullmatch(r"\d+", text):
            student_id = int(text)
        else:
            try:
                value = float(text)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid Student ID: {raw_id!r}") from exc
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError(f"invalid Student ID: {raw_id!r}")
            student_id = int(value)
    if student_id <= 0:
        raise ValueError(f"invalid Student ID: {raw_id!r}")

    # ---- Academic year ---------------------------------------------------
    raw_year = get("Year")
    try:
        academic_year = int(float(raw_year))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid Year: {raw_year!r}") from exc

    # ---- Term ------------------------------------------------------------
    raw_term = get("Term")
    term = str(raw_term).strip().upper() if raw_term is not None else ""
    if term not in _TERM_VALUES:
        raise ValueError(f"invalid Term: {raw_term!r}")

    # ---- Course code -----------------------------------------------------
    course_id = str(get("Course ID") or "").strip()
    if not course_id:
        raise ValueError("empty Course ID")
    # Validate at parse time so one bad row is skipped with a reason instead
    # of aborting the whole database load later.
    if not parse_course_codes(course_id):
        raise ValueError(f"invalid Course ID: {course_id!r}")

    # ---- Sub-type --------------------------------------------------------
    raw_sub = get("Course Sub Type")
    subtype = str(raw_sub).strip().upper() if raw_sub is not None else ""
    if subtype not in _SUBTYPE_VALUES:
        raise ValueError(f"invalid Course Sub Type: {raw_sub!r}")

    # ---- Section ---------------------------------------------------------
    section = _normalize_section(get("Course Section"))
    if not section:
        raise ValueError("empty Course Section")

    # ---- Credits ---------------------------------------------------------
    raw_credits = get("Credits")
    try:
        credits = float(raw_credits) if raw_credits is not None else 0.0
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid Credits: {raw_credits!r}") from exc
    if not math.isfinite(credits) or credits < 0:
        raise ValueError(f"invalid Credits: {raw_credits!r}")

    # ---- Grade (optional) ------------------------------------------------
    raw_grade = get("Grade")
    grade: Optional[str] = None
    if raw_grade is not None and str(raw_grade).strip():
        g = str(raw_grade).strip().upper()
        if g not in _GRADE_VALUES:
            raise ValueError(f"invalid Grade: {raw_grade!r}")
        grade = g

    return EnrollmentRow(
        student_id=student_id,
        academic_year=academic_year,
        term=term,
        curriculum=str(get("Curriculum") or "").strip(),
        department=str(get("Department") or "").strip(),
        course_id=course_id,
        course_sub_type=subtype,
        course_section=section,
        credits=credits,
        grade=grade,
    )


def parse_student_records(
    path: "Path | str",
    sheet_name: Optional[str] = None,
) -> StudentRecordResult:
    """Parse an ActiveStudentsAllProg-style workbook into typed enrollment rows.

    Parameters
    ----------
    path
        Path to a ``.xlsx`` / ``.xlsm`` workbook.
    sheet_name
        Worksheet to read.  Defaults to ``"ActiveStudentsAllProg"`` if that
        sheet exists, otherwise the first sheet in the workbook.

    Returns
    -------
    StudentRecordResult
        Header provenance (``sha256``, ``sheet_name``, counts) plus every
        valid ``EnrollmentRow`` and per-row errors for rejected rows.

    Raises
    ------
    ImportError
        ``openpyxl`` is not installed.
    CorruptedDocumentError
        The file cannot be opened as a workbook.
    StudentRecordError
        The sheet is missing, the header row could not be located within
        the first 20 rows, or a required column is absent.
    """
    if openpyxl is None:
        raise ImportError("openpyxl is required: pip install openpyxl")

    path = Path(path)
    try:
        sha = _sha256(path)
    except OSError as exc:
        raise CorruptedDocumentError(f"cannot read workbook: {exc}") from exc

    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise CorruptedDocumentError(f"cannot open workbook: {exc}") from exc

    try:
        if sheet_name is None:
            sheet_name = (
                "ActiveStudentsAllProg"
                if "ActiveStudentsAllProg" in wb.sheetnames
                else wb.sheetnames[0]
            )
        if sheet_name not in wb.sheetnames:
            raise StudentRecordError(
                f"sheet {sheet_name!r} not found; "
                f"available sheets: {wb.sheetnames!r}"
            )

        ws = wb[sheet_name]
        # read_only workbooks trust the sheet's <dimension> tag.  A malformed
        # export can therefore hide columns/rows.  Resetting the dimensions
        # makes openpyxl scan the actual used range.
        reset_dimensions = getattr(ws, "reset_dimensions", None)
        if callable(reset_dimensions):
            try:
                reset_dimensions()
            except Exception as exc:  # pragma: no cover - defensive only
                logger.debug("reset_dimensions failed for %s: %s", sheet_name, exc)
        header_row_idx, header_map = _find_header_row(ws)
        if header_row_idx is None:
            raise StudentRecordError(
                f"header row not found in {path.name}/{sheet_name} "
                f"(scanned first 20 rows for 'Student ID' + 'Course ID')"
            )

        missing = [c for c in _REQUIRED_COLUMNS if c not in header_map]
        if missing:
            raise StudentRecordError(
                f"missing required columns in {path.name}/{sheet_name}: " f"{missing}"
            )

        result = StudentRecordResult(
            source_path=path,
            sha256=sha,
            sheet_name=sheet_name,
        )

        for row_idx, row in enumerate(
            ws.iter_rows(min_row=header_row_idx + 1, values_only=True),
            start=header_row_idx + 1,
        ):
            if not row or all(
                v is None or (isinstance(v, str) and not v.strip()) for v in row
            ):
                continue
            result.total_rows += 1
            try:
                rec = _parse_student_row(row, header_map)
            except Exception as exc:
                result.skipped_rows += 1
                result.row_errors.append((row_idx, str(exc)))
                continue
            result.rows.append(rec)
            result.valid_rows += 1

        logger.info(
            "Parsed %s/%s: %d/%d rows (%d skipped, %d students)",
            path.name,
            sheet_name,
            result.valid_rows,
            result.total_rows,
            result.skipped_rows,
            result.distinct_students,
        )
        return result
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# YAML serialisation
# ---------------------------------------------------------------------------


def render_student_records_yaml(
    result: StudentRecordResult,
    domain: str = "general",
    extracted_at: Optional[datetime] = None,
) -> str:
    """Render a ``StudentRecordResult`` to a self-contained YAML document.

    Structure:

        ---
        source_file:   <basename>
        domain:        <domain tag>
        source_sha256: <hex digest>
        sheet_name:    <worksheet>
        extracted_at:  <ISO-8601 UTC>
        extractor:     openpyxl <version>
        total_rows:    <n>
        valid_rows:    <n>
        skipped_rows:  <n>
        distinct_students: <n>
        primary_rows:  <n>       # LECT + PRAC + PROJ only
        row_errors:    [{row, error}, ...]
        rows:          [{...}, ...]   # one dict per EnrollmentRow

    Empty grades become ``null``;  string cells that happen to be numeric
    (e.g. section ``'06'``) stay strings after a YAML round-trip.
    """
    if _yaml is None:
        raise ImportError("PyYAML is required: pip install pyyaml")

    if extracted_at is None:
        extracted_at = datetime.now(timezone.utc)
    ts = extracted_at.replace(microsecond=0).isoformat()

    doc = {
        "source_file": result.source_path.name,
        "domain": domain,
        "source_sha256": result.sha256,
        "sheet_name": result.sheet_name,
        "extracted_at": ts,
        "extractor": f"openpyxl {_OPENPYXL_VERSION}",
        "total_rows": result.total_rows,
        "valid_rows": result.valid_rows,
        "skipped_rows": result.skipped_rows,
        "distinct_students": result.distinct_students,
        "primary_rows": len(result.primary_rows),
        "row_errors": [{"row": idx, "error": msg} for idx, msg in result.row_errors],
        "rows": [r.as_dict() for r in result.rows],
    }

    body = _yaml.dump(
        doc,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
        width=120,
    )
    return f"---\n{body}"


def parse_student_records_yaml(
    path: "Path | str",
    sheet_name: Optional[str] = None,
    domain: str = "general",
    extracted_at: Optional[datetime] = None,
) -> str:
    """Parse + serialise in one call.

    Equivalent to::

        render_student_records_yaml(
            parse_student_records(path, sheet_name=sheet_name),
            domain=domain,
            extracted_at=extracted_at,
        )
    """
    return render_student_records_yaml(
        parse_student_records(path, sheet_name=sheet_name),
        domain=domain,
        extracted_at=extracted_at,
    )


def write_student_records_yaml(
    path: "Path | str",
    out_path: "Path | str",
    sheet_name: Optional[str] = None,
    domain: str = "general",
    extracted_at: Optional[datetime] = None,
) -> Path:
    """Parse ``path`` and write the YAML document to ``out_path``.

    Creates parent directories as needed and returns the output ``Path``.
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        parse_student_records_yaml(
            path,
            sheet_name=sheet_name,
            domain=domain,
            extracted_at=extracted_at,
        ),
        encoding="utf-8",
    )
    return out
