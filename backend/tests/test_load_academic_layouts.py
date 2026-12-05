"""Loader regressions taken from cs_new_bylaws_25.md (layouts the first version mis-read).

OVERVIEW
--------
Each test is a shortened copy of a real table that once broke the loader. Rows
keep the table's real column layout, so the parser is checked against the shapes
that actually occur, not only clean ones. Pure tests, no database.

LAYOUTS COVERED
---------------
    section headers            "University General Education Requirements (21
                               credit hours)" is not a requirement, and a combined
                               "Social Science - Compulsory 3 credits" label splits
    extra empty column         credits are not shifted by a blank cell
    training table             code in the second cell, workload and weeks columns
                               before the credit column
    page-break continuation    unlabeled rows continue the previous requirement
    track inside one table     tracks recorded per requirement, shared tables
                               copied into every track
    study plans                load nothing and do not swallow the next
                               requirement table
    split rows                 a row cut by a page break (MATH 202, CSC 454) is
                               rejoined by ``merge_split_rows``, keeping its title
                               and prerequisite. Headers, labels, full rows, and
                               rows outside the ``--pages`` filter are never merged
    table names                single header cells ("Course Title") are not titles,
                               each track group is named after its own track
                               title, and a title containing a header word is kept
                               when it matches the track map
"""

from __future__ import annotations

from decimal import Decimal

from app.ingestion.load_academic_plan import (
    merge_split_rows,
    parse_plan_markdown,
    plans_by_track,
)


def md(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def page(n: int) -> str:
    return f"\n<!-- Page {n} -->\n\n"


def parse(text: str, **kw):
    return parse_plan_markdown(text, source_file="cs.md", **kw)


def reqs_of(plan):
    return [r for t in plan.tables for r in t.reqs]


def msgs(plan, level):
    return [i.message for i in plan.issues if i.level == level]


def test_section_headers_are_not_requirements_and_compulsory_label_is_split():
    plan = parse(
        page(24)
        + md(
            "| University General Education Requirements (21 credit hours) |  |  |  |  |  |  |",
            "| English - 6 credit hours |  |  |  |  |  |  |",
            "| Course | Course Title | Contact Hours |  |  | Credit | Prerequisite |",
            "| Code |  | Lecture | Tutorial | Lab | Hours |  |",
            "| ENGL 201 | Scientific Writing | 3 | 0 | 0 | 3 | ENGL 003 English II |",
            "| ENGL 202 | Communication Skills | 3 | 0 | 0 | 3 | ENGL 201 Scientific Writing |",
            "| Humanities and Social Sciences (15 credit hours) |  |  |  |  |  |  |",
            "| Humanities \u2013 select 6 credit hours |  |  |  |  |  |  |",
            "| HUMA 103 | Selected Topics | 3 | 0 | 0 | 3 | High School certificate or equivalent |",
            "| HUMA 111 | Logic | 3 | 0 | 0 | 3 | High School certificate or equivalent |",
            "| Social Science \u2013 Compulsory 3 credits |  |  |  |  |  |  |",
            "| SSCI 301 | Project Management | 2 | 2 | 0 | 3 | Junior Standing |",
        )
    )
    assert [(r.rule, r.credits) for r in reqs_of(plan)] == [
        ("all_of", Decimal(6)),
        ("choose_credits", Decimal(6)),
        ("all_of", Decimal(3)),
    ]
    assert reqs_of(plan)[2].courses == ["SSCI 301"]
    assert not any("header says" in m for m in msgs(plan, "review"))


def test_extra_empty_column_does_not_shift_credits():
    plan = parse(
        page(38)
        + md(
            "| English - 6 credit hours |  |  |  |  |  |  |  |",
            "| ENGL 001 | Intensive English | 0 | 10 | 0 | 0 |  | According to Univ. regulations |",
            "| ENGL 201 | Scientific Writing | 3 | 3 | 0 | 3 |  | ENGL 003 English II |",
            "| Humanities \u2013 select 3 credit hours |  |  |  |  |  |  |  |",
            "| HUMA 103 | Selected Topics | 3 | 0 | 0 |  | 3 | High School certificate or equivalent |",
        )
    )
    english, humanities = reqs_of(plan)
    assert english.credit_of == {"ENGL 001": Decimal(0), "ENGL 201": Decimal(3)}
    assert humanities.credit_of == {"HUMA 103": Decimal(3)}
    assert not msgs(plan, "error")


def test_training_table_with_offset_code_and_workload_columns():
    plan = parse(
        page(28)
        + md(
            "| Industrial/Research Training and Graduation Project (10 credit hours) |  |  |  |  |  |  |  |",
            "| Course |  |  |  | Student | Number of | Credit |  |",
            "|  |  |  | Course Title |  |  |  | Prerequisite |",
            "| Code |  |  |  | Workload | Weeks | Hours |  |",
            "|  | CSC 291 |  | Industrial/Research Training I |  | 4 | 3 | Sophomore Standing |",
            "|  | CSC 493 |  | Senior Project I | 3 |  | 3 | Completing 87 Credit Hours or more. |",
        )
    )
    (req,) = reqs_of(plan)
    assert req.credit_of == {"CSC 291": Decimal(3), "CSC 493": Decimal(3)}
    assert plan.prereqs["CSC 291"].parsed.min_standing == "Sophomore"
    assert plan.prereqs["CSC 493"].parsed.min_credits == 87
    assert not msgs(plan, "warning")


def test_rows_after_a_page_break_continue_the_same_requirement():
    plan = parse(
        page(59)
        + md(
            "| Compulsory: 9 credit hours |  |  |  |  |  |  |",
            "| CSEC 211 | Introduction to Cybersecurity | 2 | 0 | 2 | 3 | None |",
            "| CSEC 311 | Introduction to Cryptography | 2 | 0 | 2 | 3 | CSEC 211 Introduction to Cybersecurity |",
        )
        + page(60)
        + md(
            "| CSEC 341 | Network Security | 2 | 0 | 2 | 3 | CSEC 211 Introduction to Cybersecurity |",
        )
    )
    (req,) = reqs_of(plan)
    assert req.courses == [
        "CSEC 211",
        "CSEC 311",
        "CSEC 341",
    ] and req.credits == Decimal(9)
    assert not any("header says" in m for m in msgs(plan, "review"))


def test_track_is_recorded_per_requirement_inside_one_table():
    plan = parse(
        page(26)
        + md(
            "| Compulsory: 3 credit hours |  |  |  |  |  |  |",
            "| CSC 101 | Intro | 2 | 0 | 2 | 3 | None |",
            "| Data Engineering Track |  |  |  |  |  |  |",
            "| Compulsory: 3 credit hours |  |  |  |  |  |  |",
            "| CSC 327 | Data Warehouses | 2 | 0 | 2 | 3 | CSC 221 Database Systems |",
            "| Quantum Computing Track |  |  |  |  |  |  |",
            "| Compulsory: 3 credit hours |  |  |  |  |  |  |",
            "| CSC 361 | Quantum Computing | 2 | 0 | 2 | 3 | CSC 212 Computer Architecture |",
        )
    )
    by_track = {
        t: {c for r in rs for c in r.courses}
        for t, rs in plans_by_track(plan, "general").items()
    }
    assert by_track == {
        "data_engineering": {"CSC 101", "CSC 327"},
        "quantum_computing": {"CSC 101", "CSC 361"},
    }


def test_study_plan_tables_load_nothing_and_do_not_swallow_the_next_requirement():
    plan = parse(
        page(33)
        + md(
            "| SUGGESTED STUDY PLAN for CS Program |  |  |  |  |  |  |  |",
            "| First Year |  |  |  |  |  |  |  |",
            "| Semester 1 |  |  |  | Semester 2 |  |  |  |",
            "| MATH 121 | Calculus I | 3 | High School certificate (Math) or equivalent | MATH 122 | Calculus II | 3 | MATH 121 Calculus I |",
            "| HUMA 1xx/2xx | HUMA - elective 1 | 3 | None |  |  |  |  |",
        )
        + page(34)
        + md(
            "| Second Year |  |  |  |  |  |  |  |",
            "| AIS 201 | Introduction to AI | 3 | CSC 204 Data Structures, MATH 202 Probability | CSC 212 | Computer Architecture | 3 | CSC 211 Logic Design |",
        )
        + page(38)
        + md(
            "| University General Education Requirements (21 credit hours) |  |  |  |  |  |  |",
            "| English - 6 credit hours |  |  |  |  |  |  |",
            "| ENGL 201 | Scientific Writing | 3 | 0 | 0 | 3 | ENGL 003 English II |",
            "| ENGL 202 | Communication Skills | 3 | 0 | 0 | 3 | ENGL 201 Scientific Writing |",
        )
    )
    assert plan.plan_tables_skipped == 2
    assert set(plan.courses) == {"ENGL 201", "ENGL 202"}
    assert [r.name for r in reqs_of(plan)] == ["English"]


def test_row_split_at_page_break_is_rejoined_math_202():
    plan = parse(
        page(24)
        + md(
            "| Mathematics - 15 credit hours |  |  |  |  |  |  |",
            "| MATH 121 | Calculus I | 2 | 2 | 0 | 3 | MATH 120 Pre-calculus Mathematics |",
            "| MATH 113 | Discrete Mathematics | 2 | 2 | 0 | 3 | None |",
            "| MATH | Probability and Statistics | 2 | 2 | 0 | 3 | MATH 121 Calculus I and Analytical |",
        )
        + page(25)
        + md(
            "| 202 |  |  |  |  |  | Geometry |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            "| MATH 223 | Differential Equations | 2 | 2 | 0 | 3 | MATH 122 Calculus II |",
            "| MATH 321 | Linear Algebra | 2 | 2 | 0 | 3 | MATH 121 Calculus I |",
        )
    )
    (req,) = reqs_of(plan)
    assert req.courses == ["MATH 121", "MATH 113", "MATH 202", "MATH 223", "MATH 321"]
    assert req.credits == Decimal(15)
    assert plan.courses["MATH 202"].title == "Probability and Statistics"
    assert plan.prereqs["MATH 202"].parsed.group_codes() == [["MATH 121"]]
    assert plan.split_rows_merged == 1
    assert not any("header says" in m for m in msgs(plan, "review"))


def test_split_row_keeps_select_pool_together_csc_454():
    plan = parse(
        page(26)
        + md(
            "| Select 9 credit hours |  |  |  |  |  |  |",
            "| CSC 454 | Human Computer | 2 | 0 | 2 | 3 | CSC 352 Computer Graphics and |",
        )
        + page(27)
        + md(
            "|  | Interaction |  |  |  |  | Visualization |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            "| CSC 455 | Mixed and Augmented Reality | 2 | 0 | 2 | 3 | CSC 352 Computer Graphics and Visualization |",
            "| CSC 456 | Multimedia Systems | 2 | 0 | 2 | 3 | None |",
            "| CSC 457 | Game Design | 2 | 0 | 2 | 3 | None |",
        )
    )
    (req,) = reqs_of(plan)  # no stray unlabeled all_of
    assert (req.rule, req.credits, len(req.courses)) == (
        "choose_credits",
        Decimal(9),
        4,
    )
    assert plan.courses["CSC 454"].title == "Human Computer Interaction"
    assert plan.prereqs["CSC 454"].parsed.group_codes() == [["CSC 352"]]


def test_merge_ignores_headers_labels_and_full_rows_after_a_page_break():
    row = "| CSC 101 | Intro | 2 | 0 | 2 | 3 | None |"
    for first in (
        "| Course | Course Title | Contact Hours |  |  | Credit | Prerequisite |",  # header
        "| Compulsory: 9 credit hours |  |  |  |  |  |  |",  # label
        "| CSC 102 | Next | 2 | 0 | 2 | 3 | CSC 101 Intro |",  # full row
    ):
        src = [
            row,
            "",
            "<!-- Page 2 -->",
            "",
            first,
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        out, merged = merge_split_rows(src)
        assert out == src and merged == []


def test_merge_needs_a_page_break():
    src = [
        "| CSC 101 | Intro | 2 | 0 | 2 | 3 | None |",
        "|  | Interaction |  |  |  |  | Visualization |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    assert merge_split_rows(src) == (src, [])


def test_merge_respects_the_page_filter():
    src = [
        "<!-- Page 1 -->",
        "| CSC 101 | Intro | 2 | 0 | 2 | 3 | CSC 100 Basics and |",
        "",
        "<!-- Page 2 -->",
        "",
        "|  | Interaction |  |  |  |  | Visualization |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    assert len(merge_split_rows(src, {1, 2})[1]) == 1
    assert merge_split_rows(src, {2}) == (src, [])  # previous row is outside the range
    assert merge_split_rows(src, {1}) == (src, [])  # fragment is outside the range
    assert len(merge_split_rows(src)[1]) == 1


def test_parse_does_not_merge_outside_the_pages_filter():
    text = (
        page(23)
        + md(
            "| Summary | A | 1 | 2 | 3 | 4 | text and |",
        )
        + page(24)
        + md(
            "|  | more |  |  |  |  | words |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            "| CSC 101 | Intro | 2 | 0 | 2 | 3 | None |",
        )
    )
    assert parse(text, pages={24}).split_rows_merged == 0
    assert parse(text, pages={23, 24}).split_rows_merged == 1


def test_single_header_cells_are_not_titles_or_table_names():
    plan = parse(
        page(24)
        + md(
            "| Basic Sciences |  |  |  |  |  |  |",
            "| Physics - 4 credit hours |  |  |  |  |  |  |",
            "| Course |  | Contact Hours |  |  | Credit | Prerequisite |",
            "|  | Course Title |  |  |  |  |  |",
            "| Code |  | Lecture | Tutorial | Lab | Hours |  |",
            "| PHYS 101 | Physics I | 2 | 2 | 2 | 4 | None |",
        )
    )
    (table,) = plan.tables
    assert table.name == "Basic Sciences"
    assert not any("Course Title" in i.where for i in plan.issues)


def test_each_track_group_is_named_after_its_own_track_title():
    plan = parse(
        page(26)
        + md(
            "| Basic Computing |  |  |  |  |  |  |",
            "| Compulsory: 3 credit hours |  |  |  |  |  |  |",
            "| CSC 101 | Intro | 2 | 0 | 2 | 3 | None |",
            "| Data Engineering Track |  |  |  |  |  |  |",
            "| Compulsory: 3 credit hours |  |  |  |  |  |  |",
            "| CSC 327 | Data Warehouses | 2 | 0 | 2 | 3 | CSC 101 Intro |",
            "| Quantum Computing Track |  |  |  |  |  |  |",
            "| Compulsory: 3 credit hours |  |  |  |  |  |  |",
            "| CSC 361 | Quantum Computing | 2 | 0 | 2 | 3 | CSC 101 Intro |",
        )
    )
    assert [(t.track, t.name) for t in plan.tables] == [
        (None, "Basic Computing"),
        ("data_engineering", "Data Engineering Track"),
        ("quantum_computing", "Quantum Computing Track"),
    ]


def test_title_with_a_header_word_is_kept_when_it_is_a_track():
    plan = parse(
        page(26)
        + md(
            "| Lab Track |  |  |  |  |  |  |",
            "| Compulsory: 3 credit hours |  |  |  |  |  |  |",
            "| CSC 101 | Intro | 2 | 0 | 2 | 3 | None |",
        ),
        track_map=[(r"lab\s+track", "lab")],
    )
    assert [(t.track, t.name) for t in plan.tables] == [("lab", "Lab Track")]
