"""Tests for ``document_parser.parse_student_records`` (enrollment workbooks).

Builds tiny real .xlsx files with ``tests/xlsx_factory.py`` and checks:

    happy path        typed rows, counts, sha256, primary rows, distinct students
    header scan       title rows above the header, error row numbers, no header,
                      missing required columns, extra columns, column order
    cell types        numeric ids and years, case-insensitive terms and grades
    row validation    each rejected row is skipped with a precise reason and never
                      stops the rest of the sheet
    sheets            default sheet name, first-sheet fallback, explicit name, unknown
    file errors       not a workbook, missing file
    known limit       section cells that Excel stored as numbers lose leading zeros
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.services.document_parser import (
    CorruptedDocumentError,
    DocumentParserError,
    StudentRecordError,
    _parse_student_row,
    parse_student_records,
)
from tests.xlsx_factory import HEADER, build_workbook, record


def parse(tmp_path: Path, rows, **kw):
    sheet_name = kw.pop("sheet_name", None)
    path = build_workbook(tmp_path / "records.xlsx", rows, **kw)
    return parse_student_records(path, sheet_name=sheet_name)


def _row(**overrides):
    data = record(**overrides)
    return [data[name] for name in HEADER]


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #
def test_valid_rows_are_typed(tmp_path):
    result = parse(tmp_path, [record(), record(student_id=1002, grade="F")])
    assert (result.total_rows, result.valid_rows, result.skipped_rows) == (2, 2, 0)
    first = result.rows[0]
    assert first.student_id == 1001 and isinstance(first.student_id, int)
    assert first.academic_year == 2023 and isinstance(first.academic_year, int)
    assert (first.term, first.curriculum, first.department) == ("FALL", "CS25", "CS")
    assert (first.course_id, first.course_sub_type, first.course_section) == (
        "CSC 205",
        "LECT",
        "01",
    )
    assert first.credits == 3.0 and isinstance(first.credits, float)
    assert first.grade == "B+"
    assert result.sheet_name == "ActiveStudentsAllProg"


def test_sha256_matches_the_file_bytes(tmp_path):
    path = build_workbook(tmp_path / "r.xlsx", [record()])
    assert (
        parse_student_records(path).sha256
        == hashlib.sha256(path.read_bytes()).hexdigest()
    )


def test_primary_rows_and_distinct_students(tmp_path):
    result = parse(
        tmp_path,
        [
            record(course_sub_type="LECT"),
            record(course_sub_type="LAB", credits=0, grade=None),
            record(course_sub_type="TUT", credits=0, grade=None),
            record(student_id=1002, course_sub_type="PRAC"),
            record(student_id=1002, course_sub_type="PROJ"),
        ],
    )
    assert result.valid_rows == 5
    assert result.distinct_students == 2
    assert [r.course_sub_type for r in result.primary_rows] == ["LECT", "PRAC", "PROJ"]


def test_a_sheet_with_only_a_header_gives_no_rows(tmp_path):
    result = parse(tmp_path, [])
    assert (result.total_rows, result.valid_rows) == (0, 0) and result.rows == []


# --------------------------------------------------------------------------- #
# Header handling
# --------------------------------------------------------------------------- #
def test_header_is_found_below_title_rows_and_error_rows_use_sheet_numbers(tmp_path):
    result = parse(
        tmp_path,
        [record(), record(grade="Z")],
        title_rows=[["Active students report"], ["Generated 2026-01-02"]],
    )
    assert result.valid_rows == 1
    # title, title, header, good row, bad row -> the bad row is row 5 of the sheet
    assert [idx for idx, _ in result.row_errors] == [5]


def test_columns_may_be_in_any_order_and_extra_columns_are_ignored(tmp_path):
    header = ["Notes"] + list(reversed(HEADER))
    result = parse(tmp_path, [dict(record(), Notes="x")], header=header)
    assert result.valid_rows == 1
    assert result.rows[0].course_id == "CSC 205" and result.rows[0].grade == "B+"


def test_missing_header_raises(tmp_path):
    path = build_workbook(
        tmp_path / "r.xlsx", [["a", "b"], ["c", "d"]], header=["Name", "Value"]
    )
    with pytest.raises(StudentRecordError, match="header row not found"):
        parse_student_records(path)


def test_header_beyond_the_scan_window_is_not_found(tmp_path):
    path = build_workbook(tmp_path / "r.xlsx", [record()], title_rows=[["filler"]] * 25)
    with pytest.raises(StudentRecordError, match="header row not found"):
        parse_student_records(path)


@pytest.mark.parametrize("missing", ["Grade", "Course Section", "Credits", "Term"])
def test_missing_required_column_raises_and_names_it(tmp_path, missing):
    header = [h for h in HEADER if h != missing]
    path = build_workbook(tmp_path / "r.xlsx", [record()], header=header)
    with pytest.raises(StudentRecordError, match="missing required columns") as info:
        parse_student_records(path)
    assert missing in str(info.value)


# --------------------------------------------------------------------------- #
# Cell types and normalisation
# --------------------------------------------------------------------------- #
def test_numeric_and_text_cells_are_accepted(tmp_path):
    result = parse(
        tmp_path,
        [record(student_id=1001.0, year="2023", credits="3", course_section=" 02 ")],
    )
    row = result.rows[0]
    assert (row.student_id, row.academic_year, row.credits) == (1001, 2023, 3.0)
    assert row.course_section == "02"


def test_term_sub_type_and_grade_are_uppercased(tmp_path):
    result = parse(tmp_path, [record(term="sprg", course_sub_type="lect", grade="a+")])
    row = result.rows[0]
    assert (row.term, row.course_sub_type, row.grade) == ("SPRG", "LECT", "A+")


@pytest.mark.parametrize("empty", [None, "", "   "])
def test_empty_grade_means_in_progress(tmp_path, empty):
    assert parse(tmp_path, [record(grade=empty)]).rows[0].grade is None


def test_missing_credits_cell_reads_as_zero(tmp_path):
    assert parse(tmp_path, [record(credits=None)]).rows[0].credits == 0.0


@pytest.mark.parametrize(
    "grade",
    [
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
    ],
)
def test_every_documented_grade_is_accepted(tmp_path, grade):
    assert parse(tmp_path, [record(grade=grade)]).rows[0].grade == grade


def test_text_cells_are_stripped(tmp_path):
    row = parse(
        tmp_path,
        [record(curriculum=" CS25 ", department=" CS ", course_id=" CSC 205 ")],
    ).rows[0]
    assert (row.curriculum, row.department, row.course_id) == ("CS25", "CS", "CSC 205")


# --------------------------------------------------------------------------- #
# Row validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "bad, reason",
    [
        (dict(student_id=None), "empty Student ID"),
        (dict(student_id="abc"), "invalid Student ID"),
        (dict(year="twenty"), "invalid Year"),
        (dict(year=None), "invalid Year"),
        (dict(term="WINTER"), "invalid Term"),
        (dict(term=None), "invalid Term"),
        (dict(course_id=None), "empty Course ID"),
        (dict(course_id="  "), "empty Course ID"),
        (dict(course_id="CSC 3xx"), "invalid Course ID"),
        (dict(course_id="not a course"), "invalid Course ID"),
        (dict(credits=-3), "invalid Credits"),
        (dict(course_sub_type="SEMINAR"), "invalid Course Sub Type"),
        (dict(course_sub_type=None), "invalid Course Sub Type"),
        (dict(course_section=None), "empty Course Section"),
        (dict(credits="three"), "invalid Credits"),
        (dict(grade="Z"), "invalid Grade"),
        (dict(grade="A++"), "invalid Grade"),
    ],
)
def test_bad_rows_are_skipped_with_a_reason(tmp_path, bad, reason):
    result = parse(tmp_path, [record(), record(**bad), record(student_id=1003)])
    assert (result.total_rows, result.valid_rows, result.skipped_rows) == (3, 2, 1)
    assert [r.student_id for r in result.rows] == [1001, 1003]  # the sheet continues
    ((row_number, message),) = result.row_errors
    assert row_number == 3  # header is row 1, the bad row is the second data row
    assert reason in message


def test_nan_credits_are_rejected():
    header_map = {name: i for i, name in enumerate(HEADER)}
    with pytest.raises(ValueError, match="invalid Credits"):
        _parse_student_row(_row(credits=float("nan")), header_map)


def test_large_student_id_keeps_full_precision():
    header_map = {name: i for i, name in enumerate(HEADER)}
    large = 2**53 + 1
    row = _parse_student_row(_row(student_id=large), header_map)
    assert row.student_id == large


def test_blank_rows_are_ignored_and_not_counted(tmp_path):
    result = parse(tmp_path, [record(), [], ["", "  "], record(student_id=1002)])
    assert (result.total_rows, result.valid_rows, result.skipped_rows) == (2, 2, 0)


def test_all_rows_bad_gives_an_empty_result_not_an_error(tmp_path):
    result = parse(tmp_path, [record(grade="Z"), record(term="X")])
    assert (result.valid_rows, result.skipped_rows) == (0, 2)
    assert result.rows == [] and len(result.row_errors) == 2


def test_short_rows_do_not_crash(tmp_path):
    result = parse(tmp_path, [[1001, 2023, "FALL"]])  # fewer cells than the header
    assert result.skipped_rows == 1
    assert "empty Course ID" in result.row_errors[0][1]


# --------------------------------------------------------------------------- #
# Sheets
# --------------------------------------------------------------------------- #
def test_prefers_the_named_default_sheet_over_the_first(tmp_path):
    result = parse(tmp_path, [record()], extra_sheets=["Summary"])
    assert result.sheet_name == "ActiveStudentsAllProg" and result.valid_rows == 1


def test_falls_back_to_the_first_sheet_when_the_default_is_absent(tmp_path):
    result = parse(tmp_path, [record()], sheet="Students")
    assert result.sheet_name == "Students" and result.valid_rows == 1


def test_explicit_sheet_name_wins(tmp_path):
    path = build_workbook(
        tmp_path / "r.xlsx", [record()], sheet="Other", extra_sheets=["First"]
    )
    assert parse_student_records(path, sheet_name="Other").sheet_name == "Other"


def test_unknown_sheet_raises_and_lists_the_available_ones(tmp_path):
    path = build_workbook(tmp_path / "r.xlsx", [record()], sheet="Students")
    with pytest.raises(StudentRecordError, match="not found") as info:
        parse_student_records(path, sheet_name="Nope")
    assert "Students" in str(info.value)


# --------------------------------------------------------------------------- #
# File errors
# --------------------------------------------------------------------------- #
def test_a_file_that_is_not_a_workbook_is_corrupted(tmp_path):
    bad = tmp_path / "bad.xlsx"
    bad.write_text("this is not a workbook", encoding="utf-8")
    with pytest.raises(CorruptedDocumentError, match="cannot open workbook"):
        parse_student_records(bad)


def test_missing_file_is_corrupted(tmp_path):
    with pytest.raises(CorruptedDocumentError, match="cannot read workbook"):
        parse_student_records(tmp_path / "nope.xlsx")


def test_record_errors_are_parser_errors():
    assert issubclass(StudentRecordError, DocumentParserError)


# --------------------------------------------------------------------------- #
# Known limit
# --------------------------------------------------------------------------- #
def test_text_sections_keep_their_leading_zero(tmp_path):
    assert parse(tmp_path, [record(course_section="06")]).rows[0].course_section == "06"


def test_numeric_section_cells_lose_the_leading_zero(tmp_path):
    """Known limit: Excel stored 06 as the number 6, so the zero is gone.

    The dry-run report of load_student_records lists the distinct sections so a mix
    of '6' and '06' is visible before loading.
    """
    assert parse(tmp_path, [record(course_section=6)]).rows[0].course_section == "6"


def test_float_section_cell_is_normalized(tmp_path):
    assert (
        parse(tmp_path, [record(course_section=6.0)]).rows[0].course_section == "6"
    )


# --------------------------------------------------------------------------- #
# Header aliases
# --------------------------------------------------------------------------- #
def test_header_aliases_are_canonicalized(tmp_path):
    header = [
        "Student Id",
        "Year",
        "Term",
        "Curriculum",
        "Department",
        "Course Code",
        "Course Sub Type",
        "Course Section",
        "Credits",
        "Grade",
    ]
    row = [1001, 2023, "FALL", "CS25", "CS", "CSC 205", "LECT", 6.0, 3.0, "B+"]
    result = parse(tmp_path, [row], header=header)
    assert result.valid_rows == 1
    parsed = result.rows[0]
    assert parsed.student_id == 1001
    assert parsed.course_id == "CSC 205"
    assert parsed.course_section == "6"
