"""Unit tests for course code parsing, identity and grouping (pure, no database).

Covers the canonical ``PREFIX NNN[SUFFIX]`` format, the difference between a
code and a course identity, program suffixes (``I`` -> AI), slash-separated codes,
explicit alias pairs, placeholders/free text, and the helpers used by the
prerequisite parser and the enrollment loader.
"""

from __future__ import annotations

import pytest

from app.services.course_codes import (
    PREFIX_ALIASES,
    PROGRAM_SUFFIXES,
    CourseCode,
    build_alias_map,
    canonical_code,
    course_identity,
    normalize_course_code,
    parse_course_code,
    parse_course_codes,
    program_for_code,
    resolve_course_code,
)
from app.services.course_registry import group_course_codes, load_alias_pairs
from app.services.prereq_parser import normalize_code, parse_prerequisites


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("CSC 103", "CSC 103"),
        ("CSC103", "CSC 103"),
        ("csc103", "CSC 103"),
        ("  Csc   103  ", "CSC 103"),
        ("csc-103", "CSC 103"),
        ("CSC_103", "CSC 103"),
        ("csc.103", "CSC 103"),
        ("MATH 1234", "MATH 1234"),
        ("MATH211I", "MATH 211I"),
        ("math-211-i", "MATH 211I"),
        ("ECEN101C", "ECEN 101C"),
        ("CSCI205", "CSCI 205"),  # spelling is preserved
        ("huma001/101", "HUMA 001"),  # the first code is the stored one
    ],
)
def test_normalize_formats(raw, expected):
    assert normalize_course_code(raw) == expected


def test_prefix_alias_changes_identity_not_spelling():
    assert normalize_course_code("CSCI 205") == "CSCI 205"
    assert course_identity("CSCI 205") == "CSC 205"
    assert normalize_course_code("CSC 211") == "CSC 211"
    assert course_identity("CSC 211") == "CSC 211"
    assert normalize_course_code("CSEC 211") == "CSEC 211"
    assert course_identity("CSEC 211") == "CSEC 211"


def test_program_suffix_is_removed_from_identity():
    assert normalize_course_code("MATH211I") == "MATH 211I"
    assert course_identity("MATH 211I") == "MATH 211"
    assert program_for_code("MATH 211I") == "AI"
    assert program_for_code("MATH 211") is None


def test_other_suffixes_stay_in_the_identity():
    assert course_identity("ECEN 101C") == "ECEN 101C"
    assert program_for_code("ECEN 101C") is None


def test_slash_cells_return_every_code():
    assert [c.code for c in parse_course_codes("HUMA001/101")] == [
        "HUMA 001",
        "HUMA 101",
    ]
    assert [c.code for c in parse_course_codes("CSCI207/ECEN204")] == [
        "CSCI 207",
        "ECEN 204",
    ]
    assert parse_course_codes("HUMA001/101/301")[-1].code == "HUMA 301"


@pytest.mark.parametrize(
    "raw",
    [
        "CSC 3xx",
        "CSC/AIS 4xx",
        "XXXX XXX",
        "HUMA 2xx",
        "High School certificate",
        "",
        "None",
    ],
)
def test_placeholders_and_free_text_pass_through(raw):
    assert normalize_course_code(raw) == raw.strip()
    assert parse_course_codes(raw) == []


def test_none_becomes_empty_string():
    assert normalize_course_code(None) == ""
    assert parse_course_code(None) is None


@pytest.mark.parametrize("raw", ["CSCI205", "huma001/101", "csc 103", "MATH-211I"])
def test_idempotent(raw):
    once = normalize_course_code(raw)
    assert normalize_course_code(once) == once


def test_parse_course_code_exposes_the_parts():
    assert parse_course_code("csci205") == CourseCode("CSCI", "205")
    assert parse_course_code("MATH211I") == CourseCode("MATH", "211", "I")
    assert parse_course_code("CSC 3xx") is None


def test_canonical_code_keeps_the_given_prefix():
    assert canonical_code("csci", "205") == "CSCI 205"
    assert canonical_code("MATH", "211", "i") == "MATH 211I"


def test_constants_are_upper_case():
    assert all(k == k.upper() and v == v.upper() for k, v in PREFIX_ALIASES.items())
    assert all(k == k.upper() and v == v.upper() for k, v in PROGRAM_SUFFIXES.items())


def test_alias_map_and_resolution():
    aliases = build_alias_map([("HUMA 001", "HUMA 101")])
    assert aliases == {"HUMA 101": "HUMA 001"}
    assert resolve_course_code("huma101", aliases) == "HUMA 001"
    assert resolve_course_code("huma102", aliases) == "HUMA 102"


# --------------------------------------------------------------------------- #
# Grouping codes into courses
# --------------------------------------------------------------------------- #
def test_identity_groups_registrar_spelling_with_catalog_code():
    (group,) = group_course_codes(["CSCI205"])
    assert group.canonical_code == "CSC 205"
    assert group.codes == ("CSC 205", "CSCI 205")


def test_program_variant_is_an_alias_of_the_base_course():
    (group,) = group_course_codes(["MATH211I"])
    assert group.canonical_code == "MATH 211"
    assert group.codes == ("MATH 211", "MATH 211I")


def test_slash_cell_groups_cross_listed_codes():
    (group,) = group_course_codes(["CSCI207/ECEN204"])
    assert group.canonical_code == "CSC 207"
    assert set(group.codes) == {"CSC 207", "CSCI 207", "ECEN 204"}


def test_explicit_alias_groups_different_numbers():
    aliases = build_alias_map([("HUMA 001", "HUMA 101")])
    (group,) = group_course_codes(["HUMA101"], aliases)
    assert group.canonical_code == "HUMA 001"
    assert group.codes == ("HUMA 001", "HUMA 101")


def test_the_same_course_is_one_group():
    groups = group_course_codes(["CSC205", "csci205", "CSCI-205"])
    assert len(groups) == 1
    assert groups[0].canonical_code == "CSC 205"


def test_alias_file_is_read(tmp_path):
    path = tmp_path / "aliases.csv"
    path.write_text(
        "# comment\nprimary,alias\nHUMA 001,HUMA 101\n",
        encoding="utf-8",
    )
    assert load_alias_pairs(path) == [("HUMA 001", "HUMA 101")]


def test_english_00n_codes_are_aliases_of_10n_codes():
    aliases = build_alias_map(load_alias_pairs())

    for digit in range(10):
        old = f"ENGL {digit:03d}"
        new = f"ENGL 1{digit:02d}"
        assert aliases[old] == new

    (group,) = group_course_codes(["ENGL001"], aliases)
    assert group.canonical_code == "ENGL 101"
    assert group.codes == ("ENGL 101", "ENGL 001")


# --------------------------------------------------------------------------- #
# prereq_parser and the enrollment loader use the normalizer
# --------------------------------------------------------------------------- #
def test_normalize_code_delegates_to_the_normalizer():
    assert normalize_code("CSCI205") == "CSCI 205"
    assert normalize_code("huma001/101") == "HUMA 001"
    assert normalize_code("MATH211I") == "MATH 211I"
    assert normalize_code("  MATH   202 ") == "MATH 202"


def test_normalize_code_still_reads_a_code_followed_by_a_title():
    assert normalize_code("CSC 103 Fundamentals of Computing II") == "CSC 103"
    assert normalize_code("CSCI 204 Data Structures") == "CSCI 204"
    assert normalize_code("MATH 211I Linear Algebra") == "MATH 211I"


def test_normalize_code_returns_unknown_text_trimmed():
    assert normalize_code("  CSC 3xx ") == "CSC 3xx"


def test_prerequisite_text_keeps_source_spelling():
    p = parse_prerequisites(
        "CSCI 204 Data Structures and Algorithms, MATH 202 Probability"
    )
    assert p.group_codes() == [["CSCI 204"], ["MATH 202"]]


def test_enrollment_export_codes_are_normalized_before_loading():
    from app.ingestion.load_student_records import prepare
    from app.services.document_parser import EnrollmentRow

    def row(course_id, section="01"):
        return EnrollmentRow(
            student_id=1,
            academic_year=2023,
            term="FALL",
            curriculum="CS25",
            department="CS",
            course_id=course_id,
            course_sub_type="LECT",
            course_section=section,
            credits=3.0,
            grade="A",
        )

    p = prepare(
        [
            row("CSCI205"),
            row("csc 205", "02"),
            row("huma001/101"),
            row("math211i"),
        ]
    )
    # The transcript spelling is kept per code; CSCI 205 and CSC 205 share a
    # course but are distinct codes, so both are stored on their enrollments.
    assert p.course_codes == ["CSC 205", "CSCI 205", "HUMA 001", "MATH 211I"]
    assert "HUMA001/101" in p.course_inputs
