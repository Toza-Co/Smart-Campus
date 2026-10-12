"""Unit tests for the PDF -> Markdown extraction engine and CLI."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.services.document_parser import (
    CorruptedDocumentError,
    EmptyDocumentError,
    EncryptedDocumentError,
    ExtractionConfig,
    PageStatus,
    clean_page_lines,
    detect_language,
    fix_arabic_bidi,
    format_markdown_table,
    is_valid_table,
    lines_to_markdown,
    parse_pdf,
    remove_recurring_lines,
    render_markdown,
)
from tests.pdf_factory import build_encrypted_pdf, build_pdf

HEADER = (72.0, 765.0, "NILE UNIVERSITY - OFFICE OF THE REGISTRAR")


def _page(n: int, total: int, *body: tuple[float, float, str]) -> list:
    return [HEADER, *body, (290.0, 30.0, f"Page {n} of {total}")]


@pytest.fixture
def handbook(tmp_path: Path) -> Path:
    """Two-page PDF with header, footer, headings, a table and bullets."""
    table_lines = [
        (70.0, 615.0, 450.0, 615.0),
        (70.0, 630.0, 450.0, 630.0),
        (70.0, 645.0, 450.0, 645.0),
        (70.0, 665.0, 450.0, 665.0),
        (70.0, 615.0, 70.0, 665.0),
        (190.0, 615.0, 190.0, 665.0),
        (310.0, 615.0, 310.0, 665.0),
        (450.0, 615.0, 450.0, 665.0),
    ]
    pages = [
        _page(
            1,
            2,
            (72, 700, "ARTICLE 1: SCOPE"),
            (72, 680, "These rules apply to all students."),
            (72, 652, "Course"),
            (200, 652, "Credits"),
            (320, 652, "Prerequisite"),
            (72, 637, "CSCI101"),
            (200, 637, "3"),
            (320, 637, "None"),
            (72, 622, "CSCI102"),
            (200, 622, "3"),
            (320, 622, "CSCI101"),
        ),
        _page(
            2,
            2,
            (72, 700, "1.1 Eligibility"),
            (72, 680, "\u2022 GPA of 2.0 or higher."),
        ),
    ]
    path = tmp_path / "bylaws.pdf"
    path.write_bytes(build_pdf(pages, lines=[table_lines, []]))
    return path


# -----------------------------------------------------------------------------
# parse_pdf / render_markdown
# -----------------------------------------------------------------------------
def test_strips_header_and_footer_margins(handbook: Path) -> None:
    body = parse_pdf(handbook).body
    assert "NILE UNIVERSITY" not in body
    assert "Page 1 of 2" not in body
    assert "These rules apply to all students." in body


def test_zero_margins_keep_header_text(handbook: Path) -> None:
    config = ExtractionConfig(header_margin=0, footer_margin=0)
    body = parse_pdf(handbook, config).body
    assert "NILE UNIVERSITY" in body
    # Page markers are still removed by the regex post-cleaning.
    assert "Page 1 of 2" not in body


def test_formats_tables_headings_and_bullets(handbook: Path) -> None:
    body = parse_pdf(handbook).body
    assert "## ARTICLE 1: SCOPE" in body
    assert "### 1.1 Eligibility" in body
    assert "| Course | Credits | Prerequisite |" in body
    assert "| --- | --- | --- |" in body
    assert "| CSCI101 | 3 | None |" in body
    assert "| CSCI102 | 3 | CSCI101 |" in body
    assert "- GPA of 2.0 or higher." in body
    assert "<!-- Page 1 -->" in body and "<!-- Page 2 -->" in body


def test_render_markdown_frontmatter(handbook: Path) -> None:
    result = parse_pdf(handbook)
    document = render_markdown(result, domain="regulations")
    assert document.startswith("---\n")
    _, frontmatter, body = document.split("---\n", 2)
    meta = yaml.safe_load(frontmatter)
    assert meta["source_file"] == "bylaws.pdf"
    assert meta["domain"] == "regulations"
    assert meta["total_pages"] == 2
    assert meta["total_pages_extracted"] == 2
    assert meta["char_count"] == len(result.body)
    assert meta["empty_pages"] == []
    assert len(meta["source_sha256"]) == 64
    assert isinstance(meta["extracted_at"], str)
    assert body.strip() == result.body


def test_empty_page_is_reported_not_fatal(tmp_path: Path) -> None:
    path = tmp_path / "mixed.pdf"
    path.write_bytes(build_pdf([[(72, 700, "Real content here.")], []]))
    result = parse_pdf(path)
    assert result.empty_pages == [2]
    assert result.pages[1].status is PageStatus.EMPTY
    assert "<!-- Page 2: no extractable text -->" in result.body


def test_document_without_text_raises(tmp_path: Path) -> None:
    path = tmp_path / "scanned.pdf"
    path.write_bytes(build_pdf([[], []]))
    with pytest.raises(EmptyDocumentError):
        parse_pdf(path)


def test_corrupted_pdf_raises(tmp_path: Path) -> None:
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"%PDF-1.4\nnot really a pdf")
    with pytest.raises(CorruptedDocumentError):
        parse_pdf(path)


def test_password_protected_pdf(tmp_path: Path) -> None:
    path = tmp_path / "locked.pdf"
    path.write_bytes(
        build_encrypted_pdf([[(72, 700, "Secret rules.")]], user_password="s3cret")
    )

    with pytest.raises(EncryptedDocumentError, match="password"):
        parse_pdf(path)
    with pytest.raises(EncryptedDocumentError, match="wrong password"):
        parse_pdf(path, ExtractionConfig(password="nope"))
    assert "Secret rules." in parse_pdf(path, ExtractionConfig(password="s3cret")).body


def test_permissions_only_encryption_opens_with_empty_password(tmp_path: Path) -> None:
    path = tmp_path / "restricted.pdf"
    path.write_bytes(
        build_encrypted_pdf([[(72, 700, "Open rules.")]], user_password="")
    )
    assert "Open rules." in parse_pdf(path).body


def test_rotated_page_margins(tmp_path: Path) -> None:
    """With /Rotate 90 the displayed top edge is the user-space left edge."""
    raw = build_pdf(
        [[(20, 400, "LEFT EDGE HEADER"), (300, 400, "Body text.")]], rotate=90
    )
    path = tmp_path / "rotated.pdf"
    path.write_bytes(raw)
    body = parse_pdf(path).body
    assert "LEFT EDGE HEADER" not in body
    assert "Body" in body and "text." in body


def test_invalid_config_rejected() -> None:
    with pytest.raises(ValueError):
        ExtractionConfig(header_margin=-1)
    with pytest.raises(ValueError):
        ExtractionConfig(start_page=0)
    with pytest.raises(ValueError):
        ExtractionConfig(start_page=5, end_page=2)


# -----------------------------------------------------------------------------
# Bilingual Arabic / English and BiDi handling
# -----------------------------------------------------------------------------
def test_detect_language() -> None:
    assert detect_language("This is a strictly English text paragraph.") == "en"
    assert (
        detect_language(
            "هذا نص باللغة العربية الخالصة يوضح لائحة الكلية والدراسات الأكاديمية"
        )
        == "ar"
    )
    assert (
        detect_language(
            "جامعة النيل - CSCI 101 Introduction to Computer Science Course"
        )
        == "mixed"
    )


def test_fix_arabic_bidi_logical_and_reversed() -> None:
    # 1. Natural logical text remains unchanged
    logical = "جامعة النيل الأهلية"
    assert fix_arabic_bidi(logical) == logical

    # 2. Visual reversed text (ends with reversed chars, begins with Taa Marbuta)
    reversed_word = "ةعماج"
    restored = fix_arabic_bidi(reversed_word)
    assert restored == "جامعة"

    # 3. Unicode presentation forms normalized via NFKC
    # (e.g. presentation forms for سلام)
    pres = "\ufeb3\ufee0\ufe8e\ufee1"
    assert fix_arabic_bidi(pres) == "سلام"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("الباب الأول: الأحكام العامة", "# الباب الأول: الأحكام العامة"),
        ("الفصل الثاني: نظام الدراسة", "# الفصل الثاني: نظام الدراسة"),
        ("المادة 15: الساعات المعتمدة", "## المادة 15: الساعات المعتمدة"),
        ("اللائحة التنفيذية 2026", "## اللائحة التنفيذية 2026"),
        ("أولاً: شروط التسجيل", "### أولاً: شروط التسجيل"),
        ("بند 3: مواعيد الحذف والإضافة", "### بند 3: مواعيد الحذف والإضافة"),
    ],
)
def test_arabic_heading_detection(line: str, expected: str) -> None:
    assert lines_to_markdown([line]) == expected


# -----------------------------------------------------------------------------
# Table extraction & validation helpers
# -----------------------------------------------------------------------------
def test_is_valid_table() -> None:
    valid_data = [
        ["Course", "Credits", "Grade"],
        ["CSCI101", "3", "A"],
        ["CSCI102", "3", "B+"],
    ]
    assert is_valid_table(valid_data) is True

    # Single column or mostly empty rows should be rejected
    single_col = [["Paragraph 1"], ["Paragraph 2"]]
    assert is_valid_table(single_col) is False

    empty_data: list[list] = [[None, None], ["", ""]]
    assert is_valid_table(empty_data) is False


def test_format_markdown_table_pipe_syntax() -> None:
    raw_rows = [
        ["Course", "Description", "Prerequisite"],
        ["CSCI101", "Intro to CS\nwith Python", "None"],
        ["CSCI102", "Data Structures | Algorithms", "CSCI101"],
    ]
    md = format_markdown_table(raw_rows)
    assert "| Course | Description | Prerequisite |" in md
    assert "| --- | --- | --- |" in md
    assert "| CSCI101 | Intro to CS with Python | None |" in md
    assert r"| CSCI102 | Data Structures \| Algorithms | CSCI101 |" in md


# -----------------------------------------------------------------------------
# Page range extraction & streaming
# -----------------------------------------------------------------------------
def test_page_range_extraction(tmp_path: Path) -> None:
    pages = [[(72, 700, f"Page {n} unique content text.")] for n in range(1, 5)]
    path = tmp_path / "four_pages.pdf"
    path.write_bytes(build_pdf(pages))

    # Extract pages 2 to 3
    config = ExtractionConfig(start_page=2, end_page=3)
    result = parse_pdf(path, config)
    assert result.total_pages == 4
    assert result.total_pages_extracted == 2
    assert [p.number for p in result.pages] == [2, 3]
    assert "Page 2 unique content" in result.body
    assert "Page 3 unique content" in result.body
    assert "Page 1 unique content" not in result.body
    assert "Page 4 unique content" not in result.body


def test_page_range_invalid_range_raises(tmp_path: Path) -> None:
    path = tmp_path / "doc.pdf"
    path.write_bytes(build_pdf([[(72, 700, "Content")]]))
    with pytest.raises(ValueError, match="Invalid page range"):
        parse_pdf(path, ExtractionConfig(start_page=5, end_page=6))


# -----------------------------------------------------------------------------
# Line-level helpers
# -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "marker", ["Page 3", "Page 3 of 12", "page 3/12", "3 of 12", "- 7 -", "[4]"]
)
def test_page_markers_removed_anywhere(marker: str) -> None:
    assert clean_page_lines(["Intro", marker, "More text"]) == ["Intro", "More text"]


def test_standalone_numbers_only_removed_at_page_edges() -> None:
    lines = ["12", "Credits required", "3", "Closing line", "  12  "]
    assert clean_page_lines(lines) == ["Credits required", "3", "Closing line"]


def test_unicode_normalisation() -> None:
    assert clean_page_lines(["of\ufb01ce\u00a0hours\u200b"]) == ["office hours"]


def test_recurring_letterheads_removed() -> None:
    pages = [
        [
            "Smart Campus Handbook 2026 - rev 3",
            f"Article {n}",
            f"Body text for article {n}.",
            "Confidential - internal use",
        ]
        for n in range(1, 5)
    ]
    cleaned = remove_recurring_lines(pages)
    for n, lines in enumerate(cleaned, start=1):
        # Letterhead + footer go; digit-varying headings must survive.
        assert lines == [f"Article {n}", f"Body text for article {n}."]


def test_repeated_table_header_is_not_a_letterhead() -> None:
    pages = [
        ["Course     Credits", f"CSCI10{n}    3", f"Notes for page {n}."]
        for n in range(1, 5)
    ]
    assert remove_recurring_lines(pages) == pages


def test_recurring_needs_minimum_pages() -> None:
    pages = [["Letterhead", "a"], ["Letterhead", "b"]]
    assert remove_recurring_lines(pages) == pages


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("CHAPTER 2 ADMISSION", "# CHAPTER 2 ADMISSION"),
        ("IV. Grading Policy", "# IV. Grading Policy"),
        ("Article 5: Attendance", "## Article 5: Attendance"),
        ("1. Introduction", "## 1. Introduction"),
        ("PARKING RULES", "## PARKING RULES"),
        ("2.3 Late Registration", "### 2.3 Late Registration"),
        ("2.3.1 Required Documents", "#### 2.3.1 Required Documents"),
        ("1. Students must submit the form.", "1. Students must submit the form."),
        ("3.5 credit hours are required", "3.5 credit hours are required"),
        ("C. Fees", "C. Fees"),
    ],
)
def test_heading_detection(line: str, expected: str) -> None:
    assert lines_to_markdown([line]) == expected


def test_prose_with_double_spaces_is_not_a_table() -> None:
    lines = [
        "The committee reviews  every application within ten working days of",
        "submission and  notifies the student by email once a decision is made.",
    ]
    assert "|" not in lines_to_markdown(lines)


def test_table_with_wrapped_cell_and_pipe_escaping() -> None:
    lines = [
        "Rule        Description",
        "R1          Park only in zones A|B",
        "R2          Overnight parking requires",
        "            a permit from security",
    ]
    markdown = lines_to_markdown(lines)
    assert "| Rule | Description |" in markdown
    assert "| R1 | Park only in zones A\\|B |" in markdown
    assert "| R2 | Overnight parking requires a permit from security |" in markdown


def test_blank_lines_collapsed_and_indentation_stripped() -> None:
    markdown = lines_to_markdown(["      First paragraph.", "", "", "", "    Second."])
    assert markdown == "First paragraph.\n\nSecond."


def test_feature_toggles() -> None:
    config = ExtractionConfig(detect_tables=False, detect_headings=False)
    markdown = lines_to_markdown(["PARKING RULES", "Zone    Fee", "A       10"], config)
    assert "#" not in markdown and "|" not in markdown


# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------
def _cli():  # imported lazily: the module adjusts sys.path on import
    from scripts import extract_documents

    return extract_documents


def test_cli_single_file(handbook: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    code = _cli().main(["-i", str(handbook), "-d", "Regulations", "-o", str(out), "-q"])
    assert code == 0
    document = (out / "bylaws.md").read_text(encoding="utf-8")
    assert "domain: regulations" in document


def test_cli_page_range(tmp_path: Path) -> None:
    pages = [[(72, 700, f"Page {n} content text.")] for n in range(1, 4)]
    pdf_path = tmp_path / "range_test.pdf"
    pdf_path.write_bytes(build_pdf(pages))
    out = tmp_path / "out"
    code = _cli().main(
        [
            "-i",
            str(pdf_path),
            "-o",
            str(out),
            "--start-page",
            "2",
            "--end-page",
            "2",
            "-q",
        ]
    )
    assert code == 0
    content = (out / "range_test.md").read_text(encoding="utf-8")
    assert "total_pages: 3" in content
    assert "total_pages_extracted: 1" in content
    assert "Page 2 content text." in content
    assert "Page 1 content text." not in content


def test_cli_batch_with_failures_returns_1(handbook: Path, tmp_path: Path) -> None:
    (handbook.parent / "broken.pdf").write_bytes(b"garbage")
    (handbook.parent / "notes.txt").write_text("ignored")
    out = tmp_path / "out"
    code = _cli().main(["-i", str(handbook.parent), "-o", str(out), "-q"])
    assert code == 1
    assert sorted(p.name for p in out.glob("*.md")) == ["bylaws.md"]


def test_cli_recursive_mirrors_structure(handbook: Path, tmp_path: Path) -> None:
    nested = handbook.parent / "advising" / "cs"
    nested.mkdir(parents=True)
    (nested / "bylaws.pdf").write_bytes(handbook.read_bytes())
    out = tmp_path / "out"
    code = _cli().main(["-i", str(handbook.parent), "-o", str(out), "-r", "-q"])
    assert code == 0
    assert (out / "bylaws.md").exists()
    assert (out / "advising" / "cs" / "bylaws.md").exists()


@pytest.mark.parametrize(
    "argv_tail",
    [["-i", "does/not/exist.pdf"], ["-i", "{empty_dir}"], ["-i", "{txt_file}"]],
)
def test_cli_usage_errors_return_2(tmp_path: Path, argv_tail: list[str]) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    txt_file = tmp_path / "notes.txt"
    txt_file.write_text("x")
    argv = [a.format(empty_dir=empty_dir, txt_file=txt_file) for a in argv_tail] + [
        "-o",
        str(tmp_path / "out"),
        "-q",
    ]
    assert _cli().main(argv) == 2


def test_cli_rejects_bad_arguments() -> None:
    with pytest.raises(SystemExit) as exc:
        _cli().main(["-i", "x.pdf", "--header-margin", "-5"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit):
        _cli().main(["-i", "x.pdf", "-d", "bad domain!"])
    with pytest.raises(SystemExit):
        _cli().main(["-i", "x.pdf", "--start-page", "0"])
