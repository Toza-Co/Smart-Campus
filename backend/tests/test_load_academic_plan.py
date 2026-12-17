"""Tests for the academic-tree loader (pure parsing + a recording fake pool).

OVERVIEW
--------
Checks ``app.ingestion.load_academic_plan`` without Postgres. Parsing is pure, and the
database writer runs against ``FakePool``, which records every statement so the
tests can assert on order and arguments.

Fixtures copy the table shapes found in cs_new_bylaws_25.md: a label row, then a
two-row header (``Credit`` over ``Hours``), then course rows.

FIXTURE BUILDERS
----------------
    lab, row, table, page, parse   build markdown tables and ``<!-- Page N -->``
    ENGLISH, MATH, TRAINING, CORE, CSEC   realistic tables, including zero-credit
                                   placement courses, a typo'd header total, and
                                   nested pools (Select 15 -> Pool 1 + Pool 2)
    PLAN_TABLE                     a suggested-study-plan table (must be ignored)

WHAT IS COVERED
---------------
    classify_label, parse_ranges   label grammar and page ranges
    unlabeled tables               English, Mathematics, Training: credit column
                                   found despite tutorial hours, placement gating,
                                   header total vs row sum
    compulsory and select          Select/Elective/Humanities variants,
                                   unsatisfiable pools are errors
    nested pools                   parent and children, totals count the parent only
    page-break continuations       plain-text rows, header fragments, wrapped
                                   cells, split course-code cells
    catalog pages                  --catalog-pages adds only referenced courses
    study plans                    ignored entirely, later requirement tables load
    tracks                         shared tables, --shared-pages, track map,
                                   --pages filter
    cross-requirement checks       compulsory-and-elective conflicts, prerequisites
                                   outside the plan
    prerequisite resolution        stub / skip / fail policies, cycle detection
    DB writer (FakePool)           one transaction, catalog before edges,
                                   delete before insert, placement flag, plan
                                   totals, conditions written and cleared,
                                   total override, one plan per track
    CLI                            dry run report, error exit codes, usage errors
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.ingestion.load_academic_plan import (
    check_requirements,
    classify_label,
    core_plan,
    find_cycles,
    iter_reqs,
    load_into_db,
    merge_catalog_courses,
    parse_plan_markdown,
    parse_ranges,
    plans_by_track,
    resolve_prereqs,
    run_cli,
)
from app.services.prereq_parser import PrereqRef

# --------------------------------------------------------------------------- #
# Fixture builders
# --------------------------------------------------------------------------- #
HDR = (
    "| Course | Course Title | Contact Hours |  |  | Credit | Prerequisite |\n"
    "| Code |  | Lecture | Tutorial | Lab | Hours |  |"
)
SEP = "| --- | --- | --- | --- | --- | --- | --- |"


def lab(text: str) -> str:
    return f"| {text} |  |  |  |  |  |  |"


def row(code: str, title: str, credits, prereq: str = "None") -> str:
    return f"| {code} | {title} | 2 | 2 | 0 | {credits} | {prereq} |"


def table(*labels: str, rows: list[str], header: bool = True) -> str:
    out = [lab(labels[0]), SEP] if labels else []
    out += [lab(ln) for ln in labels[1:]]
    if header:
        out.append(HDR)
    return "\n".join(out + rows) + "\n"


def page(n: int) -> str:
    return f"\n<!-- Page {n} -->\n\n"


def parse(text: str, **kw):
    return parse_plan_markdown(text, source_file="cs.md", **kw)


def issues(plan, level):
    return [i.message for i in plan.issues if i.level == level]


def reqs_of(plan):
    return [r for t in plan.tables for r in t.reqs]


ENGLISH = table(
    "English - 6 credit hours",
    rows=[
        row("ENGL 001", "Intensive English", 0, "According to Univ. regulations"),
        row("ENGL 002", "English I", 0, "According to Univ. regulations"),
        row("ENGL 003", "English II", 0, "ENGL 002 English I"),
        row("ENGL 201", "Scientific Writing", 3, "ENGL 003 English II"),
        row(
            "ENGL 202",
            "Communication and Presentation Skills",
            3,
            "ENGL 201 Scientific Writing",
        ),
    ],
)

MATH = table(
    "Mathematics - 18 credit hours",
    rows=[
        row(
            "MATH 120",
            "Pre-calculus Mathematics",
            0,
            "High School certificate (Science Section)",
        ),
        row(
            "MATH 121",
            "Calculus I and Analytical Geometry",
            3,
            "MATH 120 Pre-calculus Mathematics",
        ),
        row("MATH 122", "Calculus II", 3, "MATH 121 Calculus I"),
        row("MATH 113", "Discrete Mathematics", 3),
        row("MATH 202", "Probability and Statistics", 3, "MATH 121 Calculus I"),
        row("MATH 223", "Differential Equations", 3, "MATH 122 Calculus II"),
        row("MATH 321", "Linear Algebra", 3, "MATH 121 Calculus I"),
    ],
)

TRAINING = (
    "| Industrial/Research Training and Graduation Project (10 credit hours) |  |  |  |  |\n"
    "| --- | --- | --- | --- | --- |\n"
    "| Course Code | Course Title | Weekly Student Workload in Hours | Credit Hours | Prerequisite |\n"
    "| CSC 291 | Industrial/Research Training I | 4 | 3 | Sophomore Standing |\n"
    "| CSC 391 | Industrial/Research Training II | 4 | 3 | Junior Standing |\n"
    "| CSC 493 | Senior Project I | 6 | 3 | Completing 87 Credit Hours or more |\n"
    "| CSC 494 | Senior Project II | 6 | 3 | CSC 493 Senior Project I |\n"
)

CORE_ROWS = [
    ("CSC 101", "Intro to Computational Thinking", 3, "None"),
    ("CSC 102", "Fundamentals of Computing I", 4, "CSC 101 Intro"),
    ("CSC 103", "Fundamentals of Computing II", 4, "CSC 102 Fundamentals I"),
    ("CSC 204", "Data Structures and Algorithms", 3, "CSC 103 Fundamentals II"),
    ("CSC 211", "Computer Organization", 3, "CSC 204 Data Structures"),
    ("CSC 212", "Computer Architecture", 3, "CSC 103 Fundamentals II"),
    ("CSC 221", "Database Systems", 3, "CSC 204 Data Structures"),
    ("CSC 231", "Analysis and Design of Algorithms", 3, "CSC 204 Data Structures"),
    ("CSC 313", "Operating Systems", 3, "CSC 204 Data Structures"),
    ("CSC 321", "Software Engineering", 3, "CSC 221 Database Systems"),
    ("CSC 341", "Computer Networks", 3, "CSC 212 Computer Architecture"),
    (
        "AIS 201",
        "Introduction to Artificial Intelligence",
        3,
        "CSC 204 Data Structures",
    ),
]
CORE = table("Compulsory: 38 credit hours", rows=[row(*r) for r in CORE_ROWS])

POOL1 = [
    ("AIS 301", "Machine Learning"),
    ("AIS 331", "Data Mining"),
    ("CSC 306", "Web and Mobile"),
    ("CSC 361", "Quantum Computing"),
    ("CSC 442", "Cloud and IoT"),
]
POOL2 = [
    (f"CSEC {n}", f"Security Topic {n}")
    for n in (331, 413, 422, 311, 312, 321, 322, 411, 412, 421, 431, 432)
]
CSEC = (
    lab("Cybersecurity Program Pools")
    + "\n"
    + SEP
    + "\n"
    + lab("Select 15 credit hours")
    + "\n"
    + lab("Pool 1 – General Pool")
    + "\n"
    + lab("Select 6 credit hours")
    + "\n"
    + HDR
    + "\n"
    + "\n".join(row(c, t, 3) for c, t in POOL1)
    + "\n"
    + lab("Pool 2 – Specialization Pool")
    + "\n"
    + lab("Select 9 credit hours")
    + "\n"
    + "\n".join(row(c, t, 3) for c, t in POOL2)
    + "\n"
)


# --------------------------------------------------------------------------- #
# classify_label
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "text, kind, name, n",
    [
        ("Compulsory: 38 credit hours", "compulsory", None, 38),
        ("Select 9 credit hours", "select", None, 9),
        ("Elective: 12 credit hours", "select", None, 12),
        ("Elective - select 12 credits", "select", None, 12),
        ("Humanities – select 6 credit hours", "select", "Humanities", 6),
        ("Pool 1 – General Pool", "pool", "Pool 1 - General Pool", None),
        ("English - 6 credit hours", "titled", "English", 6),
        (
            "Industrial/Research Training and Graduation Project (10 credit hours)",
            "titled",
            "Industrial/Research Training and Graduation Project",
            10,
        ),
        ("Cybersecurity Program Pools", "title", None, None),
        ("SUGGESTED STUDY PLAN for Computer Science", "title", None, None),
    ],
)
def test_classify_label(text, kind, name, n):
    k, nm, cr = classify_label(text)
    assert (k, nm) == (kind, name)
    assert cr == (None if n is None else Decimal(n))


def test_parse_ranges():
    assert parse_ranges("24-25,28") == {24, 25, 28}
    assert parse_ranges(None) is None
    with pytest.raises(ValueError):
        parse_ranges("5-2")


# --------------------------------------------------------------------------- #
# Unlabeled tables: English / Mathematics / Training
# --------------------------------------------------------------------------- #
def test_english_two_row_header_and_credit_column():
    plan = parse(page(24) + ENGLISH)
    (req,) = reqs_of(plan)
    assert (req.rule, req.labeled, req.header_credits, req.credits) == (
        "all_of",
        False,
        Decimal(6),
        Decimal(6),
    )
    assert req.credit_of["ENGL 001"] == Decimal(
        0
    )  # tutorial hours (10) not read as credit
    assert req.credit_of["ENGL 201"] == Decimal(3)
    assert "no Compulsory/Select keyword" in " ".join(issues(plan, "review"))


def test_english_zero_credit_rows_kept_and_placement_gated():
    plan = parse(page(24) + ENGLISH)
    (req,) = reqs_of(plan)
    assert req.placement_gated == {"ENGL 001", "ENGL 002", "ENGL 003"}
    assert {"ENGL 001", "ENGL 002", "ENGL 003"} <= set(req.courses)
    assert (
        plan.prereqs["ENGL 001"].parsed.non_course_text
        == "According to Univ. regulations"
    )
    assert any("placement_gated" in m for m in issues(plan, "review"))


def test_math_sum_matches_and_math120_gated():
    plan = parse(page(24) + MATH)
    (req,) = reqs_of(plan)
    assert req.credits == Decimal(18) and req.placement_gated == {"MATH 120"}
    assert not any("header says" in m for m in issues(plan, "review"))
    assert plan.prereqs["MATH 120"].parsed.non_course_text == (
        "High School certificate (Science Section)"
    )


def test_training_header_typo_trusts_rows_and_reads_credit_column():
    plan = parse(page(28) + TRAINING)
    (req,) = reqs_of(plan)
    assert req.header_credits == Decimal(10) and req.credits == Decimal(12)
    assert req.credit_of["CSC 291"] == Decimal(3)  # not the workload column (4)
    assert any(
        "header says 10" in m and "rows add up to 12" in m
        for m in issues(plan, "review")
    )
    assert plan.prereqs["CSC 291"].parsed.min_standing == "Sophomore"
    assert plan.prereqs["CSC 493"].parsed.min_credits == 87
    assert plan.prereqs["CSC 494"].parsed.group_codes() == [["CSC 493"]]


def test_unlabeled_table_without_any_label_is_flagged():
    md = HDR + "\n" + row("CSC 101", "A", 3) + "\n"
    plan = parse(page(1) + md)
    (req,) = reqs_of(plan)
    assert req.rule == "all_of" and not req.labeled
    assert any("no Compulsory/Select label" in m for m in issues(plan, "review"))


# --------------------------------------------------------------------------- #
# Compulsory and select variants
# --------------------------------------------------------------------------- #
def test_core_table_keeps_non_csc_course_and_sums_to_header():
    plan = parse(page(25) + CORE)
    (req,) = reqs_of(plan)
    assert "AIS 201" in req.courses
    assert req.credits == Decimal(38) and req.labeled
    assert not any("header says" in m for m in issues(plan, "review"))


@pytest.mark.parametrize(
    "label, credits, name",
    [
        ("Select 9 credit hours", 9, None),
        ("Elective: 12 credit hours", 12, None),
        ("Elective - select 12 credits", 12, None),
        ("Humanities – select 6 credit hours", 6, "Humanities"),
    ],
)
def test_select_variants_become_choose_credits(label, credits, name):
    rows = [row(f"CSC {300 + i}", f"Topic {i}", 3) for i in range(credits // 3 + 2)]
    plan = parse(page(26) + table(label, rows=rows))
    (req,) = reqs_of(plan)
    assert (req.rule, req.category, req.credits) == (
        "choose_credits",
        "elective",
        Decimal(credits),
    )
    if name:
        assert req.name == name
    assert not issues(plan, "error")


def test_unsatisfiable_pool_is_an_error():
    plan = parse(
        page(26)
        + table(
            "Select 9 credit hours",
            rows=[row("CSC 301", "A", 3), row("CSC 302", "B", 3)],
        )
    )
    assert any("unsatisfiable pool" in m for m in issues(plan, "error"))


def test_select_label_with_no_courses_warns():
    plan = parse(
        page(26) + lab("Select 9 credit hours") + "\n" + SEP + "\n" + HDR + "\n"
    )
    assert plan.tables == [] or any(
        "lists no courses" in m for m in issues(plan, "warning")
    )


# --------------------------------------------------------------------------- #
# Nested pools (CSEC)
# --------------------------------------------------------------------------- #
def test_nested_pools_are_parent_and_children_not_three_requirements():
    plan = parse(page(59) + CSEC)
    (parent,) = reqs_of(plan)
    assert (parent.rule, parent.credits) == ("choose_credits", Decimal(15))
    assert [(c.name, c.credits, len(c.courses)) for c in parent.children] == [
        ("Pool 1 - General Pool", Decimal(6), 5),
        ("Pool 2 - Specialization Pool", Decimal(9), 12),
    ]
    assert len(parent.courses) == 17  # union of both pools
    assert len(list(iter_reqs([parent]))) == 3
    assert parent.name == "Cybersecurity Program Pools"
    assert not issues(plan, "error")


def test_nested_pool_total_counts_parent_only():
    plan = parse(page(59) + CSEC)
    (reqs,) = plans_by_track(plan, "general").values()
    assert sum(r.credits for r in reqs) == Decimal(15)


def test_pool_sum_mismatch_is_reviewed():
    bad = CSEC.replace("Select 15 credit hours", "Select 18 credit hours")
    plan = parse(page(59) + bad)
    assert any("pools add up to 15" in m for m in issues(plan, "review"))


# --------------------------------------------------------------------------- #
# Page-break continuations
# --------------------------------------------------------------------------- #
def test_plain_text_row_at_page_start_joins_the_open_table():
    md = (
        page(1)
        + table("Electrical and Computer Engineering - 3 credit hours", rows=[])
        + page(2)
        + "ECEN 111 Electronics and Circuits 2 1 1 3 PHYS 101 Physics I\n"
    )
    plan = parse(md)
    (req,) = reqs_of(plan)
    assert req.name == "Electrical and Computer Engineering"
    assert req.courses == ["ECEN 111"]
    assert req.credit_of["ECEN 111"] == Decimal(3)
    assert plan.courses["ECEN 111"].title == "Electronics and Circuits"
    assert plan.prereqs["ECEN 111"].parsed.group_codes() == [["PHYS 101"]]
    assert any("plain text" in m for m in issues(plan, "review"))


def test_plain_text_row_needs_a_page_start_and_an_open_table():
    md = page(1) + "ECEN 111 Electronics and Circuits 2 1 1 3 PHYS 101 Physics I\n"
    plan = parse(md)
    assert plan.courses == {}


def test_header_fragment_table_continues_the_elective_on_the_next_page():
    md = (
        page(1)
        + table(
            "Intelligence - select 6 credit hours",
            rows=[
                row("AIS 301", "Machine Learning", 3),
                row("AIS 302", "Computer Vision", 3),
            ],
        )
        + page(2)
        + "|  |  |  |  |  | Credit |  |\n"
        + SEP
        + "\n"
        + "|  |  | Lecture | Tutorial | Lab |  |  |\n"
        + row("AIS 331", "Data Mining", 3)
    )
    plan = parse(md)
    (req,) = reqs_of(plan)
    assert (req.rule, req.credits) == ("choose_credits", Decimal(6))
    assert req.courses == ["AIS 301", "AIS 302", "AIS 331"]


def test_wrapped_cell_fragment_does_not_start_a_new_table():
    md = (
        page(1)
        + table(
            "Compulsory: 9 credit hours",
            rows=[
                row("CSEC 211", "Introduction to Cybersecurity", 3),
                row(
                    "CSEC 321",
                    "Operating Systems Security",
                    3,
                    "CSEC 211 Introduction to Cybersecurity and CSC 313",
                ),
            ],
        )
        + page(2)
        + "|  |  |  |  |  |  | Operating Systems |\n"
        + SEP
        + "\n"
        + row("CSEC 341", "Network Security Fundamentals", 3)
    )
    plan = parse(md)
    (req,) = reqs_of(plan)
    assert (req.rule, req.credits) == ("all_of", Decimal(9))
    assert req.courses == ["CSEC 211", "CSEC 321", "CSEC 341"]
    assert "Operating Systems" not in req.name


def test_split_code_cells_are_rejoined_before_reading_the_row():
    md = page(1) + table(
        "Compulsory: 9 credit hours",
        rows=[
            "|  | AIS | 291 |  | Industrial/Research Training I |  | 4 | 3 | Sophomore Standing |",
            "|  | CSEC 29 | 1 | Industrial/Research Training II |  | 4 | 3 | Junior Standing |",
            "|  | CSEC 49 | 3 | Senior Project I | 3 |  | 3 | Completing 87 Credit Hours or more |",
        ],
    )
    plan = parse(md)
    assert set(plan.courses) == {"AIS 291", "CSEC 291", "CSEC 493"}
    assert plan.courses["CSEC 291"].title == "Industrial/Research Training II"
    assert plan.courses["CSEC 493"].credits == Decimal(3)


def test_single_cell_section_title_in_a_middle_column_starts_a_new_table():
    md = (
        page(1)
        + table("Compulsory: 3 credit hours", rows=[row("CSC 101", "Intro", 3)])
        + page(2)
        + "|  | University General Education Requirements (12 credit hours) |  |  |  |  |  |  |\n"
        + SEP
        + "\n"
        + HDR
        + "\n"
        + row("ENGL 201", "Scientific Writing", 3)
    )
    plan = parse(md)
    assert len(plan.tables) == 2
    assert {c for t in plan.tables for r in t.reqs for c in r.courses} == {
        "CSC 101",
        "ENGL 201",
    }


def test_curriculum_contents_summary_table_is_skipped():
    summary = (
        "| Subject Area | Number of Credits | % Percentage | NARS Tolerance |\n"
        "| --- | --- | --- | --- |\n"
        "| Humanities and Social Sciences | 15 | 11 % | 8-10 |\n"
    )
    md = (
        page(46)
        + summary
        + "\n"
        + table(
            "English - 6 credit hours",
            rows=[
                row("ENGL 201", "Scientific Writing", 3),
            ],
        )
    )
    plan = parse(md)
    assert plan.summary_tables_skipped == 1
    (req,) = reqs_of(plan)
    assert req.name == "English"
    assert req.courses == ["ENGL 201"]
    assert not issues(plan, "warning")


# --------------------------------------------------------------------------- #
# Catalog pages (cross-program prerequisites)
# --------------------------------------------------------------------------- #
def test_merge_catalog_courses_adds_only_referenced_missing_courses():
    program = parse(
        page(58)
        + table(
            "Compulsory: 3 credit hours",
            rows=[
                row(
                    "AIS 331", "Data Mining", 3, "CSC 331 Introduction to Data Science"
                ),
            ],
        )
    )
    catalog = parse(
        page(26)
        + table(
            "Compulsory: 6 credit hours",
            rows=[
                row("CSC 331", "Introduction to Data Science", 3),
                row("CSC 999", "Unrelated Course", 3),
            ],
        )
    )
    added = merge_catalog_courses(program, catalog)
    assert added == ["CSC 331"]
    assert "CSC 331" in program.courses and "CSC 999" not in program.courses
    assert resolve_prereqs(program, "stub").stubs == []
    assert any("catalog pages only" in m for m in issues(program, "review"))


def test_merge_catalog_courses_leaves_unresolvable_codes_alone():
    program = parse(
        page(58)
        + table(
            "Compulsory: 3 credit hours",
            rows=[
                row(
                    "AIS 331", "Data Mining", 3, "CSC 331 Introduction to Data Science"
                ),
            ],
        )
    )
    catalog = parse(
        page(26)
        + table(
            "Compulsory: 3 credit hours",
            rows=[
                row("CSC 300", "Some Other Course", 3),
            ],
        )
    )
    assert merge_catalog_courses(program, catalog) == []
    assert resolve_prereqs(program, "stub").stubs == ["CSC 331"]


# --------------------------------------------------------------------------- #
# Study plans are not requirements
# --------------------------------------------------------------------------- #
PLAN_TABLE = (
    "| CODE | COURSE TITLE | PREREQUISITE | C.H. |\n| --- | --- | --- | --- |\n"
    "| CSC 101 | Intro to Computational Thinking | None | 3 |\n"
    "| CSC 102 | Fundamentals of Computing I | CSC 101 Intro | 4 |\n"
    "| CSC 3xx | Track Compulsory 1 | | 3 |\n"
    "| CSC/AIS 4xx | Track Technical Elective 1 | | 3 |\n"
    "| HUMA 2xx | HUMA - elective 2 | | 3 |\n"
)


def test_study_plan_table_is_ignored_entirely():
    # Suggested plans are recommendations: no requirements, no catalog rows, no prerequisites.
    md = page(33) + "SUGGESTED STUDY PLAN for Computer Science\n\n" + PLAN_TABLE
    plan = parse(md)
    assert plan.tables == [] and plan.plan_tables_skipped == 1
    assert plan.courses == {} and plan.prereqs == {}


def test_requirement_table_after_a_study_plan_is_loaded_again():
    md = (
        page(33)
        + "SUGGESTED STUDY PLAN for Computer Science\n\n"
        + PLAN_TABLE
        + page(38)
        + ENGLISH
    )
    plan = parse(md)
    (req,) = reqs_of(plan)
    assert req.credits == Decimal(6) and plan.plan_tables_skipped == 1


def test_catalog_row_from_requirement_table_wins_over_study_plan_row():
    plan_first = (
        page(1)
        + "STUDY PLAN\n\n"
        + PLAN_TABLE.replace("| 3 |\n| CSC 102", "| 9 |\n| CSC 102")
        + page(2)
        + table(
            "Compulsory: 3 credit hours",
            rows=[row("CSC 101", "Intro to Computational Thinking", 3)],
        )
    )
    plan = parse(plan_first)
    assert plan.courses["CSC 101"].credits == Decimal(3)
    assert not plan.courses["CSC 101"].from_plan


def test_wildcard_row_is_warned_not_loaded_even_when_first():
    md = table(
        "Elective - 3 credit hours",
        rows=[
            row(
                "NSCI/SSCI/HUMA***",
                "An elective course in one of the three categories",
                3,
                "Thanaweya Amma or equivalent",
            ),
            row("CSC 101", "A", 3),
        ],
    )
    plan = parse(page(19) + md)
    assert set(plan.courses) == {"CSC 101"}
    assert any("wildcard row" in m for m in issues(plan, "warning"))


# --------------------------------------------------------------------------- #
# Tracks, shared tables, page filters
# --------------------------------------------------------------------------- #
def _tracks_md():
    return (
        page(25)
        + CORE
        + page(26)
        + "## Data Engineering Track\n\n"
        + table(
            "Compulsory: 6 credit hours",
            rows=[
                row("CSC 327", "Big Data Systems", 3, "CSC 221 Database Systems"),
                row("AIS 331", "Data Mining", 3, "CSC 221 Database Systems"),
            ],
        )
        + page(27)
        + "## Quantum Computing Track\n\n"
        + table(
            "Compulsory: 6 credit hours",
            rows=[
                row("CSC 361", "Quantum Computing", 3, "CSC 212 Computer Architecture"),
                row("CSC 461", "Advanced Quantum", 3, "CSC 361 Quantum Computing"),
            ],
        )
        + page(28)
        + TRAINING
    )


def test_tables_before_first_track_title_are_shared():
    plan = parse(_tracks_md(), shared_pages={28})
    by = plans_by_track(plan, "general")
    assert set(by) == {"data_engineering", "quantum_computing"}
    names = {t: {c for r in rs for c in r.courses} for t, rs in by.items()}
    assert (
        "CSC 101" in names["data_engineering"]
        and "CSC 101" in names["quantum_computing"]
    )
    assert (
        "CSC 327" in names["data_engineering"]
        and "CSC 327" not in names["quantum_computing"]
    )
    assert (
        "CSC 461" in names["quantum_computing"]
        and "CSC 461" not in names["data_engineering"]
    )


def test_shared_pages_pull_a_late_table_into_every_track():
    with_shared = plans_by_track(parse(_tracks_md(), shared_pages={28}), "general")
    without = plans_by_track(parse(_tracks_md()), "general")
    assert all(
        "CSC 291" in {c for r in rs for c in r.courses} for rs in with_shared.values()
    )
    in_without = {
        t: "CSC 291" in {c for r in rs for c in r.courses} for t, rs in without.items()
    }
    assert in_without == {"data_engineering": False, "quantum_computing": True}


def test_no_track_titles_gives_one_default_plan():
    plan = parse(page(24) + ENGLISH + MATH)
    assert list(plans_by_track(plan, "general")) == ["general"]


def test_unknown_track_title_is_reviewed():
    plan = parse(
        page(26)
        + "## Cloud Computing Track\n\n"
        + table("Compulsory: 3 credit hours", rows=[row("CSC 301", "A", 3)])
    )
    assert any("possible track title" in m for m in issues(plan, "review"))


def test_custom_track_map_is_applied_first():
    plan = parse(
        page(26)
        + "## Cloud Computing Track\n\n"
        + table("Compulsory: 3 credit hours", rows=[row("CSC 301", "A", 3)]),
        track_map=[(r"cloud\s+computing", "cloud")],
    )
    assert list(plans_by_track(plan, "general")) == ["cloud"]


def test_pages_filter_limits_what_is_read():
    plan = parse(page(24) + ENGLISH + page(25) + CORE, pages={25})
    assert "ENGL 001" not in plan.courses and "CSC 101" in plan.courses


# --------------------------------------------------------------------------- #
# Cross-requirement checks
# --------------------------------------------------------------------------- #
def test_course_both_compulsory_and_elective_in_one_plan_is_reviewed():
    md = (
        page(1)
        + table("Compulsory: 3 credit hours", rows=[row("AIS 301", "ML", 3)])
        + table(
            "Select 3 credit hours",
            rows=[row("AIS 301", "ML", 3), row("CSC 301", "X", 3)],
        )
    )
    plan = parse(md)
    check_requirements(plan, resolve_prereqs(plan, "stub"), "general")
    assert any(
        "AIS 301 is both compulsory and elective" in m for m in issues(plan, "review")
    )


def test_prerequisite_outside_the_plan_is_reviewed_not_blocked():
    md = page(1) + table(
        "Compulsory: 3 credit hours",
        rows=[
            row(
                "CSC 453",
                "Multimedia",
                3,
                "AIS 301 Machine Learning and CSC 351 Digital Image",
            )
        ],
    )
    plan = parse(md)
    check_requirements(plan, resolve_prereqs(plan, "stub"), "general")
    msg = " ".join(issues(plan, "review"))
    assert "CSC 453 needs AIS 301" in msg and "CSC 453 needs CSC 351" in msg
    assert not issues(plan, "error")


def test_or_group_is_satisfied_when_any_member_is_in_the_plan():
    md = page(1) + table(
        "Compulsory: 6 credit hours",
        rows=[
            row("CSC 212", "Arch", 3, "None"),
            row("CSC 300", "X", 3, "CSC 212 Arch or BMD 241 Logic Design"),
        ],
    )
    plan = parse(md)
    check_requirements(plan, resolve_prereqs(plan, "stub"), "general")
    assert not any("CSC 300 needs" in m for m in issues(plan, "review"))


# --------------------------------------------------------------------------- #
# Prerequisite resolution
# --------------------------------------------------------------------------- #
def test_missing_course_policies():
    md = page(1) + table(
        "Compulsory: 3 credit hours",
        rows=[row("CSC 212", "Arch", 3, "CSC 204 or BMD 241 Logic Design")],
    )
    p = parse(md)
    assert resolve_prereqs(p, "stub").stubs == ["BMD 241", "CSC 204"]
    p = parse(md)
    assert resolve_prereqs(p, "skip").groups["CSC 212"] == []
    p = parse(md)
    with pytest.raises(ValueError):
        resolve_prereqs(p, "fail")


def test_find_cycles_detects_loop_but_not_corequisite_pair():
    P, C = "prerequisite", "corequisite"
    loop = {
        "A": [(PrereqRef("B", P),)],
        "B": [(PrereqRef("C", P),)],
        "C": [(PrereqRef("A", P),)],
    }
    assert find_cycles(loop)
    assert find_cycles({"A": [(PrereqRef("B", C),)], "B": [(PrereqRef("A", C),)]}) == []


# --------------------------------------------------------------------------- #
# DB writer against a recording fake pool
# --------------------------------------------------------------------------- #
class FakeConn:
    def __init__(self, pool):
        self.pool = pool
        self.log = pool.log
        self._ids = iter(range(1, 10_000))

    def transaction(self):
        log = self.log

        class _Tx:
            async def __aenter__(s):
                log.append(("tx", "begin", ()))

            async def __aexit__(s, *exc):
                log.append(("tx", "end", ()))
                return False

        return _Tx()

    async def execute(self, sql, *args):
        self.log.append(("execute", sql, args))

    async def executemany(self, sql, rows):
        self.log.append(("executemany", sql, list(rows)))
        if "INSERT INTO course_codes" in sql:
            for code, course_id, *_rest in rows:
                self.pool.course_ids[code] = course_id

    async def fetch(self, sql, *args):
        # The fake database starts empty, so every course/code is new.
        self.log.append(("fetch", sql, args))
        return []

    async def fetchval(self, sql, *args):
        value = next(self._ids)
        self.log.append(("fetchval", sql, args))
        self.pool.returns.append((sql, value))
        if "INSERT INTO courses" in sql:
            self.pool.course_ids.setdefault(args[0], value)
        return value


class FakePool:
    def __init__(self):
        self.log: list[tuple] = []
        self.returns: list[tuple[str, int]] = []
        self.course_ids: dict[str, int] = {}  # course code -> course_id

    def course_id(self, code: str) -> int:
        return self.course_ids[code]

    def acquire(self):
        conn = FakeConn(self)

        class _Acq:
            async def __aenter__(s):
                return conn

            async def __aexit__(s, *exc):
                return False

        return _Acq()


def run_db(plan, missing="stub", **overrides):
    resolved = resolve_prereqs(plan, missing)
    pool = FakePool()
    kwargs = dict(
        program_code="CS",
        program_name="Computer Science",
        catalog_year="2025-2026",
        default_track="general",
        total_credits_override=None,
    )
    kwargs.update(overrides)
    counts = asyncio.run(load_into_db(pool, plan, resolved, **kwargs))
    return pool, counts


def first(log, needle, kind=None):
    for i, (k, sql, _a) in enumerate(log):
        if needle in sql and (kind is None or k == kind):
            return i
    raise AssertionError(f"{needle!r} not found")


@pytest.fixture
def cs_plan():
    return parse(
        page(24) + ENGLISH + MATH + page(25) + CORE + page(28) + TRAINING,
        shared_pages={28},
    )


def test_single_transaction_catalog_first_delete_before_insert(cs_plan):
    pool, _ = run_db(cs_plan)
    log = pool.log
    assert log[0][:2] == ("tx", "begin") and log[-1][:2] == ("tx", "end")
    assert sum(1 for k, *_ in log if k == "tx") == 2
    courses = first(log, "INSERT INTO courses", "fetchval")
    assert courses < first(log, "INSERT INTO course_prerequisites")
    assert courses < first(log, "INSERT INTO degree_requirement_courses")
    csc_204 = pool.course_id("CSC 204")
    deletes = [
        i
        for i, (k, sql, a) in enumerate(log)
        if "DELETE FROM prerequisite_groups" in sql and a == (csc_204,)
    ]
    inserts = [
        i
        for i, (k, sql, a) in enumerate(log)
        if "INSERT INTO prerequisite_groups" in sql and a[0] == csc_204
    ]
    assert deletes and inserts and deletes[0] < min(inserts)
    assert first(log, "DELETE FROM degree_plans") < first(
        log, "INSERT INTO degree_plans"
    )


def test_placement_gated_flag_reaches_requirement_courses(cs_plan):
    pool, _ = run_db(cs_plan)
    rows = [
        r
        for k, sql, rs in pool.log
        if k == "executemany" and "INSERT INTO degree_requirement_courses" in sql
        for r in rs
    ]
    flagged = {r[1] for r in rows if r[2]}
    assert flagged == {
        pool.course_id(code)
        for code in ("ENGL 001", "ENGL 002", "ENGL 003", "MATH 120")
    }
    assert any(r[1] == pool.course_id("CSC 101") and r[2] is False for r in rows)


def test_plan_total_is_sum_of_top_level_requirements(cs_plan):
    pool, counts = run_db(cs_plan)
    plan_row = next(
        a
        for k, sql, a in pool.log
        if k == "fetchval" and "INSERT INTO degree_plans" in sql
    )
    # English 6 + Math 18 + core 38 + training 12 (rows, not the typo'd header)
    assert plan_row[3] == Decimal(74)
    assert counts["plans"] == 1 and counts["requirements"] == 4


def test_nested_pool_children_carry_parent_id_and_do_not_add_to_total():
    plan = parse(page(59) + CSEC)
    pool, counts = run_db(plan)
    req_calls = [
        (a, v)
        for (sql, v), (k, s, a) in zip(
            [r for r in pool.returns if "degree_requirements" in r[0]],
            [
                ln
                for ln in pool.log
                if ln[0] == "fetchval" and "INSERT INTO degree_requirements" in ln[1]
            ],
        )
    ]
    (parent_args, parent_id), (c1_args, _), (c2_args, _) = req_calls
    assert (
        parent_args[5] is None and c1_args[5] == parent_id and c2_args[5] == parent_id
    )
    assert [c1_args[4], c2_args[4]] == [Decimal(6), Decimal(9)]
    plan_row = next(
        a
        for k, sql, a in pool.log
        if k == "fetchval" and "INSERT INTO degree_plans" in sql
    )
    assert plan_row[3] == Decimal(15)
    assert counts["requirements"] == 3


def test_slot_requirements_are_not_written_from_study_plans():
    md = page(33) + "SUGGESTED STUDY PLAN for CS\n\n" + PLAN_TABLE + page(24) + ENGLISH
    pool, counts = run_db(parse(md))
    assert not any("degree_requirement_patterns" in sql for _k, sql, _a in pool.log)
    assert counts["requirements"] == 1


def test_conditions_written_and_cleared(cs_plan):
    pool, counts = run_db(cs_plan)
    written = {
        a[0]: a
        for k, sql, a in pool.log
        if k == "execute" and "INSERT INTO course_prerequisite_conditions" in sql
    }
    expected = {
        code: pool.course_id(code)
        for code in ("ENGL 001", "MATH 120", "CSC 291", "CSC 493")
    }
    assert set(expected.values()) <= set(written)
    assert written[expected["CSC 291"]][1] == "Sophomore"
    assert written[expected["CSC 493"]][2] == 87
    cleared = {
        a[0]
        for k, sql, a in pool.log
        if k == "execute" and "DELETE FROM course_prerequisite_conditions" in sql
    }
    assert pool.course_id("CSC 101") in cleared
    assert pool.course_id("CSC 291") not in cleared


def test_total_credits_override(cs_plan):
    pool, _ = run_db(cs_plan, total_credits_override=Decimal(132))
    plan_row = next(
        a
        for k, sql, a in pool.log
        if k == "fetchval" and "INSERT INTO degree_plans" in sql
    )
    assert plan_row[3] == Decimal(132)


def test_one_plan_per_track_each_with_shared_requirements():
    plan = parse(_tracks_md(), shared_pages={28})
    pool, counts = run_db(plan)
    plans = [
        a
        for k, sql, a in pool.log
        if k == "fetchval" and "INSERT INTO degree_plans" in sql
    ]
    assert {a[1] for a in plans} == {"data_engineering", "quantum_computing"}
    # core 38 + track compulsory 6 + training 12
    assert {a[3] for a in plans} == {Decimal(56)}
    assert counts["plans"] == 2


def test_core_plan_is_the_shared_requirements_only():
    plan = parse(_tracks_md(), shared_pages={28})
    courses = {c for r in core_plan(plan) for c in r.courses}
    assert "CSC 101" in courses and "CSC 291" in courses
    # track compulsory courses belong to one track, not the core
    assert "CSC 327" not in courses and "CSC 461" not in courses


def test_core_plan_is_empty_without_track_titles():
    assert core_plan(parse(page(24) + ENGLISH + MATH)) == []


def test_core_plan_option_writes_an_extra_shared_plan():
    plan = parse(_tracks_md(), shared_pages={28})
    pool, counts = run_db(
        plan, core_track="general", total_credits_override=Decimal(138)
    )
    plans = {
        a[1]: a[3]
        for k, sql, a in pool.log
        if k == "fetchval" and "INSERT INTO degree_plans" in sql
    }
    # core 38 + training 12; the override is the full degree total and
    # is not applied to the smaller shared-core plan
    assert plans == {
        "data_engineering": Decimal(138),
        "quantum_computing": Decimal(138),
        "general": Decimal(50),
    }
    assert counts["plans"] == 3


def test_core_plan_option_is_off_by_default():
    pool, counts = run_db(parse(_tracks_md(), shared_pages={28}))
    assert counts["plans"] == 2


def test_core_plan_name_that_is_a_track_is_an_error():
    plan = parse(_tracks_md(), shared_pages={28})
    _pool, counts = run_db(plan, core_track="data_engineering")
    assert counts["plans"] == 2
    assert any("--core-plan" in m for m in issues(plan, "error"))


def test_migrations_define_the_columns_the_writer_uses():
    directory = Path(__file__).resolve().parents[1] / "scripts" / "migrations"
    sql = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(directory.glob("*.sql"))
    )
    for needle in (
        "parent_requirement_id",
        "placement_gated",
        "course_prerequisite_conditions",
    ):
        assert needle in sql


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _write(tmp_path: Path, body: str) -> Path:
    src = tmp_path / "plan.md"
    src.write_text("---\nsource_file: plan.pdf\n---\n\n" + body, encoding="utf-8")
    return src


def test_cli_dry_run_report_lists_tables_and_issues(tmp_path: Path, capsys):
    src = _write(tmp_path, page(24) + ENGLISH + "\n" + MATH + page(25) + CORE)
    report = tmp_path / "report.json"
    code = run_cli(
        [
            "-i",
            str(src),
            "--program",
            "CS",
            "--catalog-year",
            "2025-2026",
            "--dry-run",
            "--report",
            str(report),
        ]
    )
    assert code == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["requirement_tables"] == 3
    assert [t["requirements"][0]["rule"] for t in data["tables"]] == ["all_of"] * 3
    assert data["tables"][0]["requirements"][0]["labeled"] is False
    assert "DRY RUN" in capsys.readouterr().out


def test_cli_catalog_pages_loads_cross_program_prerequisite(tmp_path: Path, capsys):
    body = (
        page(58)
        + table(
            "Compulsory: 3 credit hours",
            rows=[
                row(
                    "AIS 331", "Data Mining", 3, "CSC 331 Introduction to Data Science"
                ),
            ],
        )
        + page(26)
        + table(
            "Compulsory: 3 credit hours",
            rows=[
                row("CSC 331", "Introduction to Data Science", 3),
            ],
        )
    )
    src = _write(tmp_path, body)
    report = tmp_path / "report.json"
    code = run_cli(
        [
            "-i",
            str(src),
            "--pages",
            "58",
            "--catalog-pages",
            "26",
            "--program",
            "CSEC",
            "--catalog-year",
            "2025-2026",
            "--dry-run",
            "--report",
            str(report),
        ]
    )
    assert code == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["courses"] == 2
    assert data["stub_courses"] == []
    assert data["requirement_tables"] == 1  # the catalog table is not a CSEC plan
    assert "catalog pages only" in capsys.readouterr().out


def test_cli_bad_catalog_page_range_is_usage_error(tmp_path: Path):
    src = _write(tmp_path, page(1) + ENGLISH)
    assert (
        run_cli(
            [
                "-i",
                str(src),
                "--program",
                "CS",
                "--catalog-year",
                "2025-2026",
                "--dry-run",
                "--catalog-pages",
                "9-2",
            ]
        )
        == 2
    )


def test_cli_error_issue_exits_nonzero_and_blocks(tmp_path: Path, capsys):
    src = _write(
        tmp_path,
        page(26) + table("Select 9 credit hours", rows=[row("CSC 301", "A", 3)]),
    )
    code = run_cli(["-i", str(src), "--program", "CS", "--catalog-year", "2025-2026"])
    assert code == 1
    assert "BLOCKED" in capsys.readouterr().out


def test_cli_bad_page_range_is_usage_error(tmp_path: Path):
    src = _write(tmp_path, page(1) + ENGLISH)
    assert (
        run_cli(
            [
                "-i",
                str(src),
                "--program",
                "CS",
                "--catalog-year",
                "2025-2026",
                "--dry-run",
                "--pages",
                "9-2",
            ]
        )
        == 2
    )


def test_cli_missing_input_is_usage_error(tmp_path: Path):
    assert (
        run_cli(
            [
                "-i",
                str(tmp_path / "nope.md"),
                "--program",
                "CS",
                "--catalog-year",
                "2025-2026",
                "--dry-run",
            ]
        )
        == 2
    )


def test_cli_fail_policy_exits_nonzero(tmp_path: Path):
    src = _write(
        tmp_path,
        page(1)
        + table(
            "Compulsory: 3 credit hours",
            rows=[row("CSC 212", "Arch", 3, "BMD 241 Logic Design")],
        ),
    )
    assert (
        run_cli(
            [
                "-i",
                str(src),
                "--program",
                "CS",
                "--catalog-year",
                "2025-2026",
                "--dry-run",
                "--missing",
                "fail",
            ]
        )
        == 1
    )


# --------------------------------------------------------------------------- #
# D2/D3/D5: requirement-code guards, identity patterns, plan pruning
# --------------------------------------------------------------------------- #
def test_missing_required_requirement_course_aborts():
    md = page(1) + table(
        "Compulsory: 3 credit hours",
        rows=[row("CSC 101", "Introduction", 3)],
    )
    plan = parse(md)
    # A requirement can gain a code from a source the catalog parser did not
    # write (manual edit, another document). It must not disappear silently.
    plan.tables[0].reqs[0].courses.append("CSC 999")

    with pytest.raises(ValueError, match="required degree-requirement"):
        run_db(plan)
    assert "required course CSC 999 is not in the catalog" in issues(plan, "error")


def test_missing_elective_requirement_course_is_reported_not_fatal():
    md = page(1) + table(
        "Select 6 credit hours",
        rows=[
            row("CSC 101", "Introduction", 3),
            row("CSC 102", "Programming", 3),
        ],
    )
    plan = parse(md)
    plan.tables[0].reqs[0].courses.append("CSC 999")

    _pool, counts = run_db(plan)
    assert "listed course CSC 999 is not in the catalog; skipped" in issues(
        plan, "warning"
    )
    assert counts["skipped_requirement_courses"] == 1


def test_pattern_prefix_is_stored_as_an_identity_prefix():
    md = page(1) + table(
        "Select 3 credit hours",
        rows=[row("CSCI 3xx", "Any 300-level computing course", 3)],
    )
    plan = parse(md)
    pool, _ = run_db(plan)
    rows = [
        r
        for kind, sql, rs in pool.log
        if kind == "executemany" and "degree_requirement_patterns" in sql
        for r in rs
    ]
    assert [(r[1], r[2], r[3]) for r in rows] == [("CSC", 300, 399)]


def test_prune_plans_deletes_plans_this_run_did_not_write(cs_plan):
    pool, counts = run_db(cs_plan, prune_plans=True)
    deletes = [
        (k, sql, args)
        for k, sql, args in pool.log
        if k == "execute" and "DELETE FROM degree_plans dp" in sql
    ]
    assert len(deletes) == 1
    sql, args = deletes[0][1], deletes[0][2]
    assert "unnest" in sql and "NOT EXISTS" in sql
    assert args[1] == ["general"] and args[2] == ["2025-2026"]
    assert counts["pruned_plans"] == 0


def test_table_continuation_note_is_not_used_as_a_table_title():
    md = (
        page(1)
        + table("Compulsory: 3 credit hours", rows=[row("CSC 101", "Intro", 3)])
        + "\n# New Section\n\n"
        + "*Table continues from page 1; column layout changed from 7 to 8 columns.*\n\n"
        + row("CSC 102", "Fundamentals of Computing", 4)
    )
    plan = parse(md)
    assert plan.tables
    assert all("Table continues" not in t.name for t in plan.tables)


def test_split_row_is_merged_after_a_blank_header():
    md = (
        page(1)
        + "| Course | Course Title | L | T | Lab | Credit | Prerequisite |\n"
        + SEP
        + "\n"
        + "| CSC 454 | Human Computer | 2 | 0 | 2 | 3 | CSC 352 Computer Graphics and |\n"
        + page(2)
        + "|  |  |  |  |  |  |  |\n"
        + SEP
        + "\n"
        + "|  | Interaction |  |  |  |  | Visualization |\n"
        + "| CSC 455 | Mixed and Augmented Reality | 2 | 0 | 2 | 3 | CSC 352 |\n"
    )
    plan = parse(md)
    assert plan.split_rows_merged == 1
    assert any(
        "CSC 454" in issue.message and "rejoined" in issue.message
        for issue in plan.issues
        if issue.level == "review"
    )


def test_unnamed_select_keeps_its_own_name_not_the_section_title():
    md = (
        page(39)
        + "Applied Artificial Intelligence and Computing Sciences (42 credit hours)\n\n"
        + "Compulsory: 30 credit hours\n\n"
        + table(
            "Compulsory: 30 credit hours",
            rows=[row("AIS 301", "Machine Learning", 3)],
        )
        + "\n"
        + lab("Elective: 12 credit hours")
        + "\n"
        + SEP
        + "\n"
        + HDR
        + "\n"
        + row("AIS 331", "Data Mining", 3)
    )
    plan = parse(md)
    names = [r.name for t in plan.tables for r in t.reqs]
    assert "Elective: 12 credit hours" in names
    assert "Applied Artificial Intelligence and Computing Sciences" not in names
