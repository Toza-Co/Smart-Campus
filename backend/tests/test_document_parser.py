"""Tests for ``document_parser`` - PDF -> clean Markdown extraction engine.

OVERVIEW
--------
Covers every layer of ``app.services.document_parser``, from small pure helpers
up to full PDF round trips. Run with::

    pip install pytest reportlab python-bidi pdfplumber pyyaml
    ARABIC_TTF=/path/to/DejaVuSans.ttf pytest test_document_parser.py -v

LAYOUT
------
Sections 1-11 are pure-Python unit tests and need no PDFs:
    1  ExtractionConfig (defaults, frozen, validation)
    2  exception hierarchy
    3  detect_language
    4  Unicode and BiDi helpers (normalise, looks_visual_order, fix_arabic_bidi)
    5  clean_page_lines (page markers, edge numbers, roman numerals)
    6  heading detection (English, Arabic, numbered, ALL CAPS)
    7  lines_to_markdown (headings, bullets, whitespace)
    8  whitespace-column tables
    9  format_markdown_table, is_valid_table, overlap filtering
    10 remove_recurring_lines
    11 PageResult, DocumentResult, render_markdown (frontmatter)

Sections 12-21 build real PDFs with ReportLab and call ``parse_pdf``:
    12 basics        13 layout (crop, ruled tables, recurring text, page ranges)
    14 bilingual/BiDi   15 plan-tree pages   16 errors (corrupt, encrypted, empty)
    17 graceful degradation   18 logging   19 end to end   20 realistic handbook
    21 regression tests for bugs found earlier

SKIPS
-----
Tests marked ``needs_bidi`` skip without python-bidi. PDF tests skip without
pdfplumber, ReportLab, or a Unicode TTF with Arabic glyphs (set ``ARABIC_TTF``).

ARABIC FIXTURE TRICK
--------------------
ReportLab does no shaping or reordering, so drawing the logical string stores
logical order in the PDF, and drawing the reversed string stores visual order.
That is exactly how legacy bilingual PDFs extract. ``AR_LOGICAL`` and
``AR_VISUAL`` are the two forms.

FIXTURES AND HELPERS
--------------------
    font_name   registers the TTF once per session
    make_pdf    ``make_pdf(name, pages, title=, password=)`` -> Path. A page is a
                list of (x, y, text) or a callable that draws on the canvas
    stub_pdf    a tiny real file, for tests that monkeypatch ``pdfplumber.open``
    _grid       draws a ruled table at exact coordinates
    body_pages  n pages with one unique body line each
    Y_HEADER, Y_UPPER, Y_MIDDLE, Y_FOOTER   y positions inside and outside the
                default 50 pt margins
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

# --- Import the parser under test ---------------------------------------------
try:  # flat layout
    import document_parser as dp
    from document_parser import (
        CorruptedDocumentError,
        DocumentParserError,
        DocumentResult,
        EmptyDocumentError,
        EncryptedDocumentError,
        ExtractionConfig,
        PageResult,
        PageStatus,
        clean_page_lines,
        detect_bidi_mode,
        detect_language,
        fix_arabic_bidi,
        format_markdown_table,
        format_text_block,
        is_valid_table,
        lines_to_markdown,
        looks_visual_order,
        parse_pdf,
        prepare_ligature_chars,
        remove_recurring_lines,
        render_markdown,
        repair_arabic_word_spacing,
    )
except ModuleNotFoundError:  # package layout
    from app.services import document_parser as dp
    from app.services.document_parser import (  # type: ignore[no-redef]
        CorruptedDocumentError,
        DocumentParserError,
        DocumentResult,
        EmptyDocumentError,
        EncryptedDocumentError,
        ExtractionConfig,
        PageResult,
        PageStatus,
        clean_page_lines,
        detect_bidi_mode,
        detect_language,
        fix_arabic_bidi,
        format_markdown_table,
        format_text_block,
        is_valid_table,
        lines_to_markdown,
        looks_visual_order,
        parse_pdf,
        prepare_ligature_chars,
        remove_recurring_lines,
        render_markdown,
        repair_arabic_word_spacing,
    )

# --- Optional python-bidi -----------------------------------------------------
try:
    from bidi.algorithm import get_display  # type: ignore[import-not-found]

    HAS_BIDI = True
except ImportError:  # pragma: no cover
    get_display = None  # type: ignore[assignment]
    HAS_BIDI = False

# --- Optional pdfplumber (needed for integration tests) -----------------------
try:
    import pdfplumber  # noqa: F401

    HAS_PDFPLUMBER = True
except ImportError:  # pragma: no cover
    HAS_PDFPLUMBER = False


# =============================================================================
# Shared constants & helpers
# =============================================================================
AR_LOGICAL = "يجب على الطالب في الجامعة أن يحضر المحاضرات قبل الامتحان"
AR_VISUAL = AR_LOGICAL[::-1]

# A4 in points. ReportLab's y axis starts at the bottom, so y=825 is ~17 pt
# below the top edge (inside the default 50 pt header margin) and y=15 is
# inside the footer margin.
PAGE_W, PAGE_H = 595, 842
Y_HEADER, Y_UPPER, Y_MIDDLE, Y_FOOTER = 825, 700, 421, 15

needs_bidi = pytest.mark.skipif(not HAS_BIDI, reason="python-bidi not installed")
needs_pdfplumber = pytest.mark.skipif(
    not HAS_PDFPLUMBER, reason="pdfplumber not installed"
)
needs_reportlab = pytest.mark.skipif(
    not HAS_PDFPLUMBER, reason="pdfplumber is a prerequisite for make_pdf"
)


def _find_font() -> Path | None:
    env = os.environ.get("ARABIC_TTF")
    candidates = [env] if env else []
    candidates += [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    try:
        import matplotlib

        candidates.append(
            str(Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf")
        )
    except Exception:
        pass
    for cand in candidates:
        if cand and Path(cand).is_file():
            return Path(cand)
    return None


def _grid(c, x0, y_top, rows, col_w=120, row_h=24):
    """Draw a *ruled* table. ``col_w`` may be a number or a per-column list."""
    n_rows, n_cols = len(rows), len(rows[0])
    widths = list(col_w) if isinstance(col_w, (list, tuple)) else [col_w] * n_cols
    xs = [x0]
    for w in widths:
        xs.append(xs[-1] + w)
    for i in range(n_rows + 1):
        c.line(xs[0], y_top - i * row_h, xs[-1], y_top - i * row_h)
    for x in xs:
        c.line(x, y_top, x, y_top - n_rows * row_h)
    for i, row in enumerate(rows):
        for j, text in enumerate(row):
            c.drawString(xs[j] + 5, y_top - i * row_h - 16, text)


@pytest.fixture(scope="session")
def font_name():
    pytest.importorskip("reportlab")
    path = _find_font()
    if path is None:
        pytest.skip("no Unicode TTF with Arabic glyphs (set ARABIC_TTF)")
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    pdfmetrics.registerFont(TTFont("TestFont", str(path)))
    return "TestFont"


_UNSET = object()


@pytest.fixture
def make_pdf(tmp_path, font_name):
    """``make_pdf(name, pages, title=..., password=...) -> Path``.

    ``pages`` is a list where each entry is either
    * a list of ``(x, y, text)`` tuples, or
    * a callable ``fn(canvas)`` for custom drawing.

    An empty list produces a blank page.
    """
    from reportlab.pdfgen import canvas

    def _make(name, pages, title=_UNSET, password=None, size=11):
        path = tmp_path / name
        kwargs = {}
        if password is not None:
            try:
                from reportlab.lib.pdfencrypt import StandardEncryption

                kwargs["encrypt"] = StandardEncryption(password, canPrint=1)
            except Exception as exc:  # pragma: no cover - env specific
                pytest.skip(f"ReportLab encryption unavailable: {exc}")
        c = canvas.Canvas(str(path), pagesize=(PAGE_W, PAGE_H), **kwargs)
        if title is not _UNSET:
            c.setTitle(title)
        for page in pages:
            c.setFont(font_name, size)
            if callable(page):
                page(c)
            else:
                for x, y, text in page:
                    c.drawString(x, y, text)
            c.showPage()
        c.save()
        return path

    return _make


@pytest.fixture
def stub_pdf(tmp_path):
    """A real file on disk so parse_pdf's sha256 step succeeds before
    pdfplumber.open is monkeypatched."""
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4\n")
    return p


def body_pages(n, prefix="Body of page"):
    """n pages each with one unique body line (nothing recurring)."""
    return [[(72, Y_UPPER, f"{prefix} {i} unique{i}")] for i in range(1, n + 1)]


# =============================================================================
# 1. ExtractionConfig
# =============================================================================
class TestExtractionConfig:
    def test_defaults(self):
        cfg = ExtractionConfig()
        assert cfg.header_margin == 50.0
        assert cfg.footer_margin == 50.0
        assert cfg.password is None
        assert cfg.detect_tables is True
        assert cfg.detect_headings is True
        assert cfg.max_heading_length == 120
        assert cfg.recurring_min_pages == 3
        assert cfg.recurring_page_ratio == 0.5
        assert cfg.recurring_edge_lines == 3
        assert cfg.start_page is None and cfg.end_page is None
        assert cfg.bidi_mode == "auto"

    def test_is_frozen(self):
        cfg = ExtractionConfig()
        with pytest.raises(Exception):  # dataclasses.FrozenInstanceError
            cfg.header_margin = 10  # type: ignore[misc]

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"header_margin": -0.1},
            {"footer_margin": -1},
            {"recurring_page_ratio": 0},
            {"recurring_page_ratio": -0.5},
            {"recurring_page_ratio": 1.01},
            {"start_page": 0},
            {"start_page": -3},
            {"end_page": 0},
            {"start_page": 5, "end_page": 2},
            {"bidi_mode": "rtl"},
            {"bidi_mode": ""},
        ],
    )
    def test_invalid_values_raise(self, kwargs):
        with pytest.raises(ValueError):
            ExtractionConfig(**kwargs)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"header_margin": 0, "footer_margin": 0},
            {"recurring_page_ratio": 1},
            {"recurring_page_ratio": 0.0001},
            {"start_page": 3, "end_page": 3},
            {"start_page": 1},
            {"end_page": 1},
            {"bidi_mode": "visual"},
            {"bidi_mode": "logical"},
            {"bidi_mode": "auto"},
        ],
    )
    def test_boundary_values_accepted(self, kwargs):
        ExtractionConfig(**kwargs)


# =============================================================================
# 2. Exceptions
# =============================================================================
class TestExceptionHierarchy:
    @pytest.mark.parametrize(
        "exc", [CorruptedDocumentError, EncryptedDocumentError, EmptyDocumentError]
    )
    def test_all_derive_from_base(self, exc):
        assert issubclass(exc, DocumentParserError)
        assert issubclass(DocumentParserError, Exception)

    def test_specific_errors_are_distinct(self):
        assert not issubclass(CorruptedDocumentError, EncryptedDocumentError)
        assert not issubclass(EmptyDocumentError, CorruptedDocumentError)


# =============================================================================
# 3. detect_language
# =============================================================================
class TestDetectLanguage:
    @pytest.mark.parametrize(
        "text, expected",
        [
            ("", "en"),
            ("   \n\t ", "en"),
            ("123 456 !!!", "en"),
            ("Hello world", "en"),
            ("مرحبا بالعالم", "ar"),
            ("hello مرحبا", "mixed"),
            ("المادة 5 article", "mixed"),
        ],
    )
    def test_classification(self, text, expected):
        assert detect_language(text) == expected

    def test_threshold_is_80_percent_arabic(self):
        assert detect_language("ابتثجحخد" + "ab") == "ar"  # 8 / 10 = 80 %
        assert detect_language("ابتثجحخ" + "abc") == "mixed"  # 7 / 10

    def test_threshold_is_80_percent_latin(self):
        assert detect_language("abcdefgh" + "اب") == "en"
        assert detect_language("abcdefg" + "ابت") == "mixed"

    def test_digits_and_punctuation_do_not_count(self):
        assert detect_language("abc 123 456 ...") == "en"
        assert detect_language("مرحبا 123 456") == "ar"

    def test_arabic_presentation_forms_count_as_arabic(self):
        assert detect_language("\ufee3\ufea3\ufee3\ufeaa") == "ar"


# =============================================================================
# 4. Unicode / BiDi helpers
# =============================================================================
class TestNormalizeUnicode:
    def test_strips_zero_width_and_soft_hyphen(self):
        assert (
            dp._normalize_unicode("a\u200bb\u200cc\u200dd\u2060e\ufefff\u00adg")
            == "abcdefg"
        )

    def test_strips_c0_c1_controls(self):
        assert dp._normalize_unicode("x\x00y\x07z\x1fw\x7fv") == "xyzwv"

    def test_applies_nfkc(self):
        # ﬁ ligature → fi, ① → 1
        assert dp._normalize_unicode("\ufb01nal \u2460") == "final 1"

    def test_arabic_presentation_forms_collapsed(self):
        assert dp._normalize_unicode("\ufee3\ufea3\ufee3\ufeaa") == "محمد"


class TestCompact:
    def test_strips_all_whitespace_and_nfkc(self):
        assert dp._compact("a b\t\nc \ufb01") == "abcfi"


@needs_bidi
class TestLooksVisualOrder:
    def test_logical_text_is_not_visual(self):
        assert looks_visual_order(AR_LOGICAL) is False

    def test_reversed_text_is_visual(self):
        assert looks_visual_order(AR_VISUAL) is True

    def test_too_little_evidence_returns_false(self):
        assert looks_visual_order("في من") is False
        assert looks_visual_order(AR_VISUAL.split()[0]) is False

    def test_empty_and_latin_only(self):
        assert looks_visual_order("") is False
        assert looks_visual_order("just some english words here") is False

    def test_diacritics_and_tatweel_ignored(self):
        with_marks = (
            "يَجِبُ عَلَى الطَّالِبِ فِي الجَامِعَةِ أَنْ يَحْضُرَ المُحَاضَرَاتِ"
        )
        assert looks_visual_order(with_marks) is False

    def test_visual_with_embedded_latin_and_digits(self):
        assert looks_visual_order((AR_LOGICAL + " 2024 CS101")[::-1]) is True

    def test_weak_signal_defaults_to_logical(self):
        # No common logical-order word or "ال" prefix appears here, so the old
        # get_display fallback returned True for *any* Arabic text.  Logical
        # order is the safe assumption when there is no evidence.
        text = "محمد أحمد خالد"
        assert looks_visual_order(text) is False
        assert looks_visual_order(get_display(text)) is False


class TestFixArabicBidi:
    def test_empty_string(self):
        assert fix_arabic_bidi("") == ""

    def test_latin_untouched(self):
        assert fix_arabic_bidi("Hello, World 123") == "Hello, World 123"

    @needs_bidi
    def test_auto_leaves_logical_alone(self):
        assert fix_arabic_bidi(AR_LOGICAL, "auto") == AR_LOGICAL

    @needs_bidi
    def test_auto_repairs_visual(self):
        assert fix_arabic_bidi(AR_VISUAL, "auto") == AR_LOGICAL

    @needs_bidi
    def test_auto_is_idempotent(self):
        once = fix_arabic_bidi(AR_VISUAL, "auto")
        assert fix_arabic_bidi(once, "auto") == once

    def test_logical_mode_never_reverses(self):
        assert fix_arabic_bidi(AR_VISUAL, "logical") == AR_VISUAL
        assert fix_arabic_bidi(AR_LOGICAL, "logical") == AR_LOGICAL

    @needs_bidi
    def test_visual_mode_always_reverses(self):
        assert fix_arabic_bidi(AR_VISUAL, "visual") == AR_LOGICAL
        assert fix_arabic_bidi(AR_LOGICAL, "visual") == get_display(AR_LOGICAL)
        assert fix_arabic_bidi(AR_LOGICAL, "visual") != AR_LOGICAL

    def test_presentation_forms_normalized_in_every_mode(self):
        presentation = "\ufee3\ufea3\ufee3\ufeaa"
        for mode in ("auto", "logical"):
            assert fix_arabic_bidi(presentation, mode) == "محمد"

    def test_latin_ligatures_normalized(self):
        assert fix_arabic_bidi("\ufb01nal \ufb02ow") == "final flow"

    def test_visual_mode_latin_noop(self):
        assert fix_arabic_bidi("Hello World", "visual") == "Hello World"


@needs_bidi
class TestDetectBidiMode:
    def test_visual_sample(self):
        assert detect_bidi_mode([AR_VISUAL]) == "visual"

    def test_logical_sample(self):
        assert detect_bidi_mode([AR_LOGICAL]) == "logical"

    def test_empty_samples(self):
        assert detect_bidi_mode([]) == "logical"
        assert detect_bidi_mode([""]) == "logical"

    def test_evidence_pooled_across_samples(self):
        words = AR_VISUAL.split()
        samples = [" ".join(words[i : i + 2]) for i in range(0, len(words), 2)]
        assert all(looks_visual_order(s) is False for s in samples)
        assert detect_bidi_mode(samples) == "visual"

    def test_accepts_generators(self):
        assert detect_bidi_mode(s for s in [AR_VISUAL]) == "visual"


# =============================================================================
# 5. clean_page_lines
# =============================================================================
class TestCleanPageLines:
    def test_empty_inputs(self):
        assert clean_page_lines([]) == []
        assert clean_page_lines(["   ", ""]) == ["", ""]

    @pytest.mark.parametrize(
        "marker",
        [
            "Page 3",
            "page 3",
            "PAGE 3",
            "Page 3 of 10",
            "page 3/10",
            "Pg. 4",
            "pg 4",
            "p. 5",
            "P. 5",
            "صفحة 6",
            "صفحة 6 من 10",
            "7 of 10",
            "7/10",
            "8 من 9",
            "- 3 -",
            "\u2013 3 \u2013",
            "\u2014 3 \u2014",
            "[3]",
            "[ 3 ]",
        ],
    )
    def test_page_markers_removed(self, marker):
        assert clean_page_lines(["keep", marker, "keep2"]) == ["keep", "keep2"]

    @pytest.mark.parametrize(
        "text",
        ["Page", "Page three", "See page 5", "Page 3 is missing", "Chapter 3"],
    )
    def test_look_alikes_kept(self, text):
        assert clean_page_lines(["keep", text, "keep2"]) == ["keep", text, "keep2"]

    def test_standalone_number_at_top_edge_removed(self):
        assert clean_page_lines(["42", "Hello", "world"]) == ["Hello", "world"]

    def test_standalone_number_at_bottom_edge_removed(self):
        assert clean_page_lines(["Hello", "world", "42"]) == ["Hello", "world"]

    def test_standalone_number_middle_kept(self):
        assert clean_page_lines(["Hello", "42", "world"]) == ["Hello", "42", "world"]

    def test_edges_computed_over_nonblank_lines(self):
        out = clean_page_lines(["", "", "12", "text", "", "7"])
        assert out == ["", "", "text", ""]

    @pytest.mark.parametrize("roman", ["i", "iv", "XII", "xlii"])
    def test_roman_page_numbers_at_edges_removed(self, roman):
        assert clean_page_lines(["body", "more", roman]) == ["body", "more"]

    @pytest.mark.parametrize("token", ["MD", "CD", "DC", "MM", "mix"])
    def test_roman_lookalike_words_at_edges_are_kept(self, token):
        assert clean_page_lines(["body", "more", token]) == ["body", "more", token]
        assert clean_page_lines([token, "body", "more"]) == [token, "body", "more"]

    def test_strip_edges_can_be_disabled_for_bands(self):
        assert clean_page_lines(["2025"], strip_edges=False) == ["2025"]

    def test_five_digit_numbers_are_not_page_numbers(self):
        assert clean_page_lines(["body", "12345"]) == ["body", "12345"]

    def test_single_line_number_page_dropped(self):
        assert clean_page_lines(["5"]) == []

    def test_arabic_and_mixed_markers(self):
        lines = ["صفحة 5", "نص", "Page 2 of 10", "3 / 9", "[ 4 ]", "xii"]
        assert clean_page_lines(lines) == ["نص"]

    def test_zero_width_and_soft_hyphen_stripped(self):
        assert clean_page_lines(["a\u200bb\u200cc\u200dd\u2060e\ufefff\u00adg"]) == [
            "abcdefg"
        ]

    def test_control_chars_stripped(self):
        assert clean_page_lines(["x\x00y\x07z\x1fw\x7fv"]) == ["xyzwv"]

    def test_tabs_become_four_spaces(self):
        assert clean_page_lines(["a\tb"]) == ["a    b"]

    def test_trailing_ws_stripped_but_leading_kept(self):
        assert clean_page_lines(["   indented   "]) == ["   indented"]

    def test_nfkc_normalisation(self):
        assert clean_page_lines(["\ufb01nal \u2460"]) == ["final 1"]

    @needs_bidi
    def test_arabic_visual_text_repaired(self):
        assert clean_page_lines([AR_VISUAL], "auto") == [AR_LOGICAL]
        assert clean_page_lines([AR_VISUAL], "visual") == [AR_LOGICAL]
        assert clean_page_lines([AR_VISUAL], "logical") == [AR_VISUAL]

    def test_does_not_mutate_input(self):
        lines = ["Page 1", "text", "2"]
        snapshot = list(lines)
        clean_page_lines(lines)
        assert lines == snapshot

    @pytest.mark.parametrize("word", ["Civil", "Civic"])
    def test_real_words_made_of_roman_letters_are_not_page_numbers(self, word):
        assert word in clean_page_lines([word, "body text", "more body"])
        assert word in clean_page_lines(["head", "body text", word])


# =============================================================================
# 6. Heading detection
# =============================================================================
class TestHeadingLevel:
    @pytest.mark.parametrize(
        "line, level",
        [
            ("Chapter 1", 1),
            ("Chapter 12 Introduction", 1),
            ("chapter IV", 1),
            ("Part II", 1),
            ("Part 3", 1),
            ("Article 5", 2),
            ("Section IV", 2),
            ("section 3", 2),
            ("1. Introduction", 2),
            ("1) Overview", 2),
            ("1.2 Scope", 3),
            ("1.2. Scope", 3),
            ("1.2.3 Detail", 4),
            ("1.2.3. Detail", 4),
            ("I. Introduction", 1),
            ("IV) Overview", 1),
            ("XII. Appendix", 1),
            ("X. Next", 1),
            ("INTRODUCTION", 2),
            ("TABLE OF CONTENTS", 2),
            ("الباب الأول", 1),
            ("الفصل 3", 1),
            ("الفصل الثاني", 1),
            ("المادة 5", 2),
            ("المادة الخامسة", 2),
            ("اللائحة 2", 2),
            ("القسم 4", 2),
            ("أولاً: التعريفات", 3),
            ("ثانياً: الأهداف", 3),
            ("عاشراً：ختام", 3),
            ("بند 4", 3),
        ],
    )
    def test_detects_level(self, line, level):
        assert dp._heading_level(line) == level

    @pytest.mark.parametrize(
        "line",
        [
            "",
            "Hello world.",
            "Chapter 1.",
            "Section 2;",
            "Chapter 1,",
            "This is an ordinary sentence",
            "Chapter one is great",
            "Article",
            "1. lowercase start",
            "1.2 lowercase start",
            "C. Foo",
            "D. Test",
            "L. Name",
            "M. Name",
            "AB",
            "| A | B |",
            "A" * 121,
            "ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE THIRTEEN",
        ],
    )
    def test_rejects_non_headings(self, line):
        assert dp._heading_level(line) is None

    def test_max_length_parameter(self):
        assert dp._heading_level("Chapter 1", max_length=9) == 1
        assert dp._heading_level("Chapter 1", max_length=8) is None

    def test_all_caps_word_limit_is_twelve(self):
        twelve = " ".join(["WORD"] * 12)
        assert dp._heading_level(twelve) == 2
        assert dp._heading_level(twelve + " WORD") is None

    # ---- Known bugs ------------------------------------------------------

    @pytest.mark.parametrize(
        "line",
        ["مادة (17):", "(17) :مادة", "مادة 19", "(مادة 26):", "23 :(مادة )تقديرات"],
    )
    def test_article_heading_without_definite_article(self, line):
        assert dp._heading_level(line) == 2

    @pytest.mark.parametrize(
        "line",
        [
            "20. تنفيذ و توثيق نظم معالجه و تحليل البيانات البصرية",
            "21. تدريب أخرين على التعامل مع نظم الوسائط المتعددة",
            "22. البحث عن احدث تقنيات التعامل مع نظم الوسائط",
        ],
    )
    def test_numbered_arabic_list_items_are_not_headings(self, line):
        assert dp._heading_level(line) is None

    def test_semester_references_are_not_headings(self):
        assert dp._heading_level("الفصل الدراسي الأول") is None
        assert dp._heading_level("الفصل الصيفي لمدة 6 أسابيع") is None


# =============================================================================
# 7. lines_to_markdown
# =============================================================================
class TestLinesToMarkdown:
    def test_empty_inputs(self):
        assert lines_to_markdown([]) == ""
        assert lines_to_markdown(["", "   "]) == ""

    def test_heading_prefix_and_blank_lines(self):
        assert (
            lines_to_markdown(["Chapter 1", "body text"]) == "# Chapter 1\n\nbody text"
        )

    def test_heading_levels_map_to_hash_count(self):
        md = lines_to_markdown(["Chapter 1", "Article 2", "1.2 Scope", "1.2.3 Detail"])
        assert md.splitlines()[0::2] == [
            "# Chapter 1",
            "## Article 2",
            "### 1.2 Scope",
            "#### 1.2.3 Detail",
        ]

    def test_arabic_headings(self):
        md = lines_to_markdown(["الباب الأول", "نص عادي", "المادة 5"])
        assert "# الباب الأول" in md
        assert "## المادة 5" in md
        assert "نص عادي" in md

    def test_detect_headings_off(self):
        cfg = ExtractionConfig(detect_headings=False)
        assert lines_to_markdown(["Chapter 1", "body"], cfg) == "Chapter 1\nbody"

    def test_max_heading_length_respected(self):
        cfg = ExtractionConfig(max_heading_length=5)
        assert lines_to_markdown(["Chapter 1", "x"], cfg) == "Chapter 1\nx"

    @pytest.mark.parametrize(
        "bullet",
        [
            "\u2022",
            "\u25cf",
            "\u25aa",
            "\u25e6",
            "\u2023",
            "\u2219",
            "\u00b7",
            "\u25a0",
            "\u2013",
            "\u2014",
            "*",
        ],
    )
    def test_bullets_normalised_to_dash(self, bullet):
        assert lines_to_markdown([f"{bullet} item"]) == "- item"

    def test_bullet_requires_following_space(self):
        assert lines_to_markdown(["*emphasis*"]) == "*emphasis*"

    def test_whitespace_collapsed_in_prose(self):
        assert lines_to_markdown(["normal    text \t here"]) == "normal text here"

    def test_heading_whitespace_collapsed(self):
        assert lines_to_markdown(["Chapter    1"]) == "# Chapter 1"

    def test_blank_lines_collapsed(self):
        md = lines_to_markdown(["a", "", "", "", "b"])
        assert md == "a\n\nb"
        assert "\n\n\n" not in md

    def test_output_stripped(self):
        md = lines_to_markdown(["", "Chapter 1", ""])
        assert md == md.strip()


# =============================================================================
# 8. Whitespace-column table helpers
# =============================================================================
class TestTextTables:
    TABLE = ["Name      Age   City", "Alice     30    Cairo", "Bob       25    Giza"]

    def test_cells_splits_on_two_plus_spaces(self):
        assert dp._cells("CODE  TITLE  PREREQ") == ["CODE", "TITLE", "PREREQ"]

    def test_cells_does_not_split_single_space_prose(self):
        assert dp._cells("هذا نص عربي عادي") == ["هذا نص عربي عادي"]
        assert dp._cells("plain english sentence") == ["plain english sentence"]

    def test_find_blocks(self):
        assert dp._find_table_blocks(self.TABLE) == [(0, 3)]

    def test_prose_is_not_table(self):
        assert dp._find_table_blocks(["Just one line of text", "Another line"]) == []

    def test_single_multi_cell_row_is_not_table(self):
        assert dp._find_table_blocks(["a    b", "plain"]) == []

    def test_table_converted_to_pipe_markdown(self):
        assert lines_to_markdown(self.TABLE) == (
            "| Name | Age | City |\n"
            "| --- | --- | --- |\n"
            "| Alice | 30 | Cairo |\n"
            "| Bob | 25 | Giza |"
        )

    def test_detect_tables_off_keeps_plain_text(self):
        md = lines_to_markdown(self.TABLE, ExtractionConfig(detect_tables=False))
        assert "|" not in md
        assert md.splitlines() == ["Name Age City", "Alice 30 Cairo", "Bob 25 Giza"]

    def test_prose_before_and_after_table_preserved(self):
        md = lines_to_markdown(["Intro text here"] + self.TABLE + ["", "Outro text"])
        assert md.startswith("Intro text here\n\n| Name")
        assert md.endswith("| Bob | 25 | Giza |\n\nOutro text")

    def test_indented_continuation_merges(self):
        md = lines_to_markdown(
            ["Item      Price", "Apple     1.0", "          fresh red", "Pear      2.0"]
        )
        assert "| Apple | 1.0 fresh red |" in md
        assert "| Pear | 2.0 |" in md

    def test_pipe_escaped(self):
        md = lines_to_markdown(["Name     Note", "A        x|y", "B        z"])
        assert r"x\|y" in md

    def test_build_text_table_needs_two_columns(self):
        assert dp._build_text_table([dp._cells("only"), dp._cells("one")]) is None

    def test_build_text_table_with_single_row_rejected(self):
        assert dp._build_text_table([dp._cells("a    b")]) is None


# =============================================================================
# 9. format_markdown_table / is_valid_table / overlap
# =============================================================================
class TestFormatMarkdownTable:
    def test_basic(self):
        assert format_markdown_table([["a", "b"], ["1", "2"]]) == (
            "| a | b |\n| --- | --- |\n| 1 | 2 |"
        )

    def test_empty(self):
        assert format_markdown_table([]) == ""

    def test_single_column_rejected(self):
        assert format_markdown_table([["a"], ["b"]]) == ""

    def test_none_cells_become_empty(self):
        out = format_markdown_table([["a", None], [None, "d"]])
        assert out.splitlines()[2] == "|  | d |"

    def test_pipes_escaped(self):
        out = format_markdown_table([["a", "b|c"], ["1", "2"]])
        assert r"b\|c" in out
        assert out.splitlines()[0] == r"| a | b\|c |"

    def test_whitespace_flattened(self):
        out = format_markdown_table([["multi\nline   cell", "x"], ["1", "2"]])
        assert out.splitlines()[0] == "| multi line cell | x |"

    def test_short_rows_padded(self):
        out = format_markdown_table([["h1", "h2", "h3"], ["1"]])
        assert out.splitlines()[2] == "| 1 |  |  |"

    def test_separator_matches_widest_row(self):
        out = format_markdown_table([["a", "b"], ["1", "2", "3"]])
        assert out.splitlines()[1] == "| --- | --- | --- |"

    def test_non_string_cells_stringified(self):
        out = format_markdown_table([[1, 2.5], [True, None]])
        assert "| 1 | 2.5 |" in out and "| True |  |" in out

    def test_header_only(self):
        out = format_markdown_table([["a", "b"]])
        assert out.splitlines() == ["| a | b |", "| --- | --- |"]

    def test_multi_row_course_header_is_consolidated(self):
        # Plan tables often leave the first row blank and spread the column
        # labels over several rows.  The blank row must not become the header.
        rows = [
            ["", "", "", ""],
            ["Summer Semester", "", "", ""],
            ["Course", "", "", ""],
            ["", "Course Title", "Credit", "Prerequisites"],
            ["Code", "", "", ""],
            ["BMD 391", "Industrial/ Research Training II", "3", "Junior Standing"],
        ]
        out = format_markdown_table(rows)
        lines = out.splitlines()
        assert lines[0] == "Summer Semester"
        assert lines[2] == (
            "| Course Code | Course Title | Credit | Prerequisites |"
        )
        assert lines[3] == "| --- | --- | --- | --- |"
        assert lines[4].startswith("| BMD 391 |")

    def test_normal_course_header_is_unchanged(self):
        rows = [["Code", "Title"], ["MATH 120", "Pre-calculus"]]
        out = format_markdown_table(rows)
        assert out.splitlines()[0] == "| Code | Title |"

    def test_partial_course_code_starts_the_body(self):
        rows = [
            ["", ""],
            ["Course", ""],
            ["", "Course Title"],
            ["Code", ""],
            ["CSC/AIS 4xx", "Track Technical Elective 1"],
        ]
        out = format_markdown_table(rows)
        assert out.splitlines()[0] == "| Course Code | Course Title |"
        assert out.splitlines()[2].startswith("| CSC/AIS 4xx |")

    def test_course_row_requires_a_numeric_suffix(self):
        assert dp._looks_like_course_row(["CSC 313", "Title"])
        assert dp._looks_like_course_row(["CSC/AIS 4xx", "Title"])
        assert not dp._looks_like_course_row(["Course", "Title"])
        assert not dp._looks_like_course_row(["CREDIT", "Hours"])
        assert not dp._looks_like_course_row(["TOTAL", "138"])

    @needs_bidi
    def test_arabic_bidi_modes(self):
        rows = [[AR_VISUAL, "x"], ["1", "2"]]
        assert AR_LOGICAL in format_markdown_table(rows, "auto")
        assert AR_LOGICAL in format_markdown_table(rows, "visual")
        assert AR_VISUAL in format_markdown_table(rows, "logical")


class TestIsValidTable:
    @pytest.mark.parametrize(
        "data, expected",
        [
            (None, False),
            ([], False),
            ([["a", "b"]], False),
            ([["a", "b"], ["c", "d"]], True),
            ([["a", None], ["c", ""]], False),
            ([["a", "b"], ["c", None]], False),
            ([["a", "b"], ["c", "d"], ["e", None]], True),
            ([["a", "  "], ["c", "\n"]], False),
        ],
    )
    def test_cases(self, data, expected):
        assert is_valid_table(data) is expected


class TestFilterOverlappingTables:
    @staticmethod
    def _box(top, bottom, left=0, right=100):
        return SimpleNamespace(bbox=(left, top, right, bottom))

    def test_empty(self):
        assert dp._filter_overlapping_tables([]) == []

    def test_outer_dropped_in_favour_of_inner(self):
        inner, outer = self._box(10, 50), self._box(0, 200)
        assert dp._filter_overlapping_tables([outer, inner]) == [inner]

    def test_disjoint_kept_and_sorted(self):
        a, b, c = self._box(300, 400), self._box(10, 50), self._box(100, 150)
        assert dp._filter_overlapping_tables([a, b, c]) == [b, c, a]

    def test_slight_overlap_kept(self):
        a, b = self._box(0, 100), self._box(90, 200)
        assert len(dp._filter_overlapping_tables([a, b])) == 2

    def test_majority_overlap_dropped(self):
        a, b = self._box(0, 100), self._box(40, 140)
        assert len(dp._filter_overlapping_tables([a, b])) == 1

    def test_zero_height_does_not_crash(self):
        a, b = self._box(10, 10), self._box(0, 100)
        assert len(dp._filter_overlapping_tables([a, b])) >= 1


class TestValidTables:
    class _FakeTable:
        def __init__(self, bbox, data):
            self.bbox = bbox
            self._data = data

        def extract(self):
            return self._data

    class _FakeBody:
        def __init__(self, tables):
            self._tables = tables

        def find_tables(self):
            return self._tables

    def test_invalid_header_fragments_do_not_hide_real_table(self):
        summary = self._FakeTable(
            (0, 0, 500, 100), [["Subject", "Credits"], ["CS", "138"]]
        )
        real = self._FakeTable(
            (0, 120, 500, 400),
            [
                ["Code", "Title"],
                ["ENGL 001", "Intensive English"],
                ["HUMA 103", "Arts"],
            ],
        )
        frag1 = self._FakeTable((10, 130, 40, 150), [["Course"], ["Code"]])
        frag2 = self._FakeTable((300, 130, 340, 150), [["Credit"], ["Hours"]])

        body = self._FakeBody([summary, real, frag1, frag2])
        assert dp._valid_tables(body) == [
            (summary, summary._data),
            (real, real._data),
        ]


class TestDedupeNestedCells:
    class _Row:
        def __init__(self, cells):
            self.cells = cells

    class _Table:
        def __init__(self, rows):
            self.rows = rows

    def test_merged_cell_and_nested_duplicate_deduped(self):
        table = self._Table(
            [
                self._Row([(0, 0, 100, 20), (10, 0, 90, 10), None]),
            ]
        )
        data = [["Prerequisite:", "Prerequisite:", None]]
        assert dp._dedupe_nested_cells(table, data) == [["Prerequisite:", None, None]]

    def test_same_text_in_non_overlapping_cells_kept(self):
        table = self._Table(
            [
                self._Row([(0, 0, 40, 20), (60, 0, 100, 20)]),
            ]
        )
        data = [["3", "3"]]
        assert dp._dedupe_nested_cells(table, data) == [["3", "3"]]

    def test_different_text_in_nested_cells_kept(self):
        table = self._Table(
            [
                self._Row([(0, 0, 100, 20), (10, 0, 90, 10)]),
            ]
        )
        data = [["Prerequisite: CSC 101", "CSC 101"]]
        assert dp._dedupe_nested_cells(table, data) == [
            ["Prerequisite: CSC 101", "CSC 101"]
        ]


class TestCharsToTableData:
    def test_reconstructs_rows_from_table_rows(self):
        body = SimpleNamespace(
            chars=[
                {"text": "A", "x0": 1, "top": 1},
                {"text": "B", "x0": 11, "top": 1},
            ]
        )
        table = SimpleNamespace(
            rows=[SimpleNamespace(cells=[(0, 0, 10, 10), (10, 0, 20, 10)])]
        )
        assert dp._chars_to_table_data(body, table) == [["A", "B"]]

    def test_char_gaps_become_word_spaces(self):
        chars = [
            {"text": "H", "x0": 1, "x1": 7, "top": 1},
            {"text": "i", "x0": 7, "x1": 10, "top": 1},
            {"text": "W", "x0": 15, "x1": 22, "top": 1},
            {"text": "o", "x0": 22, "x1": 27, "top": 1},
            {"text": "r", "x0": 27, "x1": 31, "top": 1},
            {"text": "l", "x0": 31, "x1": 34, "top": 1},
            {"text": "d", "x0": 34, "x1": 40, "top": 1},
        ]
        body = SimpleNamespace(chars=chars)
        table = SimpleNamespace(rows=[SimpleNamespace(cells=[(0, 0, 100, 10)])])
        assert dp._chars_to_table_data(body, table) == [["Hi World"]]

    def test_bom_is_not_arabic_but_extended_range_is(self):
        assert dp._AR_RE.search("\ufeff") is None
        assert dp._ARABIC_TOKEN_RE.search("\u08a0") is not None


# =============================================================================
# 10. remove_recurring_lines
# =============================================================================
def _pages(n, header="Faculty of Engineering", footer="Confidential draft", body=3):
    return [
        [header] + [f"body {p}-{i}" for i in range(body)] + [footer] for p in range(n)
    ]


class TestRemoveRecurringLines:
    def test_empty_input(self):
        assert remove_recurring_lines([]) == []

    def test_removes_recurring_header_and_footer(self):
        out = remove_recurring_lines(_pages(5))
        for page_no, lines in enumerate(out):
            assert "Faculty of Engineering" not in lines
            assert "Confidential draft" not in lines
            assert f"body {page_no}-0" in lines

    def test_too_few_pages_changes_nothing(self):
        pages = _pages(2)
        assert remove_recurring_lines(pages) == pages

    def test_returns_copies_and_never_mutates_input(self):
        pages = _pages(5)
        snapshot = [list(p) for p in pages]
        out = remove_recurring_lines(pages)
        assert pages == snapshot
        assert out is not pages and all(o is not p for o, p in zip(out, pages))

    def test_no_recurring_returns_equal_copy(self):
        pages = [[f"a{p}", f"b{p}", f"c{p}"] for p in range(5)]
        out = remove_recurring_lines(pages)
        assert out == pages and out[0] is not pages[0]

    def test_matching_ignores_case_and_whitespace(self):
        variants = [
            "Faculty  of Engineering",
            "faculty of engineering",
            "Faculty of   ENGINEERING",
        ]
        pages = [[v] + [f"b{p}{i}" for i in range(6)] for p, v in enumerate(variants)]
        out = remove_recurring_lines(pages)
        assert all(len(lines) == 6 for lines in out)

    def test_interior_line_not_removed(self):
        pages = [
            [f"e{p}a", f"e{p}b", f"e{p}c", "REPEATED", f"e{p}d", f"e{p}e", f"e{p}f"]
            for p in range(5)
        ]
        assert remove_recurring_lines(pages) == pages

    def test_short_pages_treat_all_lines_as_edges(self):
        pages = [
            [f"a{p}", f"b{p}", "Mid Recurring", f"c{p}", f"d{p}"] for p in range(5)
        ]
        out = remove_recurring_lines(pages)
        assert all("Mid Recurring" not in lines for lines in out)
        assert all(len(lines) == 4 for lines in out)

    def test_edge_window_size_follows_config(self):
        pages = [
            [f"a{p}", f"b{p}", "Mid Recurring", f"c{p}", f"d{p}"] for p in range(5)
        ]
        narrow = ExtractionConfig(recurring_edge_lines=1)
        assert remove_recurring_lines(pages, narrow) == pages

    def test_threshold_uses_ratio_for_large_documents(self):
        pages = [[f"b{p}{i}" for i in range(8)] for p in range(10)]
        for p in range(4):
            pages[p][0] = "Four Times Only"
        assert remove_recurring_lines(pages) == pages
        for p in range(5):
            pages[p][0] = "Five Times"
        out = remove_recurring_lines(pages)
        assert all("Five Times" not in ln for ln in out)

    def test_ratio_threshold_rounds_up(self):
        cfg = ExtractionConfig(recurring_min_pages=1, recurring_page_ratio=0.5)
        pages = [[f"b{p}{i}" for i in range(8)] for p in range(5)]
        pages[0][0] = pages[1][0] = "Banner On Two Pages"
        assert remove_recurring_lines(pages, cfg) == pages
        pages[2][0] = "Banner On Two Pages"
        out = remove_recurring_lines(pages, cfg)
        assert all("Banner On Two Pages" not in ln for ln in out)

    def test_ratio_one_requires_every_page(self):
        cfg = ExtractionConfig(recurring_min_pages=2, recurring_page_ratio=1.0)
        pages = [
            ["Mixed Case Banner"] + [f"x{p}{i}" for i in range(7)] for p in range(3)
        ]
        pages.append([f"y{i}" for i in range(8)])
        assert remove_recurring_lines(pages, cfg) == pages

    def test_headings_never_removed(self):
        pages = [
            ["Chapter 1", f"b{p}a", f"b{p}b", f"b{p}c", f"b{p}d", f"b{p}e", f"b{p}f"]
            for p in range(5)
        ]
        assert remove_recurring_lines(pages) == pages

    def test_table_rows_never_removed(self):
        pages = [
            ["| a | b |", f"b{p}a", f"b{p}b", f"b{p}c", f"b{p}d", f"b{p}e", f"b{p}f"]
            for p in range(5)
        ]
        assert remove_recurring_lines(pages) == pages

    def test_whitespace_column_table_rows_never_removed(self):
        table = ["Name      Age", "Alice     30"]
        pages = [table + [f"b{p}{i}" for i in range(6)] for p in range(5)]
        out = remove_recurring_lines(pages)
        assert all(ln[:2] == table for ln in out)

    def test_blank_lines_ignored_when_finding_edges(self):
        pages = [
            [
                "",
                "Faculty of Engineering",
                f"b{p}0",
                f"b{p}1",
                f"b{p}2",
                f"b{p}3",
                f"b{p}4",
                f"b{p}5",
                "",
            ]
            for p in range(5)
        ]
        out = remove_recurring_lines(pages)
        assert all("Faculty of Engineering" not in ln for ln in out)

    def test_distinct_text_kept(self):
        pages = [
            [f"Page header {p}"] + [f"b{p}{i}" for i in range(6)] for p in range(5)
        ]
        assert remove_recurring_lines(pages) == pages

    def test_max_heading_length_propagated(self):
        cfg = ExtractionConfig(max_heading_length=60, recurring_min_pages=3)
        long_line = "X" * 100
        # The line is *not* a heading (too long) and is *recurring* → should be removed.
        pages = [[long_line, f"a{p}", f"b{p}"] for p in range(5)]
        out = remove_recurring_lines(pages, cfg)
        assert all(long_line not in ln for ln in out)


# =============================================================================
# 11. PageResult / DocumentResult / render_markdown
# =============================================================================
def _result(pages=None, title=None, **kw):
    if pages is None:
        pages = [PageResult(1, PageStatus.OK, ["a"], markdown="a")]
    defaults = dict(
        source_path=Path("some/dir/My_File_v2.pdf"),
        total_pages=len(pages),
        total_pages_extracted=len(pages),
        pages=pages,
        title=title,
        sha256="deadbeef",
        lang="en",
    )
    defaults.update(kw)
    return DocumentResult(**defaults)


def _split_frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n\n(.*)\n$", text, flags=re.DOTALL)
    assert m, f"output is not frontmatter + body:\n{text[:300]}"
    return yaml.safe_load(m.group(1)), m.group(2)


class TestPageStatus:
    def test_values_are_str_enum(self):
        assert PageStatus.OK == "ok"
        assert PageStatus.EMPTY == "empty"
        assert PageStatus.ERROR == "error"


class TestDocumentResult:
    MIXED = [
        PageResult(1, PageStatus.OK, ["a"], markdown="first"),
        PageResult(2, PageStatus.EMPTY, [], message="blank"),
        PageResult(3, PageStatus.ERROR, [], message="boom"),
        PageResult(4, PageStatus.OK, ["b"], markdown="fourth"),
    ]

    def test_empty_and_failed_pages(self):
        r = _result(self.MIXED)
        assert r.empty_pages == [2]
        assert r.failed_pages == [3]

    def test_body_annotates_every_page(self):
        body = _result(self.MIXED).body
        assert body == (
            "<!-- Page 1 -->\n\nfirst\n\n"
            "<!-- Page 2: no extractable text -->\n\n"
            "<!-- Page 3: extraction failed -->\n\n"
            "<!-- Page 4 -->\n\nfourth"
        )

    def test_body_of_no_pages_empty(self):
        assert _result([]).body == ""

    def test_page_numbers_reflect_original_numbering(self):
        r = _result([PageResult(7, PageStatus.OK, ["x"], markdown="x")])
        assert "<!-- Page 7 -->" in r.body

    def test_default_bidi_mode_is_logical(self):
        assert _result().bidi_mode == "logical"

    def test_page_result_defaults(self):
        p = PageResult(1, PageStatus.OK, [])
        assert p.markdown == "" and p.message is None


class TestRenderMarkdown:
    FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

    def test_structure_is_frontmatter_then_body(self):
        text = render_markdown(_result(), extracted_at=self.FIXED)
        assert text.startswith("---\n")
        meta, body = _split_frontmatter(text)
        assert body == _result().body
        assert text.endswith("\n") and not text.endswith("\n\n")

    def test_expected_keys_in_order(self):
        meta, _ = _split_frontmatter(
            render_markdown(_result(), extracted_at=self.FIXED)
        )
        assert list(meta) == [
            "source_file",
            "domain",
            "title",
            "total_pages",
            "total_pages_extracted",
            "extracted_at",
            "lang",
            "char_count",
            "empty_pages",
            "failed_pages",
            "source_sha256",
            "extractor",
            "bidi_mode",
        ]

    def test_values(self):
        pages = [
            PageResult(1, PageStatus.OK, ["a"], markdown="hello"),
            PageResult(2, PageStatus.EMPTY, []),
        ]
        r = _result(pages, title="Real Title", lang="mixed", bidi_mode="visual")
        meta, body = _split_frontmatter(
            render_markdown(r, domain="bylaws", extracted_at=self.FIXED)
        )
        assert meta["source_file"] == "My_File_v2.pdf"
        assert meta["domain"] == "bylaws"
        assert meta["title"] == "Real Title"
        assert meta["total_pages"] == 2 and meta["total_pages_extracted"] == 2
        assert meta["lang"] == "mixed" and meta["bidi_mode"] == "visual"
        assert meta["source_sha256"] == "deadbeef"
        assert meta["empty_pages"] == [2] and meta["failed_pages"] == []
        assert meta["char_count"] == len(body)
        assert meta["extractor"].startswith("pdfplumber ")

    def test_default_domain_is_general(self):
        meta, _ = _split_frontmatter(
            render_markdown(_result(), extracted_at=self.FIXED)
        )
        assert meta["domain"] == "general"

    def test_title_falls_back_to_prettified_filename(self):
        meta, _ = _split_frontmatter(
            render_markdown(_result(title=None), extracted_at=self.FIXED)
        )
        assert meta["title"] == "My File v2"

    def test_explicit_timestamp_used_verbatim(self):
        meta, _ = _split_frontmatter(
            render_markdown(_result(), extracted_at=self.FIXED)
        )
        assert meta["extracted_at"] == "2026-01-02T03:04:05+00:00"

    def test_default_timestamp_is_recent_utc(self):
        meta, _ = _split_frontmatter(render_markdown(_result()))
        stamp = datetime.fromisoformat(meta["extracted_at"])
        assert stamp.tzinfo is not None and stamp.utcoffset() == timedelta(0)
        assert abs(datetime.now(timezone.utc) - stamp) < timedelta(minutes=1)

    def test_arabic_written_unescaped(self):
        r = _result(title="لائحة الطلاب")
        text = render_markdown(r, extracted_at=self.FIXED)
        assert "لائحة الطلاب" in text
        assert "\\u" not in text

    def test_yaml_special_chars_in_title_roundtrip(self):
        nasty = 'Rules: "2024" # draft - [v2] {x}'
        meta, _ = _split_frontmatter(
            render_markdown(_result(title=nasty), extracted_at=self.FIXED)
        )
        assert meta["title"] == nasty

    def test_body_with_hrule_does_not_break_frontmatter(self):
        page = PageResult(1, PageStatus.OK, ["x"], markdown="before\n\n---\n\nafter")
        meta, body = _split_frontmatter(
            render_markdown(_result([page]), extracted_at=self.FIXED)
        )
        assert meta["source_file"] == "My_File_v2.pdf"
        assert "---" in body


# =============================================================================
# 12. parse_pdf — basics
# =============================================================================
@needs_pdfplumber
class TestParsePdfBasics:
    def test_simple_document(self, make_pdf):
        pdf = make_pdf(
            "simple.pdf",
            [
                [
                    (72, Y_UPPER, "Chapter 1"),
                    (72, Y_UPPER - 30, "Some body text here."),
                ],
                [(72, Y_UPPER, "More body text.")],
            ],
            title="My Title",
        )
        r = parse_pdf(pdf)
        assert r.total_pages == 2 and r.total_pages_extracted == 2
        assert r.title == "My Title"
        assert r.lang == "en"
        assert r.source_path == pdf
        assert [p.status for p in r.pages] == [PageStatus.OK, PageStatus.OK]
        assert r.pages[0].markdown == "# Chapter 1\n\nSome body text here."
        assert r.pages[1].markdown == "More body text."
        assert r.pages[0].lines == ["# Chapter 1", "Some body text here."]
        assert r.empty_pages == [] and r.failed_pages == []

    def test_accepts_str_and_path(self, make_pdf):
        pdf = make_pdf("p.pdf", body_pages(1))
        assert parse_pdf(str(pdf)).source_path == pdf
        assert parse_pdf(pdf).source_path == pdf

    def test_sha256_matches_file_bytes(self, make_pdf):
        pdf = make_pdf("h.pdf", body_pages(2))
        assert parse_pdf(pdf).sha256 == hashlib.sha256(pdf.read_bytes()).hexdigest()

    def test_sha256_helper_streams_large_files(self, tmp_path):
        big = tmp_path / "big.bin"
        big.write_bytes(os.urandom((1 << 20) * 2 + 123))
        assert dp._sha256(big) == hashlib.sha256(big.read_bytes()).hexdigest()

    @pytest.mark.parametrize(
        "meta_title, expected",
        [("", None), ("   ", None), ("  Real Title  ", "Real Title")],
    )
    def test_title_metadata_handling(self, make_pdf, meta_title, expected):
        pdf = make_pdf("t.pdf", body_pages(1), title=meta_title)
        assert parse_pdf(pdf).title == expected

    def test_default_config_not_mutated(self, make_pdf):
        pdf = make_pdf("c.pdf", body_pages(1))
        cfg = ExtractionConfig()
        parse_pdf(pdf, cfg)
        assert cfg.bidi_mode == "auto"

    def test_result_bidi_mode_reports_resolved_mode(self, make_pdf):
        pdf = make_pdf("en.pdf", body_pages(1))
        assert parse_pdf(pdf).bidi_mode == "logical"

    def test_unicode_ligatures_normalised(self, make_pdf):
        pdf = make_pdf("lig.pdf", [[(72, Y_UPPER, "\ufb01nal \ufb02ow")]])
        assert parse_pdf(pdf).pages[0].markdown == "final flow"

    def test_bullets_extracted_as_list(self, make_pdf):
        pdf = make_pdf(
            "b.pdf",
            [
                [
                    (72, Y_UPPER, "\u2022 first item"),
                    (72, Y_UPPER - 14, "\u2022 second item"),
                ]
            ],
        )
        assert parse_pdf(pdf).pages[0].markdown == "- first item\n- second item"

    def test_headings_toggle(self, make_pdf):
        pdf = make_pdf(
            "h.pdf", [[(72, Y_UPPER, "Chapter 1"), (72, Y_UPPER - 20, "text body")]]
        )
        assert parse_pdf(pdf).pages[0].markdown.startswith("# Chapter 1")
        r = parse_pdf(pdf, ExtractionConfig(detect_headings=False))
        assert r.pages[0].markdown == "Chapter 1\ntext body"


# =============================================================================
# 13. parse_pdf — layout (crop, tables, recurring, ranges)
# =============================================================================
@needs_pdfplumber
class TestParsePdfLayout:
    @pytest.fixture
    def zoned_pdf(self, make_pdf):
        return make_pdf(
            "zoned.pdf",
            [
                [
                    (72, Y_HEADER, "TOP STAMP text"),
                    (72, Y_UPPER, "Upper body text"),
                    (72, Y_MIDDLE, "Middle body text"),
                    (72, Y_FOOTER, "bottom footer text"),
                ]
            ],
        )

    def test_default_margins_strip_header_and_footer(self, zoned_pdf):
        md = parse_pdf(zoned_pdf).pages[0].markdown
        assert "TOP STAMP" not in md and "bottom footer" not in md
        assert "Upper body text" in md and "Middle body text" in md

    def test_zero_margins_keep_everything(self, zoned_pdf):
        md = (
            parse_pdf(zoned_pdf, ExtractionConfig(header_margin=0, footer_margin=0))
            .pages[0]
            .markdown
        )
        for needle in ("TOP STAMP", "Upper body", "Middle body", "bottom footer"):
            assert needle in md

    def test_header_and_footer_margins_independent(self, zoned_pdf):
        md = (
            parse_pdf(zoned_pdf, ExtractionConfig(header_margin=100, footer_margin=0))
            .pages[0]
            .markdown
        )
        assert "TOP STAMP" not in md
        assert "bottom footer" in md

    def test_huge_margins_capped_at_one_third(self, zoned_pdf):
        md = (
            parse_pdf(
                zoned_pdf, ExtractionConfig(header_margin=10_000, footer_margin=10_000)
            )
            .pages[0]
            .markdown
        )
        assert md == "Middle body text"

    def test_all_content_cropped_means_empty_document(self, make_pdf):
        pdf = make_pdf("hdr.pdf", [[(72, Y_HEADER, "only a header")]])
        with pytest.raises(EmptyDocumentError):
            parse_pdf(pdf)

    # ---- tables ---------------------------------------------------------
    @pytest.fixture
    def table_pdf(self, make_pdf):
        def page(c):
            c.drawString(72, 700, "Intro paragraph before table.")
            _grid(c, 72, 650, [["Course", "Credits"], ["CS101", "3"], ["MA201", "4"]])
            c.drawString(72, 520, "Closing paragraph after table.")

        return make_pdf("table.pdf", [page])

    def test_ruled_table_becomes_pipe_between_prose(self, table_pdf):
        assert parse_pdf(table_pdf).pages[0].markdown == (
            "Intro paragraph before table.\n\n"
            "| Course | Credits |\n| --- | --- |\n| CS101 | 3 |\n| MA201 | 4 |\n\n"
            "Closing paragraph after table."
        )

    def test_table_text_not_duplicated(self, table_pdf):
        md = parse_pdf(table_pdf).pages[0].markdown
        assert md.count("CS101") == 1 and md.count("MA201") == 1

    def test_detect_tables_off_gives_plain_lines(self, table_pdf):
        md = (
            parse_pdf(table_pdf, ExtractionConfig(detect_tables=False))
            .pages[0]
            .markdown
        )
        assert "|" not in md
        assert "CS101 3" in md

    def test_text_band_after_last_table_kept(self, make_pdf):
        def page(c):
            c.drawString(72, 700, "Above table.")
            _grid(c, 72, 660, [["A", "B"], ["1", "2"], ["3", "4"]])
            c.drawString(72, 70, "Below table should appear.")

        pdf = make_pdf("below.pdf", [page])
        md = parse_pdf(pdf).pages[0].markdown
        assert "Above table." in md
        assert "Below table should appear." in md

    # ---- recurring content ----------------------------------------------
    def test_recurring_letterhead_and_footer_removed_across_pages(self, make_pdf):
        def page(i):
            return [
                (72, 780, "Faculty of Engineering Office"),
                (72, Y_UPPER, f"Unique body line number {i}"),
                (72, Y_UPPER - 20, f"Second body line {i}"),
                (72, 100, "Confidential bylaws draft"),
            ]

        pdf = make_pdf("rec.pdf", [page(i) for i in range(5)])
        r = parse_pdf(pdf, ExtractionConfig(header_margin=0, footer_margin=0))
        for i, p in enumerate(r.pages):
            assert p.status is PageStatus.OK
            assert p.markdown == f"Unique body line number {i}\nSecond body line {i}"

    def test_page_with_only_recurring_content_is_empty(self, make_pdf):
        banner = [(72, Y_UPPER, "Faculty of Engineering Office")]
        pdf = make_pdf(
            "onlyrec.pdf", [banner, banner, banner, body_pages(1, "Real")[0]]
        )
        r = parse_pdf(pdf, ExtractionConfig(header_margin=0, footer_margin=0))
        assert r.empty_pages == [1, 2, 3]
        assert r.pages[0].message == "only recurring header/footer content"
        assert r.pages[3].status is PageStatus.OK
        assert "<!-- Page 1: no extractable text -->" in r.body

    def test_blank_page_in_middle_reported(self, make_pdf, caplog):
        pdf = make_pdf("mid.pdf", [body_pages(1)[0], [], body_pages(1, "Third")[0]])
        with caplog.at_level(logging.WARNING, logger=dp.logger.name):
            r = parse_pdf(pdf)
        assert [p.status for p in r.pages] == [
            PageStatus.OK,
            PageStatus.EMPTY,
            PageStatus.OK,
        ]
        assert r.empty_pages == [2]
        assert r.pages[1].message and "scanned" in r.pages[1].message
        assert "<!-- Page 2: no extractable text -->" in r.body

    # ---- page ranges ----------------------------------------------------
    @pytest.mark.parametrize(
        "kwargs, expected_numbers",
        [
            ({"start_page": 2, "end_page": 4}, [2, 3, 4]),
            ({"start_page": 4}, [4, 5]),
            ({"end_page": 2}, [1, 2]),
            ({"start_page": 3, "end_page": 3}, [3]),
            ({"start_page": 1, "end_page": 5}, [1, 2, 3, 4, 5]),
            ({"end_page": 99}, [1, 2, 3, 4, 5]),
        ],
    )
    def test_page_ranges(self, make_pdf, kwargs, expected_numbers):
        pdf = make_pdf("range.pdf", body_pages(5))
        r = parse_pdf(pdf, ExtractionConfig(**kwargs))
        assert [p.number for p in r.pages] == expected_numbers
        assert r.total_pages == 5
        assert r.total_pages_extracted == len(expected_numbers)
        for p in r.pages:
            assert f"unique{p.number}" in p.markdown

    @pytest.mark.parametrize(
        "kwargs", [{"start_page": 6}, {"start_page": 99, "end_page": 100}]
    )
    def test_range_outside_document_raises(self, make_pdf, kwargs):
        pdf = make_pdf("range.pdf", body_pages(5))
        with pytest.raises(ValueError, match="Invalid page range"):
            parse_pdf(pdf, ExtractionConfig(**kwargs))


# =============================================================================
# 14. parse_pdf — bilingual / BiDi
# =============================================================================
@needs_pdfplumber
class TestParsePdfBilingual:
    @staticmethod
    def _arabic_pdf(make_pdf, name, stored_text, heading_stored):
        return make_pdf(
            name,
            [[(72, Y_UPPER, stored_text), (72, Y_UPPER - 25, heading_stored)]],
        )

    @needs_bidi
    def test_logical_order_left_alone(self, make_pdf):
        pdf = self._arabic_pdf(make_pdf, "log.pdf", AR_LOGICAL, "المادة 5")
        r = parse_pdf(pdf)
        assert r.bidi_mode == "logical"
        assert r.lang == "ar"
        assert r.pages[0].markdown == f"{AR_LOGICAL}\n\n## المادة 5"

    @needs_bidi
    def test_visual_order_detected_and_repaired(self, make_pdf):
        pdf = self._arabic_pdf(make_pdf, "vis.pdf", AR_VISUAL, "المادة 5"[::-1])
        r = parse_pdf(pdf)
        assert r.bidi_mode == "visual"
        assert r.pages[0].markdown == f"{AR_LOGICAL}\n\n## المادة 5"

    def test_forced_logical_disables_repair(self, make_pdf):
        pdf = self._arabic_pdf(make_pdf, "vis.pdf", AR_VISUAL, "x")
        r = parse_pdf(pdf, ExtractionConfig(bidi_mode="logical"))
        assert r.bidi_mode == "logical"
        assert r.pages[0].markdown.splitlines()[0] == AR_VISUAL

    @needs_bidi
    def test_forced_visual_always_reverses(self, make_pdf):
        pdf = self._arabic_pdf(make_pdf, "log.pdf", AR_LOGICAL, "x")
        r = parse_pdf(pdf, ExtractionConfig(bidi_mode="visual"))
        assert r.bidi_mode == "visual"
        assert r.pages[0].markdown.splitlines()[0] == get_display(AR_LOGICAL)

    def test_arabic_headings_in_real_pdf(self, make_pdf):
        stored = [
            (72, Y_UPPER - 25 * i, t)
            for i, t in enumerate(
                ["الباب الأول", "المادة 5", "أولاً: التعريفات", AR_LOGICAL]
            )
        ]
        r = parse_pdf(make_pdf("heads.pdf", [stored]))
        lines = [ln for ln in r.pages[0].markdown.splitlines() if ln]
        assert lines[0] == "# الباب الأول"
        assert lines[1] == "## المادة 5"
        assert lines[2] == "### أولاً: التعريفات"
        assert lines[3] == AR_LOGICAL

    def test_mixed_language_document(self, make_pdf):
        pdf = make_pdf(
            "mixed.pdf",
            [
                [
                    (72, Y_UPPER, "Student handbook rules apply"),
                    (72, Y_UPPER - 20, "يجب على الطالب في الجامعة"),
                ]
            ],
        )
        r = parse_pdf(pdf)
        assert r.lang == "mixed"
        assert r.pages[0].markdown == (
            "Student handbook rules apply\nيجب على الطالب في الجامعة"
        )

    def test_explicit_bidi_mode_skips_sampling(self, make_pdf, monkeypatch):
        monkeypatch.setattr(
            dp, "detect_bidi_mode", lambda s: pytest.fail("must not be called")
        )
        parse_pdf(
            make_pdf("ar.pdf", [[(72, Y_UPPER, AR_LOGICAL)]]),
            ExtractionConfig(bidi_mode="logical"),
        )

    def test_bidi_sampling_capped_at_five_pages(self, make_pdf, monkeypatch):
        seen = []
        real = dp.detect_bidi_mode
        monkeypatch.setattr(
            dp, "detect_bidi_mode", lambda s: seen.append(list(s)) or real(s)
        )
        pages = [[(72, Y_UPPER, f"{AR_LOGICAL} {i}")] for i in range(10)]
        parse_pdf(make_pdf("ar10.pdf", pages))
        assert len(seen) == 1 and len(seen[0]) == 5

    def test_english_only_skips_bidi_sampling(self, make_pdf, monkeypatch):
        calls = []
        monkeypatch.setattr(
            dp, "detect_bidi_mode", lambda s: calls.append(list(s)) or "logical"
        )
        parse_pdf(make_pdf("en.pdf", body_pages(3)))
        assert calls == []


# =============================================================================
# 15. parse_pdf — plan tree detection & extraction  (NEW — not in old file)
# =============================================================================
@needs_pdfplumber
class TestPlanTreeDetection:
    def test_track_title_with_codes(self):
        text = (
            "Year 4 - Media Informatics Track\n"
            "CSCI 451 Digital Image Processing 3\n"
            "CSCI 452 3D Computer Graphics 3\n"
            "CSCI 455 Computer Vision 3\n"
            "CSCI 456 Multimedia Systems 3\n"
        )
        assert dp._is_plan_tree_page(text) is True

    def test_plan_header_and_codes(self):
        text = (
            "CODE  COURSE TITLE  PREREQUISITE  C.H.\n"
            "CSCI 451  Digital Image Processing  CSCI 304  3\n"
            "CSCI 452  3D Computer Graphics  CSCI 451  3\n"
            "CSCI 455  Computer Vision  CSCI 452  3\n"
            "CSCI 456  Multimedia Systems  CSCI 452  3\n"
        )
        assert dp._is_plan_tree_page(text) is True

    def test_single_signal_returns_false(self):
        assert dp._is_plan_tree_page("Computer Science program") is False

    def test_empty_returns_false(self):
        assert dp._is_plan_tree_page("") is False

    def test_ordinary_bylaw_text_returns_false(self):
        text = (
            "المادة 5: شروط القيد\n"
            "يسمح بالقيد للحاصلين على شهادة الثانوية العامة.\n"
            "تضع الكلية قواعد عامة للقبول.\n"
        )
        assert dp._is_plan_tree_page(text) is False

    def test_course_description_page_not_plan_tree(self):
        text = (
            "COMPUTER SCIENCE CORE REQUIREMENTS\n"
            "MATH 112: (4) Calculus II\n"
            "MATH 210: (3) Calculus III\n"
            "MATH 211: (3) Discrete Mathematics\n"
            "MATH 203: (4) Differential Equations\n"
            "MATH 301: (4) Linear Algebra\n"
            "PHYS 101: (4) Physics I\n"
        )
        assert dp._is_plan_tree_page(text) is False

    def test_summary_credit_rows_are_not_course_codes(self):
        assert dp._plan_code_count("TOTAL 138\nGRAND 136\nSUM 274") == 0

    @pytest.mark.parametrize(
        "title",
        ["Big Data & Data Science", "Big Data and Data Science"],
    )
    def test_track_title_ampersand_and_word_forms(self, title):
        assert dp._TRACK_TITLE_RE.search(title) is not None


@needs_pdfplumber
class TestExtractPlanTree:
    @pytest.fixture
    def plan_pdf(self, make_pdf):
        def draw(c):
            c.drawString(72, 780, "Year 4 - Media Informatics Track")
            _grid(
                c,
                72,
                740,
                [
                    ["CODE", "COURSE TITLE", "PREREQ", "C.H."],
                    ["CSCI 451", "Digital Image Processing", "CSCI 304", "3"],
                    ["CSCI 452", "3D Computer Graphics", "CSCI 451", "3"],
                    ["CSCI 455", "Computer Vision", "CSCI 452", "3"],
                    ["CSCI 456", "Multimedia Systems", "CSCI 452", "3"],
                ],
                col_w=[80, 190, 80, 50],
            )

        return make_pdf("plan.pdf", [draw])

    def test_ruled_table_extracted(self, plan_pdf):
        md = parse_pdf(plan_pdf).pages[0].markdown
        assert "| CODE | COURSE TITLE | PREREQ | C.H. |" in md
        assert "CSCI 451" in md
        assert "Digital Image Processing" in md

    def test_track_title_preserved_above_table(self, plan_pdf):
        md = parse_pdf(plan_pdf).pages[0].markdown
        assert "Media Informatics Track" in md
        assert md.index("Media Informatics Track") < md.index("| CODE")

    def test_heading_between_tables_preserved(self, make_pdf):
        def draw(c):
            c.drawString(72, 780, "Year 4 - Media Informatics Track")
            _grid(
                c,
                72,
                740,
                [
                    ["CODE", "COURSE TITLE", "PREREQ", "C.H."],
                    ["CSCI 451", "Digital Image Processing", "CSCI 304", "3"],
                    ["CSCI 452", "3D Computer Graphics", "CSCI 451", "3"],
                    ["CSCI 455", "Computer Vision", "CSCI 452", "3"],
                    ["CSCI 456", "Multimedia Systems", "CSCI 452", "3"],
                ],
                col_w=[80, 190, 80, 50],
            )
            c.drawString(72, 600, "Humanities and Social Sciences")
            _grid(
                c,
                72,
                560,
                [
                    ["CODE", "COURSE TITLE", "PREREQ", "C.H."],
                    ["HUMA 111", "Introduction to Logic", "", "3"],
                ],
                col_w=[80, 190, 80, 50],
            )

        md = parse_pdf(make_pdf("plan3.pdf", [draw])).pages[0].markdown
        assert "Humanities and Social Sciences" in md
        assert md.index("Humanities and Social Sciences") > md.index("CSCI 456")
        assert md.index("Humanities and Social Sciences") < md.index("HUMA 111")

    def test_falls_back_to_bullets_when_no_ruled_tables(self, make_pdf):
        def draw(c):
            c.drawString(72, 780, "Media Informatics Track")
            c.drawString(72, 750, "CSCI 451 Digital Image Processing")
            c.drawString(72, 730, "CSCI 452 3D Computer Graphics")
            c.drawString(72, 710, "CSCI 455 Computer Vision")
            c.drawString(72, 690, "CSCI 456 Multimedia Systems")

        md = parse_pdf(make_pdf("plan2.pdf", [draw])).pages[0].markdown
        for code in ("CSCI 451", "CSCI 452", "CSCI 455", "CSCI 456"):
            assert code in md

    def test_returns_none_when_no_codes(self):
        body = SimpleNamespace(
            height=800,
            width=600,
            find_tables=lambda: [],
            extract_words=lambda **k: [
                {"text": "no", "top": 0},
                {"text": "codes", "top": 10},
            ],
            crop=lambda *a, **k: None,
        )
        result = dp._extract_plan_tree(body, ExtractionConfig(), "logical")
        assert result is None

    def test_detect_tables_false_skips_ruled_tables(self):
        def _must_not_find_tables():
            raise AssertionError("_valid_tables must not run with detect_tables=False")

        body = SimpleNamespace(
            height=800,
            width=600,
            find_tables=_must_not_find_tables,
            extract_words=lambda **k: [
                {"text": "CSCI", "top": 10},
                {"text": "451", "top": 10},
                {"text": "CSCI", "top": 30},
                {"text": "452", "top": 30},
            ],
            crop=lambda *a, **k: None,
        )
        result = dp._extract_plan_tree(
            body, ExtractionConfig(detect_tables=False), "logical"
        )
        assert result is not None
        assert "**Courses (as listed):**" in result


# =============================================================================
# 16. parse_pdf — errors
# =============================================================================
@needs_pdfplumber
class TestParsePdfErrors:
    def test_not_a_pdf(self, tmp_path):
        bad = tmp_path / "bad.pdf"
        bad.write_bytes(b"this is definitely not a pdf")
        with pytest.raises(CorruptedDocumentError, match="cannot read PDF"):
            parse_pdf(bad)

    def test_zero_byte_file(self, tmp_path):
        empty = tmp_path / "zero.pdf"
        empty.write_bytes(b"")
        with pytest.raises(CorruptedDocumentError):
            parse_pdf(empty)

    def test_truncated_pdf(self, make_pdf, tmp_path):
        good = make_pdf("good.pdf", body_pages(2))
        cut = tmp_path / "cut.pdf"
        cut.write_bytes(good.read_bytes()[:200])
        with pytest.raises(CorruptedDocumentError):
            parse_pdf(cut)

    def test_missing_file_raises_parser_error(self, tmp_path):
        with pytest.raises(DocumentParserError):
            parse_pdf(tmp_path / "nope.pdf")

    def test_original_exception_chained(self, tmp_path):
        bad = tmp_path / "bad.pdf"
        bad.write_bytes(b"junk")
        with pytest.raises(CorruptedDocumentError) as info:
            parse_pdf(bad)
        assert info.value.__cause__ is not None

    def test_blank_pdf_raises_empty_document(self, make_pdf):
        with pytest.raises(EmptyDocumentError, match="OCR"):
            parse_pdf(make_pdf("blank.pdf", [[], []]))

    def test_zero_page_pdf_raises_empty_document(self, monkeypatch, stub_pdf):
        class FakePdf:
            pages: list = []
            metadata: dict = {}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(dp.pdfplumber, "open", lambda *a, **k: FakePdf())
        with pytest.raises(EmptyDocumentError, match="no pages"):
            parse_pdf(stub_pdf)

    # ---- encryption -----------------------------------------------------
    def test_encrypted_without_password(self, make_pdf):
        pdf = make_pdf("enc.pdf", body_pages(1), password="pw123")
        with pytest.raises(EncryptedDocumentError, match="supply --password"):
            parse_pdf(pdf)

    def test_encrypted_wrong_password(self, make_pdf):
        pdf = make_pdf("enc.pdf", body_pages(1), password="pw123")
        with pytest.raises(EncryptedDocumentError, match="wrong password"):
            parse_pdf(pdf, ExtractionConfig(password="nope"))

    def test_encrypted_correct_password(self, make_pdf):
        pdf = make_pdf(
            "enc.pdf", [[(72, Y_UPPER, "secret body text")]], password="pw123"
        )
        r = parse_pdf(pdf, ExtractionConfig(password="pw123"))
        assert r.pages[0].markdown == "secret body text"

    @pytest.mark.parametrize(
        "raised, expected",
        [
            (dp.PDFPasswordIncorrect(), EncryptedDocumentError),
            (dp.PDFEncryptionError("x"), EncryptedDocumentError),
            (Exception("Password required"), EncryptedDocumentError),
            (Exception("file is ENCRYPTED"), EncryptedDocumentError),
            (Exception(dp.PDFPasswordIncorrect()), EncryptedDocumentError),
            (Exception("weird unrelated failure"), CorruptedDocumentError),
            (OSError("disk on fire"), CorruptedDocumentError),
        ],
    )
    def test_exception_classification(self, monkeypatch, stub_pdf, raised, expected):
        def boom(*a, **k):
            raise raised

        monkeypatch.setattr(dp.pdfplumber, "open", boom)
        with pytest.raises(expected):
            parse_pdf(stub_pdf)

    def test_encryption_fallback_bug(self, monkeypatch, stub_pdf):
        # Simulate pdfminer being absent: both sentinels become Exception.
        monkeypatch.setattr(dp, "PDFPasswordIncorrect", Exception)
        monkeypatch.setattr(dp, "PDFEncryptionError", Exception)

        def boom(*a, **k):
            raise ValueError("xref table is malformed")

        monkeypatch.setattr(dp.pdfplumber, "open", boom)
        with pytest.raises(CorruptedDocumentError):
            parse_pdf(stub_pdf)

    # ---- per-page failure isolation ------------------------------------
    def test_one_failing_page_does_not_sink_the_document(
        self, make_pdf, monkeypatch, caplog
    ):
        pdf = make_pdf("five.pdf", body_pages(5))
        real = dp._extract_page

        def flaky(page, cfg):
            if page.page_number == 2:
                raise RuntimeError("kaboom")
            return real(page, cfg)

        monkeypatch.setattr(dp, "_extract_page", flaky)
        with caplog.at_level(logging.WARNING, logger=dp.logger.name):
            r = parse_pdf(pdf)

        assert [p.status for p in r.pages] == [
            PageStatus.OK,
            PageStatus.ERROR,
            PageStatus.OK,
            PageStatus.OK,
            PageStatus.OK,
        ]
        assert r.failed_pages == [2]
        assert r.pages[1].message == "kaboom" and r.pages[1].lines == []
        assert "<!-- Page 2: extraction failed -->" in r.body

    def test_all_pages_failing_raises_empty_document(self, make_pdf, monkeypatch):
        def always(page, cfg):
            raise RuntimeError("nope")

        monkeypatch.setattr(dp, "_extract_page", always)
        with pytest.raises(EmptyDocumentError):
            parse_pdf(make_pdf("five.pdf", body_pages(3)))

    def test_error_pages_do_not_shift_ok_pages(self, make_pdf, monkeypatch):
        """Regression for the ok_idx bug: cleaned_lines[i] must line up with
        page_results[i] even when page 2 is ERROR."""
        pdf = make_pdf("mix.pdf", body_pages(4))
        real = dp._extract_page

        def flaky(page, cfg):
            if page.page_number == 2:
                raise RuntimeError("boom")
            return real(page, cfg)

        monkeypatch.setattr(dp, "_extract_page", flaky)
        r = parse_pdf(pdf)
        assert [p.number for p in r.pages] == [1, 2, 3, 4]
        assert r.pages[0].markdown and "unique1" in r.pages[0].markdown
        assert r.pages[1].status is PageStatus.ERROR
        assert r.pages[2].markdown and "unique3" in r.pages[2].markdown
        assert r.pages[3].markdown and "unique4" in r.pages[3].markdown


# =============================================================================
# 17. Graceful degradation
# =============================================================================
@needs_pdfplumber
class TestGracefulDegradation:
    def test_format_text_block_blank(self):
        assert format_text_block("", ExtractionConfig()) == ""
        assert format_text_block("  \n \t ", ExtractionConfig()) == ""

    def test_format_text_block_headings(self):
        assert format_text_block("Chapter 2\nbody", ExtractionConfig()) == (
            "# Chapter 2\n\nbody"
        )

    def test_crop_body_no_room_returns_page(self):
        degenerate = SimpleNamespace(width=0, height=0)
        assert dp._crop_body(degenerate, ExtractionConfig()) is degenerate

    @pytest.fixture
    def table_pdf(self, make_pdf):
        def page(c):
            c.drawString(72, 700, "Intro paragraph before table.")
            _grid(c, 72, 650, [["Course", "Credits"], ["CS101", "3"], ["MA201", "4"]])
            c.drawString(72, 520, "Closing paragraph after table.")

        return make_pdf("table.pdf", [page])

    def test_table_finder_crash_falls_back_to_text(self, table_pdf, monkeypatch):
        import pdfplumber.page as plumber_page

        def explode(self, *a, **k):
            raise RuntimeError("table finder exploded")

        monkeypatch.setattr(plumber_page.Page, "find_tables", explode)
        md = parse_pdf(table_pdf).pages[0].markdown
        assert "Intro paragraph before table." in md
        assert "CS101 3" in md
        assert "|" not in md

    def test_bidi_sampling_failure_does_not_abort(self, make_pdf, monkeypatch):
        real = dp._crop_body
        calls = {"n": 0}

        def flaky(page, cfg):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("sampling failed")
            return real(page, cfg)

        monkeypatch.setattr(dp, "_crop_body", flaky)
        r = parse_pdf(make_pdf("one.pdf", body_pages(1)))
        assert r.pages[0].status is PageStatus.OK
        assert r.bidi_mode == "logical"


# =============================================================================
# 18. Logging
# =============================================================================
@needs_pdfplumber
class TestLogging:
    def test_info_logs_progress(self, make_pdf, caplog):
        pdf = make_pdf("log.pdf", body_pages(3))
        with caplog.at_level(logging.INFO, logger=dp.logger.name):
            parse_pdf(pdf)
        text = "\n".join(r.getMessage() for r in caplog.records)
        assert "Extracting log.pdf" in text
        assert "bidi_mode resolved to" in text
        assert "Processing log.pdf: page 1/3" in text

    def test_progress_logging_sparse_for_long_documents(self, make_pdf, caplog):
        pdf = make_pdf("long.pdf", body_pages(25))
        with caplog.at_level(logging.INFO, logger=dp.logger.name):
            parse_pdf(pdf)
        processing = [
            r for r in caplog.records if r.getMessage().startswith("Processing")
        ]
        assert 3 <= len(processing) <= 5


# =============================================================================
# 19. End-to-end
# =============================================================================
@needs_pdfplumber
class TestEndToEnd:
    @needs_bidi
    def test_bilingual_handbook_roundtrip(self, make_pdf):
        def page1(c):
            c.drawString(72, Y_UPPER, "Chapter 1")
            c.drawString(72, Y_UPPER - 20, "Student handbook rules")
            c.drawString(72, Y_UPPER - 40, AR_VISUAL)
            _grid(c, 72, 600, [["Course", "Credits"], ["CS101", "3"], ["MA201", "4"]])

        pdf = make_pdf(
            "handbook_2024.pdf", [page1, body_pages(1, "Second")[0]], title="Handbook"
        )
        result = parse_pdf(pdf)
        text = render_markdown(
            result,
            domain="advising",
            extracted_at=datetime(2026, 5, 6, tzinfo=timezone.utc),
        )
        meta, body = _split_frontmatter(text)

        assert meta["title"] == "Handbook"
        assert meta["domain"] == "advising"
        assert meta["source_file"] == "handbook_2024.pdf"
        assert meta["lang"] == "mixed"
        assert meta["bidi_mode"] == "visual"
        assert meta["total_pages"] == 2
        assert meta["source_sha256"] == hashlib.sha256(pdf.read_bytes()).hexdigest()
        assert meta["char_count"] == len(body)
        assert "# Chapter 1" in body
        assert AR_LOGICAL in body
        assert "| Course | Credits |" in body
        assert "<!-- Page 1 -->" in body and "<!-- Page 2 -->" in body

    def test_long_document_no_cross_page_leak(self, make_pdf):
        def page(i):
            return [
                (72, Y_UPPER - 14 * k, f"Line {k} of page {i} with some words")
                for k in range(30)
            ]

        pdf = make_pdf("long.pdf", [page(i) for i in range(1, 41)])
        r = parse_pdf(pdf)
        assert [p.number for p in r.pages] == list(range(1, 41))
        assert all(p.status is PageStatus.OK for p in r.pages)
        for p in r.pages:
            assert f"Line 0 of page {p.number} with" in p.markdown
            assert f"of page {p.number + 1} " not in p.markdown
        assert render_markdown(r).count("<!-- Page ") == 40


# =============================================================================
# 20. Realistic scenarios ported from the old suite
# =============================================================================
@needs_pdfplumber
class TestRealisticHandbook:
    HEADER = "NILE UNIVERSITY - OFFICE OF THE REGISTRAR"

    @pytest.fixture
    def handbook(self, make_pdf):
        def page(n, body):
            def draw(c):
                c.drawString(72, 815, self.HEADER)
                body(c)
                c.drawString(250, 30, f"Page {n} of 2")

            return draw

        def page1(c):
            c.drawString(72, 700, "ARTICLE 1: SCOPE")
            c.drawString(72, 680, "These rules apply to all students.")
            _grid(
                c,
                72,
                650,
                [
                    ["Course", "Credits", "Prerequisite"],
                    ["CSCI101", "3", "None"],
                    ["CSCI102", "3", "CSCI101"],
                ],
                col_w=130,
            )

        def page2(c):
            c.drawString(72, 700, "1.1 Eligibility")
            c.drawString(72, 680, "\u2022 GPA of 2.0 or higher.")

        return make_pdf("bylaws.pdf", [page(1, page1), page(2, page2)])

    def test_header_and_footer_stripped(self, handbook):
        body = parse_pdf(handbook).body
        assert "NILE UNIVERSITY" not in body
        assert "Page 1 of 2" not in body
        assert "These rules apply to all students." in body

    def test_zero_margins_keep_header_but_page_markers_gone(self, handbook):
        body = parse_pdf(
            handbook, ExtractionConfig(header_margin=0, footer_margin=0)
        ).body
        assert "NILE UNIVERSITY" in body
        assert "Page 1 of 2" not in body

    def test_tables_headings_bullets(self, handbook):
        body = parse_pdf(handbook).body
        assert "## ARTICLE 1: SCOPE" in body
        assert "### 1.1 Eligibility" in body
        assert "| Course | Credits | Prerequisite |" in body
        assert "| CSCI101 | 3 | None |" in body
        assert "| CSCI102 | 3 | CSCI101 |" in body
        assert "- GPA of 2.0 or higher." in body

    def test_frontmatter_roundtrip(self, handbook):
        result = parse_pdf(handbook)
        meta, body = _split_frontmatter(render_markdown(result, domain="regulations"))
        assert meta["source_file"] == "bylaws.pdf"
        assert meta["domain"] == "regulations"
        assert meta["total_pages"] == 2 and meta["total_pages_extracted"] == 2
        assert meta["char_count"] == len(result.body)
        assert len(meta["source_sha256"]) == 64
        assert body.strip() == result.body


# =============================================================================
# 21. Regression tests for known bugs found in the analysis
# =============================================================================
@needs_pdfplumber
class TestPlanTreeFalsePositiveGuards:
    def test_electives_and_credit_alone_not_plan_tree(self):
        text = (
            "Students must complete elective courses. Each elective carries "
            "3 credit hours. CSC 493 is recommended for advanced study."
        )
        assert dp._is_plan_tree_page(text) is False

    @needs_pdfplumber
    def test_prose_page_is_not_replaced_by_code_list(self, make_pdf):
        def page(c):
            c.drawString(72, 760, "Students must complete elective courses.")
            c.drawString(72, 740, "Each elective carries 3 credit hours.")
            c.drawString(72, 720, "CSC 493 is recommended for advanced study.")

        md = parse_pdf(make_pdf("prose.pdf", [page])).pages[0].markdown
        assert "Students must complete elective courses." in md
        assert "**Courses (as listed):**" not in md

    @needs_pdfplumber
    def test_fallback_code_list_is_appended_to_prose(self, make_pdf):
        def page(c):
            c.drawString(72, 780, "Media Informatics Track")
            c.drawString(72, 760, "Students must complete the following courses.")
            c.drawString(72, 740, "CSCI 451 Digital Image Processing")
            c.drawString(72, 720, "CSCI 452 3D Computer Graphics")
            c.drawString(72, 700, "CSCI 455 Computer Vision")
            c.drawString(72, 680, "CSCI 456 Multimedia Systems")

        md = parse_pdf(make_pdf("planprose.pdf", [page])).pages[0].markdown
        assert "Students must complete the following courses." in md
        assert "**Courses (as listed):**" in md
        for code in ("CSCI 451", "CSCI 452", "CSCI 455", "CSCI 456"):
            assert code in md


class TestMergeWrappedPrereq:
    def test_wrapped_tail_appends_to_previous_row(self):
        data = [
            ["Code", "Title", "Aim", "Contents", "Credits", "Prerequisite"],
            ["CSC 101", "Intro", "Aim A", "Contents A", "3", "CSC 100"],
            [None, None, None, None, None, "and lab"],
            ["CSC 102", "Data", "Aim B", "Contents B", "3", "CSC 101"],
        ]
        out = dp._merge_wrapped_prereq(data)
        rows = {row[0]: row for row in out if row and row[0]}
        assert rows["CSC 101"][5] == "CSC 100 and lab"
        assert rows["CSC 102"][5] == "CSC 101"
        assert all(row[0] is not None for row in out)  # fragment row removed


class TestSummaryTableCodeJoinGuard:
    @pytest.mark.parametrize(
        "label,value",
        [("CS", "138"), ("TOTAL", "138"), ("AI", "132"), ("GRAND", "136")],
    )
    def test_summary_cells_are_not_merged(self, label, value):
        out = format_markdown_table([["Subject", "Credits"], [label, value]])
        assert f"| {label} | {value} |" in out
        assert f"| {label} {value} |" not in out

    def test_summary_table_with_hours_header_is_not_merged(self):
        out = format_markdown_table(
            [
                ["Course Category", "Credit Hours"],
                ["CS", "138"],
                ["AI", "132"],
                ["BMD", "136"],
            ]
        )
        assert "| CS | 138 |" in out
        assert "| AI | 132 |" in out
        assert "| BMD | 136 |" in out

    def test_course_table_still_merges_and_summary_prefix_is_rejected(self):
        out = format_markdown_table(
            [
                ["Code", "Title", "Hours"],
                ["CS", "101", "Intro"],
                ["TOTAL", "138", ""],
            ]
        )
        assert "| CS 101 |  | Intro |" in out
        assert "| TOTAL | 138 |  |" in out

    def test_multi_row_header_course_table_merges(self):
        out = format_markdown_table(
            [
                ["Course", "", "", "Course Title", ""],
                ["Code", "", "", "", ""],
                ["", "CSEC 29", "1", "Industrial/Research Training I", "4"],
                ["", "CSEC 39", "1", "Industrial/Research Training II", "4"],
            ]
        )
        assert "|  | CSEC 291 |  | Industrial/Research Training I | 4 |" in out
        assert "|  | CSEC 391 |  | Industrial/Research Training II | 4 |" in out


class TestArabicSpacingPhraseGuards:
    @pytest.mark.parametrize(
        "left,right,joined",
        [
            ("كل", "ما", "كلما"),
            ("في", "ما", "فيما"),
            ("من", "ما", "منما"),
            ("عن", "ما", "عنما"),
        ],
    )
    def test_common_word_pairs_are_not_joined(self, left, right, joined):
        text = (
            f"{left} {right} يلي. {left} {right} يلي. "
            f"{joined} يلي. {joined} يلي."
        )
        out = repair_arabic_word_spacing(text)
        assert f"{left} {right}" in out
        assert joined in out

    def test_bigram_frequency_does_not_cross_line_breaks(self):
        freq = dp._arabic_bigram_frequencies("كل\nما")
        assert freq[("كل", "ما")] == 0

    @pytest.mark.parametrize(
        "split,joined",
        [
            ("العلمي ة", "العلمية"),
            ("الدراس ة", "الدراسة"),
            ("البرنام ج", "البرنامج"),
            ("الرياضيا ت", "الرياضيات"),
            ("معتم د", "معتمد"),
        ],
    )
    def test_single_letter_fragments_are_rejoined(self, split, joined):
        # The joined form is attested, while the single-letter fragment must
        # never be treated as a standalone word just because it is frequent.
        text = f"{split} هنا. {joined} هنا. {joined} هنا."
        out = repair_arabic_word_spacing(text)
        assert split not in out
        assert joined in out

    def test_multi_step_fragment_chain_is_rejoined(self):
        text = (
            "معتم د ة هنا. معتمد هنا. معتمد هنا. "
            "معتمدة هنا. معتمدة هنا."
        )
        out = repair_arabic_word_spacing(text)
        assert "معتم د ة" not in out
        assert "معتمدة" in out


class TestHeadingAnchoring:
    def test_english_sentence_continuation_not_heading(self):
        assert (
            dp._heading_level("Article 15 requires approval of the dean") is None
        )
        assert (
            dp._heading_level("Section 3 sets out the rules for admission") is None
        )

    def test_english_keyword_headings_still_detected(self):
        assert dp._heading_level("Article 15: Approval") == 2
        assert dp._heading_level("Chapter 12 Introduction") == 1

    def test_arabic_sentence_continuation_not_heading(self):
        assert dp._heading_level("المادة 5 تنص على أحكام القبول") is None
        assert dp._heading_level("المادة 5: أحكام القبول") == 2

    def test_long_arabic_keyword_not_heading(self):
        line = (
            "ثانياً: يشترط للحصول على درجة البكالوريوس أن يجتاز الطالب "
            "جميع المقررات المطلوبة في البرنامج"
        )
        assert len(line) > 60
        assert dp._heading_level(line) is None
        assert dp._heading_level("ثانياً: يشترط") == 3

    def test_empty_roman_numeral_not_heading(self):
        assert dp._heading_level(") Notes") is None

    @pytest.mark.parametrize(
        "line",
        [
            "2024. Student handbook",
            "12. Approval by Dean required",
            "2.0 GPA required",
            "i) The student must attend",
            "CSC 101",
        ],
    )
    def test_heading_false_positives_are_rejected(self, line):
        assert dp._heading_level(line) is None

    def test_numbered_outline_headings_still_detected(self):
        assert dp._heading_level("1. Introduction") == 2
        assert dp._heading_level("1.2 Scope") == 3
        assert dp._heading_level("1.2.3 Detail") == 4
        assert dp._heading_level("I. Introduction") == 1

    def test_arabic_document_title_is_heading(self):
        assert dp._heading_level("اللائحة الداخلية") == 2
        assert dp._heading_level("اللائحة التنفيذية") == 2

    def test_visual_order_article_with_title_is_heading(self):
        assert dp._heading_level("مادة )1(: رؤية الكلية:") == 2
        assert dp._heading_level("مادة )2(: رسالة الكلية:") == 2


class TestRecurringUnicodeNormalization:
    def test_tatweel_and_zero_width_variants_are_removed(self):
        headers = [
            "تحصـــل رســـوم الخدمـــة",
            "تحصل رسوم الخدمة",
            "تحص\u200bل رسوم الخدمة",
            "تحصل رســوم الخدمـة",
            "تحصل رسوم الخدمة",
        ]
        pages = [[headers[i], f"body {i}"] for i in range(len(headers))]
        out = remove_recurring_lines(pages)
        for page in out:
            assert all("تحص" not in line for line in page)
            assert any(line.startswith("body") for line in page)


class TestOffsetCropBox:
    class _OffsetPage:
        bbox = (10.0, 20.0, 610.0, 820.0)
        width = 600.0
        height = 800.0

        def __init__(self):
            self.called = None

        def within_bbox(self, bbox, relative=False):
            self.called = bbox
            return "cropped"

    def test_crop_uses_bbox_origin(self):
        page = self._OffsetPage()
        out = dp._crop_body(
            page, ExtractionConfig(header_margin=50, footer_margin=50)
        )
        assert out == "cropped"
        assert page.called == (10.0, 70.0, 610.0, 770.0)


@needs_pdfplumber
class TestSideTextBesideTables:
    def test_text_beside_narrow_table_is_kept(self, make_pdf):
        def draw(c):
            _grid(c, 72, 740, [["A", "B"], ["1", "2"]], col_w=[50, 50])
            c.drawString(300, 720, "Side note beside table")

        md = parse_pdf(make_pdf("side.pdf", [draw])).pages[0].markdown
        assert "Side note beside table" in md
        assert "| A | B |" in md

    def test_side_by_side_tables_are_ordered_left_to_right(self, make_pdf):
        def draw(c):
            _grid(c, 72, 740, [["Left", "X"], ["L1", "1"]], col_w=[50, 50])
            _grid(c, 300, 740, [["Right", "Y"], ["R1", "2"]], col_w=[50, 50])

        md = parse_pdf(make_pdf("side_tables.pdf", [draw])).pages[0].markdown
        assert md.index("Left") < md.index("Right")

    def test_standalone_number_between_tables_is_kept(self, make_pdf):
        def draw(c):
            _grid(c, 72, 760, [["A", "B"], ["1", "2"]], col_w=[60, 60])
            c.drawString(72, 670, "2025")
            _grid(c, 72, 630, [["C", "D"], ["3", "4"]], col_w=[60, 60])

        md = parse_pdf(make_pdf("band_number.pdf", [draw])).pages[0].markdown
        assert "2025" in md


@needs_pdfplumber
class TestRecurringLinesOnTablePages:
    def test_letterhead_is_removed_from_table_pages(self, make_pdf):
        def page(i):
            def draw(c):
                c.drawString(72, 780, "NILE UNIVERSITY")
                _grid(c, 72, 700, [["Course", "Credits"], ["CS101", "3"]])
                c.drawString(72, 600, f"Body {i}")

            return draw

        pdf = make_pdf("letterhead.pdf", [page(i) for i in range(5)])
        result = parse_pdf(pdf)
        for p in result.pages:
            assert "NILE UNIVERSITY" not in p.markdown
            assert "CS101" in p.markdown

    def test_visual_order_letterhead_is_matched_after_bidi_repair(self):
        cfg = ExtractionConfig(recurring_min_pages=3)
        pages = [[AR_VISUAL, f"body {i}"] for i in range(5)]
        out = remove_recurring_lines(pages, cfg, "visual")
        assert all(AR_VISUAL not in lines for lines in out)

        keys = dp._recurring_line_keys(pages, cfg, "visual")
        rendered = dp.fix_arabic_bidi(AR_VISUAL, "visual")
        md = rendered + "\n\nbody text"
        cleaned = dp._drop_recurring_markdown_lines(md, keys, cfg)
        assert rendered not in cleaned
        assert "body text" in cleaned


class TestCrossPageLinesRefresh:
    def test_lines_are_refreshed_after_split_row_repair(self):
        prev = PageResult(
            24,
            PageStatus.OK,
            markdown=(
                "| MATH | Probability and Statistics | 2 | 2 | 0 | 3 | "
                "MATH 121 Calculus I and Analytical |"
            ),
        )
        curr = PageResult(
            25,
            PageStatus.OK,
            markdown=(
                "| 202 |  |  |  |  |  | Geometry |\n"
                "| --- | --- | --- | --- | --- | --- | --- |\n"
                "| MATH 223 | Differential Equations | 2 | 2 | 0 | 3 | "
                "MATH 122 Calculus II |"
            ),
        )
        dp._repair_cross_page_tables([prev, curr])
        assert any("MATH 202" in line for line in prev.lines)


class TestKnownBugs:
    """Each test is xfail(strict=True) — remove the marker when the bug is fixed."""

    def test_all_caps_recurring_letterhead_removed(self, make_pdf):
        def page(i):
            return [
                (72, 780, "NILE UNIVERSITY"),
                (72, Y_UPPER, f"Body line {i}"),
            ]

        pdf = make_pdf("caps.pdf", [page(i) for i in range(5)])
        r = parse_pdf(pdf, ExtractionConfig(header_margin=0, footer_margin=0))
        for p in r.pages:
            assert "NILE UNIVERSITY" not in p.markdown

    def test_tatweel_stripped(self):
        # Two pages with the same semantic text but different tatweel lengths
        # should be de-duplicated as recurring.
        v1 = "تحصـــل رســـوم الخدمـــة"
        v2 = "تحصل رسوم الخدمة"
        assert dp._normalize_unicode(v1) == dp._normalize_unicode(v2)


# =============================================================================
# 22. Lam-alef ligature glyphs in visual-order PDFs
# =============================================================================
class TestLigatureChars:
    @staticmethod
    def _page(*texts):
        return SimpleNamespace(chars=[{"text": t} for t in texts])

    def test_two_char_ligatures_are_reversed_in_place(self):
        page = self._page(
            "\u0644\u0627", "\u0644\u0623", "\u0644\u0625", "\u0644\u0622"
        )
        assert prepare_ligature_chars(page) == 4
        assert [c["text"] for c in page.chars] == [
            "\u0627\u0644",
            "\u0623\u0644",
            "\u0625\u0644",
            "\u0622\u0644",
        ]

    def test_ordinary_chars_and_real_definite_article_untouched(self):
        page = self._page("\u0627", "\u0644", "\u0627\u0644", "a", "fi")
        assert prepare_ligature_chars(page) == 0
        assert [c["text"] for c in page.chars] == [
            "\u0627",
            "\u0644",
            "\u0627\u0644",
            "a",
            "fi",
        ]

    def test_page_without_chars_is_skipped(self):
        assert prepare_ligature_chars(SimpleNamespace()) == 0

    @needs_bidi
    def test_visual_reversal_restores_the_ligature(self):
        logical = "\u0644\u0627 \u064a\u062c\u0648\u0632"  # لا يجوز
        # pdfminer emits the ligature glyph as the two logical chars, but the line
        # around it is stored reversed (visual order).
        raw = logical[::-1].replace("\u0627\u0644", "\u0644\u0627")
        assert fix_arabic_bidi(raw, "visual") != logical  # the bug being fixed
        page = self._page("\u0644\u0627")
        prepare_ligature_chars(page)
        fixed_raw = raw.replace("\u0644\u0627", page.chars[0]["text"])
        assert fixed_raw == logical[::-1]
        assert fix_arabic_bidi(fixed_raw, "visual") == logical

    @needs_pdfplumber
    def test_only_visual_mode_prepares_chars(self, make_pdf, monkeypatch):
        calls = []
        real = dp.prepare_ligature_chars
        monkeypatch.setattr(
            dp, "prepare_ligature_chars", lambda p: calls.append(1) or real(p)
        )
        pdf = make_pdf("lig.pdf", [[(72, Y_UPPER, AR_LOGICAL)]])
        parse_pdf(pdf, ExtractionConfig(bidi_mode="logical"))
        assert calls == []
        parse_pdf(pdf, ExtractionConfig(bidi_mode="visual"))
        # Once during the extraction pass, once again in the markdown pass
        # because flush_cache() may make pdfplumber re-parse the page.
        assert calls == [1, 1]


# =============================================================================
# 22. 2025 bylaws fixes: split course codes, cross-page tables, Arabic spacing
# =============================================================================
class TestJoinSplitCourseCodes:
    def test_adjacent_cells_are_rejoined(self):
        out = format_markdown_table(
            [
                ["Code", "Title", "Hours"],
                ["", "AIS", "291", "Industrial/Research Training I", "4"],
                ["", "CSEC 29", "1", "Industrial/Research Training I", "4"],
            ]
        )
        assert "|  | AIS 291 |  | Industrial/Research Training I | 4 |" in out
        assert "|  | CSEC 291 |  | Industrial/Research Training I | 4 |" in out

    def test_full_code_is_not_changed(self):
        out = format_markdown_table([["Code", "Title"], ["MATH 120", "Pre-calculus"]])
        assert "| MATH 120 | Pre-calculus |" in out

    def test_credit_columns_are_not_joined(self):
        out = format_markdown_table(
            [["Code", "Title", "L", "T"], ["MATH 120", "Pre-calculus", "2", "2"]]
        )
        assert "| MATH 120 | Pre-calculus | 2 | 2 |" in out


class TestCrossPageTableRepair:
    @staticmethod
    def _page(number, markdown):
        return PageResult(number, PageStatus.OK, markdown=markdown)

    def test_split_row_is_merged_on_previous_page(self):
        prev = (
            "| MATH | Probability and Statistics | 2 | 2 | 0 | 3 | "
            "MATH 121 Calculus I and Analytical |"
        )
        curr = (
            "| 202 |  |  |  |  |  | Geometry |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| MATH 223 | Differential Equations | 2 | 2 | 0 | 3 | "
            "MATH 122 Calculus II |"
        )
        pages = [self._page(24, prev), self._page(25, curr)]
        dp._repair_cross_page_tables(pages)
        assert "MATH 202" in pages[0].markdown
        assert "Analytical Geometry" in pages[0].markdown
        assert "| 202 |" not in pages[1].markdown
        assert "Table continues from page 24" in pages[1].markdown

    def test_schema_change_is_labelled(self):
        prev = (
            "| Course Code | Course Title | Credits |\n"
            "| --- | --- | --- |\n"
            "| HUMA 111 | Logic | 3 |"
        )
        curr = (
            "| HUMA 203 |  | Ethics in IT | 3 | 0 | 0 | 3 | High School |  |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| SSCI 101 |  | Heritage | 3 | 0 | 0 | 3 | High School |  |"
        )
        pages = [self._page(46, prev), self._page(47, curr)]
        dp._repair_cross_page_tables(pages)
        assert "column layout changed from 3 to 9 columns" in pages[1].markdown

    def test_new_table_after_a_table_is_not_labelled(self):
        prev = (
            "| Subject | Credits |\n| --- | --- |\n"
            "| Total Credit Hours | 138 |"
        )
        curr = "|  | New Section Header |  |\n| --- | --- | --- |\n| A | B | C |"
        pages = [self._page(23, prev), self._page(24, curr)]
        dp._repair_cross_page_tables(pages)
        assert "Table continues" not in pages[1].markdown


class TestRepairArabicWordSpacing:
    def test_attested_split_words_are_joined(self):
        text = (
            "المعلومات مفيدة. المعلومات مهمة. المعلوما ت مفيدة. "
            "الحاسب آلة. الحاسب سريع. الحاس ب آلة."
        )
        out = repair_arabic_word_spacing(text)
        assert "المعلوما ت" not in out
        assert "الحاس ب" not in out
        assert "المعلومات" in out
        assert "الحاسب" in out

    def test_real_word_boundaries_are_kept(self):
        text = "من على الطاولة. من على الأرض."
        assert repair_arabic_word_spacing(text) == text

    def test_latin_and_table_pipes_untouched(self):
        text = "| A | B |\n| --- | --- |\n| MATH 120 | Pre-calculus |"
        assert repair_arabic_word_spacing(text) == text


# =============================================================================
# 23. 2025 bylaws header fixes
# =============================================================================
class TestBylaws2025CourseHeaderFixes:
    def test_title_rows_are_emitted_as_prose_before_the_table(self):
        rows = [
            ["علوم الحاسب الأساسية", "", "", "", "", "", ""],
            ["Basic Computing Sciences (38 credit hours)", "", "", "", "", "", ""],
            ["Compulsory: 38 credit hours", "", "", "", "", "", ""],
            ["Course", "", "Contact Hours", "", "", "Credit", ""],
            ["", "Course Title", "", "", "", "", "Prerequisite"],
            ["Code", "", "Lecture", "Tutorial", "Lab", "Hours", ""],
            ["", "", "", "", "", "", ""],
            [
                "CSC 101",
                "Introduction to Computational Thinking",
                "2",
                "2",
                "1",
                "3",
                "High School certificate or equivalent",
            ],
        ]
        out = format_markdown_table(rows)
        lines = out.splitlines()
        header = (
            "| Course Code | Course Title | Contact Hours Lecture | Tutorial | "
            "Lab | Credit Hours | Prerequisite |"
        )
        assert header in lines
        assert "Basic Computing Sciences (38 credit hours)" in lines
        assert "Compulsory: 38 credit hours" in lines
        assert lines.index("Basic Computing Sciences (38 credit hours)") < lines.index(
            header
        )
        assert "| CSC 101 |" in out

    def test_split_header_fragments_join_without_a_space(self):
        rows = [[""] * 15 for _ in range(5)]
        rows[0][0] = "Basic Sciences and Mathematics (25 credit hours)"
        rows[1][0] = "Course\nCode"
        rows[1][2] = "Course Title"
        rows[1][4] = "Contact Hours"
        rows[1][11] = "Credit\nHours"
        rows[1][13] = "Prerequisite"
        rows[2][4] = "Lect"
        rows[2][7] = "Tutor"
        rows[2][9] = "Lab"
        rows[3][4] = "ure"
        rows[3][7] = "ial"
        rows[4][0] = "MATH 120"
        rows[4][2] = "Pre-calculus Mathematics"
        rows[4][3] = "2"
        rows[4][6] = "2"
        rows[4][11] = "0"
        rows[4][13] = "0"
        rows[4][14] = "High School certificate"
        out = format_markdown_table(rows)
        header = (
            "| Course Code |  | Course Title |  | Contact Hours Lecture |  |  | "
            "Tutorial |  | Lab |  | Credit Hours |  | Prerequisite |"
        )
        assert header in out
        assert "Lect ure" not in out
        assert "Tutor ial" not in out

    def test_course_data_first_row_gets_a_blank_header(self):
        rows = [
            [
                "CSC 381",
                "",
                "Digital Signal Processing",
                "2",
                "",
                "",
                "0",
                "",
                "",
                "2",
                "",
                "",
                "3",
                "",
                "",
                "MATH 313",
                "",
            ],
            [
                "AIS 305",
                "",
                "Machine learning",
                "2",
                "",
                "",
                "0",
                "",
                "",
                "2",
                "",
                "",
                "3",
                "",
                "",
                "AIS 201",
                "",
            ],
        ]
        out = format_markdown_table(rows)
        lines = out.splitlines()
        assert lines[0] == "| " + " | ".join([""] * 17) + " |"
        assert lines[1] == "| " + " | ".join(["---"] * 17) + " |"
        assert lines[2].startswith("| CSC 381 |")


class TestBylaws2025ParseAndChunkJoin:
    """The parser fix and the chunker fix must work together (issues #1/#2)."""

    def test_label_row_and_two_row_header_survive_parse_then_chunk(
        self, make_pdf
    ) -> None:
        from app.ingestion.chunker import chunk_text

        class _WordTokenizer:
            def count_tokens(self, text: str) -> int:
                return len(text.split())

        def page(c):
            c.setFont("Helvetica", 7)
            _grid(
                c,
                40,
                740,
                [
                    ["Code", "Title", "Credits"],
                    ["AIS 201", "Intro to AI", "3"],
                    ["CSC 204", "Data Structures", "3"],
                    ["CSC 231", "Algorithms", "3"],
                ],
                col_w=100,
            )
            _grid(
                c,
                40,
                560,
                [
                    ["Basic Computing Sciences", "", "", "", ""],
                    ["Course", "", "Contact Hours", "", "Credit"],
                    ["Code", "Course Title", "Lecture", "Lab", "Hours"],
                    ["CSC 101", "Intro Computing", "2", "1", "3"],
                    ["CSC 102", "Programming I", "2", "1", "3"],
                    ["CSC 211", "Digital Logic", "2", "1", "3"],
                ],
                col_w=105,
                row_h=26,
            )

        pdf = make_pdf("join.pdf", [page])
        body = parse_pdf(pdf).body

        # Stage 1 (parser, issues #1/#2): the label row becomes prose above
        # the table and the two header rows collapse into one header row.
        assert "\nBasic Computing Sciences\n" in body
        assert (
            "| Course Code | Course Title | Contact Hours Lecture | Lab | "
            "Credit Hours |"
        ) in body
        assert "|  |  |  |  |  |" not in body

        # Stage 2 (chunker): the label is packed with the table it introduces,
        # not stranded at the end of the previous table's chunk.
        chunks = chunk_text(body, _WordTokenizer(), chunk_tokens=40, overlap_tokens=0)
        hit = [chunk for chunk in chunks if "Basic Computing Sciences" in chunk.content]
        assert len(hit) == 1
        assert "| Course Code | Course Title |" in hit[0].content
        assert "| CSC 101 |" in hit[0].content
        assert "| CSC 231 |" not in hit[0].content


class TestBylaws2025CrossPageBlankHeader:
    @staticmethod
    def _page(number, markdown):
        return PageResult(number, PageStatus.OK, markdown=markdown)

    def test_blank_header_does_not_hide_a_schema_change(self):
        prev = (
            "| Course Code | Course Title | Credits |\n"
            "| --- | --- | --- |\n"
            "| HUMA 111 | Logic | 3 |"
        )
        curr = (
            "|  |  |  |  |  |  |  |  |  |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| HUMA 203 |  | Ethics in IT | 3 | 0 | 0 | 3 | High School |  |\n"
            "| SSCI 101 |  | Heritage | 3 | 0 | 0 | 3 | High School |  |"
        )
        pages = [self._page(46, prev), self._page(47, curr)]
        dp._repair_cross_page_tables(pages)
        assert "column layout changed from 3 to 9 columns" in pages[1].markdown

    def test_split_row_merges_when_continuation_has_a_blank_header(self):
        prev = (
            "| MATH | Probability and Statistics | 2 | 2 | 0 | 3 | "
            "MATH 121 Calculus I and Analytical |"
        )
        curr = (
            "|  |  |  |  |  |  |  |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| 202 |  |  |  |  |  | Geometry |\n"
            "| MATH 223 | Differential Equations | 2 | 2 | 0 | 3 | "
            "MATH 122 Calculus II |"
        )
        pages = [self._page(24, prev), self._page(25, curr)]
        dp._repair_cross_page_tables(pages)
        assert "MATH 202" in pages[0].markdown
        assert "| 202 |" not in pages[1].markdown
        assert "Table continues from page 24" in pages[1].markdown
