"""Unit tests for the dashboard data coverage & quality report (Task 2.14 / #166).

Pure tests (no PostgreSQL required) covering:
- Per-curriculum aggregation and catalog mapping share
- Unmapped course code grouping and CSV decision attachment
- Raw .xlsx unknown-grade auditing and DB-only N/A behavior
- Multi-credit detection grouped by (canonical_code, sub_type)
- Students with no completed term and confirmed study plan lookup
- Demo-student selection covering all 8 required edge cases
- Strict privacy guardrail: zero student IDs ever appear in rendered Markdown
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from scripts.dashboard_coverage_report import (
    REQUIRED_DEMO_CASES,
    EnrollmentSnapshotRow,
    StudyPlanInfo,
    audit_xlsx_unknown_grades,
    compute_coverage_report,
    load_unmapped_decisions,
    render_demo_env,
    render_markdown,
    select_demo_students,
)
from tests.xlsx_factory import build_workbook, record

KNOWN_GRADES = {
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
    "WF",
    "P",
    "TR",
    "W",
    "WP",
    "I",
    "INC",
}

CS_PLAN = {
    "CS": StudyPlanInfo(
        program_code="CS",
        catalog_year="2025",
        track_count=3,
        requirement_count=18,
    ),
    "COMPUTER SCIENCE": StudyPlanInfo(
        program_code="CS",
        catalog_year="2025",
        track_count=3,
        requirement_count=18,
    ),
}


def make_row(**kw) -> EnrollmentSnapshotRow:
    defaults = dict(
        student_id=123456789,
        curriculum="CS25",
        program="CS",
        department="CS",
        term_id="2025FALL",
        term_order=20253,
        course_id=1,
        course_code="CSC 205",
        canonical_code="CSC 205",
        is_stub=False,
        sub_type="LECT",
        credits=Decimal("3.00"),
        grade="B+",
        counts_in_gpa=True,
        is_passing=True,
        is_transfer=False,
    )
    defaults.update(kw)
    return EnrollmentSnapshotRow(**defaults)


def test_per_curriculum_coverage_and_plan_resolution():
    rows = [
        # CS student: 2 mapped, 1 unmapped stub
        make_row(
            student_id=100000001,
            curriculum="CS25",
            course_id=1,
            canonical_code="CSC 205",
        ),
        make_row(
            student_id=100000001,
            curriculum="CS25",
            course_id=2,
            course_code="CSCI 205",
            canonical_code="CSC 205",
            sub_type="LAB",
            credits=Decimal("0"),
            grade=None,
            counts_in_gpa=False,
            is_passing=False,
        ),
        make_row(
            student_id=100000001,
            curriculum="CS25",
            course_id=99,
            course_code="BUSN 101",
            canonical_code="BUSN 101",
            is_stub=True,
        ),
        # AI student: no confirmed plan, no completed term (all ungraded)
        make_row(
            student_id=200000002,
            curriculum="AI",
            program="AI",
            department="AI",
            term_id="2026FALL",
            term_order=20263,
            course_id=1,
            canonical_code="CSC 101",
            grade=None,
            counts_in_gpa=False,
            is_passing=False,
        ),
    ]

    report = compute_coverage_report(
        rows,
        KNOWN_GRADES,
        CS_PLAN,
        decisions={"BUSN 101": ("Accept & document", "External elective")},
    )

    assert report.total_students == 2
    assert report.total_rows == 4
    assert report.total_mapped_rows == 3
    assert report.unknown_grades_audited is False

    by_cur = {c.curriculum: c for c in report.curricula}
    cs = by_cur["CS25"]
    assert cs.students == 1
    assert cs.mapped_rows == 2
    assert cs.total_rows == 3
    assert cs.students_no_completed_term == 0
    assert cs.confirmed_study_plan is not None
    assert cs.confirmed_study_plan.program_code == "CS"
    assert len(cs.unmapped_codes) == 1
    assert cs.unmapped_codes[0].decision == "Accept & document"
    assert cs.unmapped_codes[0].reason == "External elective"
    assert cs.unknown_grades is None  # DB-only mode -> N/A

    ai = by_cur["AI"]
    assert ai.students == 1
    assert ai.students_no_completed_term == 1
    assert ai.confirmed_study_plan is None


def test_multi_credit_groups_by_course_and_subtype():
    rows = [
        # Normal LECT=3 + LAB=0 split -> NOT a multi-credit anomaly
        make_row(canonical_code="CSC 205", sub_type="LECT", credits=Decimal("3.00")),
        make_row(canonical_code="CSC 205", sub_type="LAB", credits=Decimal("0.00")),
        # Real credit discrepancy within LECT (2 vs 3 credits) -> flagged
        make_row(
            student_id=100000001,
            canonical_code="HUMA 101",
            sub_type="LECT",
            credits=Decimal("2.00"),
        ),
        make_row(
            student_id=100000002,
            canonical_code="HUMA 101",
            sub_type="LECT",
            credits=Decimal("3.00"),
        ),
    ]

    report = compute_coverage_report(rows, KNOWN_GRADES, CS_PLAN)
    assert len(report.multi_credit_courses) == 1
    entry = report.multi_credit_courses[0]
    assert entry.canonical_code == "HUMA 101"
    assert entry.sub_type == "LECT"
    assert entry.credit_values == (Decimal("2"), Decimal("3"))
    assert entry.row_count == 2


def test_xlsx_unknown_grade_audit(tmp_path: Path):
    xlsx = build_workbook(
        tmp_path / "export.xlsx",
        [
            record(student_id=100000001, curriculum="CS25", grade="B+"),
            record(student_id=100000002, curriculum="CS25", grade="AU"),
            record(student_id=100000003, curriculum="AI", grade="EX"),
            record(student_id=100000004, curriculum="AI", grade=None),
        ],
    )
    unknown, scanned = audit_xlsx_unknown_grades(xlsx, KNOWN_GRADES)
    assert scanned == 4
    assert unknown == {"CS25": {"AU": 1}, "AI": {"EX": 1}}

    report = compute_coverage_report(
        [], KNOWN_GRADES, CS_PLAN, raw_unknown_grades=unknown
    )
    assert report.unknown_grades_audited is True
    assert report.unknown_grades_by_value == {"AU": 1, "EX": 1}


def test_load_unmapped_decisions_csv(tmp_path: Path):
    csv_file = tmp_path / "decisions.csv"
    csv_file.write_text(
        "# comment line\n"
        "canonical_code,decision,reason\n"
        "BUSN 101,Accept & document,Outside business elective\n"
        "ENGL 001A,Fix mapping,Alias of ENGL 101\n",
        encoding="utf-8",
    )
    decisions = load_unmapped_decisions(csv_file)
    assert decisions == {
        "BUSN 101": ("Accept & document", "Outside business elective"),
        "ENGL 001A": ("Fix mapping", "Alias of ENGL 101"),
    }


def test_select_demo_students_covers_all_eight_cases():
    rows = [
        # 1. repeat (cross-term)
        make_row(
            student_id=100000001,
            term_id="2024FALL",
            term_order=20243,
            course_id=10,
            grade="F",
            is_passing=False,
        ),
        make_row(
            student_id=100000001,
            term_id="2025SPRG",
            term_order=20251,
            course_id=10,
            grade="B",
        ),
        # 2. withdrawal
        make_row(
            student_id=100000002, grade="W", counts_in_gpa=False, is_passing=False
        ),
        # 3. transfer
        make_row(
            student_id=100000003,
            grade="TR",
            counts_in_gpa=False,
            is_passing=True,
            is_transfer=True,
        ),
        # 4. zero_credit (credit-based on primary component, not hardcoded code)
        make_row(
            student_id=100000004,
            canonical_code="MATH 100",
            sub_type="LECT",
            credits=Decimal("0"),
            grade="P",
            counts_in_gpa=False,
            is_passing=True,
        ),
        # 5. only_fall_2026 (strictly 2026FALL + ungraded)
        make_row(
            student_id=100000005,
            term_id="2026FALL",
            term_order=20263,
            grade=None,
            counts_in_gpa=False,
            is_passing=False,
        ),
        # 6. ai_student (and ensure 'MAIN' does NOT false-match AI)
        make_row(student_id=100000006, curriculum="AI", program="AI", department="AI"),
        make_row(
            student_id=100000099, curriculum="MAIN", program="MAIN", department="ARABIC"
        ),
        # 7. bi_student
        make_row(
            student_id=100000007,
            curriculum="Biomedical Informatics",
            program="BMD",
            department="BMD",
        ),
        # 8. typical_cs (2 completed terms, confirmed plan)
        make_row(
            student_id=100000008,
            curriculum="CS25",
            term_id="2024FALL",
            term_order=20243,
            grade="A",
        ),
        make_row(
            student_id=100000008,
            curriculum="CS25",
            term_id="2025SPRG",
            term_order=20251,
            course_id=2,
            grade="B+",
        ),
    ]

    selected, uncovered = select_demo_students(rows, CS_PLAN)
    assert uncovered == []
    assert 8 <= len(selected) <= 10
    covered = {case for s in selected for case in s.cases}
    for req in REQUIRED_DEMO_CASES:
        assert req in covered
    # 'MAIN' / 'ARABIC' must NOT be tagged as ai_student or bi_student
    by_id = {s.student_id: s for s in selected}
    if 100000099 in by_id:
        assert "ai_student" not in by_id[100000099].cases
        assert "bi_student" not in by_id[100000099].cases

    env_text = render_demo_env(selected, uncovered)
    assert "DEMO_STUDENT_IDS=" in env_text
    assert "DO NOT COMMIT TO GIT" in env_text


def test_privacy_invariant_no_student_ids_in_markdown():
    secret_ids = [61380746, 249817734, 679615069, 955010559]
    rows = [
        make_row(student_id=sid, curriculum="CS25", course_id=idx + 1)
        for idx, sid in enumerate(secret_ids)
    ]
    report = compute_coverage_report(rows, KNOWN_GRADES, CS_PLAN)
    md = render_markdown(
        report,
        demo_case_coverage={case: True for case in REQUIRED_DEMO_CASES},
    )

    for sid in secret_ids:
        assert str(sid) not in md
        assert str(sid).zfill(9) not in md
    assert "No student IDs" in md
