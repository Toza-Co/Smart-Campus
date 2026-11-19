"""Unit tests for the prerequisite cell parser (pure, no database).

OVERVIEW
--------
Checks ``app.services.prereq_parser.parse_prerequisites`` on cells copied
verbatim from cs_new_bylaws_25.md, plus the two helpers ``normalize_code`` and
``is_placeholder_code``.

WHAT IS COVERED
---------------
    AND shapes        comma, "and", dash after the code, en dash, no space in
                      "CSC103". Course titles that contain "and" must not create
                      extra pieces
    implicit AND      two codes with no delimiter, flagged ``implicit-and``
    OR                one group with several edges, no notes
    mixed AND/OR      distributed into CNF and flagged ``mixed-and-or``
    or concurrent     becomes a corequisite edge and never acts as an OR
                      connector
    conditions        class standing, credit-hour minimum, standing next to a
                      course code
    non-course cells  "High School certificate or equivalent" keeps the whole
                      text and no groups, "MATH 120 or High School ..." splits
                      into a group plus ``non_course_alternative``
    empty cells       None, blank, "None", dashes, "N/A" give an empty result
    placeholders      "CSC 3xx" is flagged, ``is_placeholder_code`` accepts slot
                      codes and rejects real ones
"""

from __future__ import annotations

import pytest

from app.services.prereq_parser import (
    is_placeholder_code,
    normalize_code,
    parse_prerequisites,
)


@pytest.mark.parametrize(
    "cell, expected",
    [
        ("CSC 103 Fundamentals of Computing II", [["CSC 103"]]),
        (
            "CSC 204 Data Structures and Algorithms, MATH 202 Probability and Statistics",
            [["CSC 204"], ["MATH 202"]],
        ),
        (
            "CSC 221 Database Systems and CSC 331 Introduction to Data Science",
            [["CSC 221"], ["CSC 331"]],
        ),
        # "and" inside both titles must not create extra pieces
        (
            "CSC 101 Introduction to Computational Thinking and Problem Solving and "
            "CSC 204 Data Structures and Algorithms",
            [["CSC 101"], ["CSC 204"]],
        ),
        ("MATH 121 - Calculus I and Analytical Geometry", [["MATH 121"]]),
        ("AIS 201 - Introduction to Artificial Intelligence", [["AIS 201"]]),
        ("AIS 201 \u2013 Introduction to Artificial Intelligence", [["AIS 201"]]),
        (
            "CSC 221 Database systems, CSC 341 Introduction to Computer Networks",
            [["CSC 221"], ["CSC 341"]],
        ),
        ("CSC103", [["CSC 103"]]),
        (
            "MATH 113 Discrete Mathematics and CSC 231 Analysis and Design of Algorithms",
            [["MATH 113"], ["CSC 231"]],
        ),
    ],
)
def test_and_shapes(cell, expected):
    assert parse_prerequisites(cell).group_codes() == expected


def test_whitespace_only_separator_is_implicit_and():
    p = parse_prerequisites("AIS 301 Machine Learning MATH 321 Linear Algebra")
    assert p.group_codes() == [["AIS 301"], ["MATH 321"]]
    assert "implicit-and" in p.notes


def test_or_builds_one_group():
    p = parse_prerequisites(
        "CSC 212 Computer Architecture or BMD 241 Logic Design and Computer Architecture"
    )
    assert p.group_codes() == [["CSC 212", "BMD 241"]]
    assert p.notes == ()


def test_mixed_and_or_is_distributed_and_flagged():
    p = parse_prerequisites("CSC 101 Intro and CSC 102 Data or CSC 103 Basics")
    assert p.group_codes() == [["CSC 101", "CSC 103"], ["CSC 102", "CSC 103"]]
    assert "mixed-and-or" in p.notes


@pytest.mark.parametrize(
    "cell, code",
    [
        ("CSC 231 Analysis and Design of Algorithms or concurrent", "CSC 231"),
        ("BMD 101 Biology and Genetics or concurrent", "BMD 101"),
    ],
)
def test_or_concurrent_becomes_corequisite_edge(cell, code):
    p = parse_prerequisites(cell)
    assert p.group_codes() == [[code]]
    assert p.groups[0][0].type == "corequisite"
    assert "or-concurrent" in p.notes


def test_concurrent_does_not_act_as_or_connector():
    p = parse_prerequisites("CSC 231 Algorithms or concurrent, MATH 202 Statistics")
    assert p.group_codes() == [["CSC 231"], ["MATH 202"]]
    assert [g[0].type for g in p.groups] == ["corequisite", "prerequisite"]


@pytest.mark.parametrize(
    "cell, standing",
    [
        ("Junior Standing", "Junior"),
        ("Junior Level", "Junior"),
        ("Senior Standing", "Senior"),
    ],
)
def test_standing(cell, standing):
    p = parse_prerequisites(cell)
    assert p.groups == () and p.min_standing == standing and p.non_course_text is None


def test_credit_threshold():
    p = parse_prerequisites("Completing 87 Credit Hours or more.")
    assert p.groups == () and p.min_credits == 87 and p.non_course_text is None


def test_standing_alongside_course():
    p = parse_prerequisites(
        "CSC 204 Data Structures and Algorithms and Junior Standing"
    )
    assert p.group_codes() == [["CSC 204"]] and p.min_standing == "Junior"


@pytest.mark.parametrize(
    "cell",
    ["High School certificate or equivalent", "B2, C1 level in English placement test"],
)
def test_non_course_cells_yield_no_groups(cell):
    p = parse_prerequisites(cell)
    assert p.groups == () and p.non_course_text == cell


def test_course_or_non_course_alternative():
    p = parse_prerequisites("MATH 120 or High School certificate (Math) or equivalent")
    assert p.group_codes() == [["MATH 120"]]
    assert p.non_course_alternative == "High School certificate (Math) or equivalent"
    assert "non-course-alternative" in p.notes


@pytest.mark.parametrize("cell", [None, "", "   ", "None", "---", "\u2014", "N/A"])
def test_empty_cells(cell):
    p = parse_prerequisites(cell)
    assert p.groups == () and p.non_course_text is None


def test_placeholder_cell_flagged():
    p = parse_prerequisites("CSC 3xx")
    assert p.groups == () and "placeholder" in p.notes


@pytest.mark.parametrize(
    "code, expected",
    [
        ("CSC 3xx", True),
        ("HUMA 2xx", True),
        ("CSC/AIS 4xx", True),
        ("CSC 331", False),
        ("XXXX XXX", False),
    ],
)
def test_is_placeholder_code(code, expected):
    assert is_placeholder_code(code) is expected


def test_normalize_code():
    assert normalize_code("CSC103") == "CSC 103"
    assert normalize_code("  MATH   202 ") == "MATH 202"
    assert normalize_code("MATH211I") == "MATH 211I"
    # Spelling is preserved; grouping by course identity happens at ingestion.
    assert normalize_code("CSCI205") == "CSCI 205"
