"""Dashboard data coverage and quality report (Task 2.14 / Issue #166).

Produces an aggregate, ID-free Markdown report per curriculum from PostgreSQL
(after ``app.ingestion.load_student_records``) and optionally audits raw grades
in the source ``.xlsx`` workbook. Also supports selecting 8-10 demo students
covering key edge cases (written only to stdout or a file outside Git).

PRIVACY INVARIANT
-----------------
``render_markdown`` accepts only aggregate dataclasses (never ``student_id`` or
``DemoStudentSelection``), so no student ID can leak into the committed report.

USAGE (from ``backend/``)
-------------------------
    # Aggregate Markdown report (no student IDs)
    python -m scripts.dashboard_coverage_report \\
        --xlsx data/raw/ActiveStudentsAllProg_Anonymized.xlsx \\
        --output ../docs/dashboard_data_coverage.md

    # Select 8-10 demo students (stdout, or --demo-out outside the repo)
    python -m scripts.dashboard_coverage_report \\
        --select-demo \\
        --demo-out /path/outside/repo/demo_students.env
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.eligible_courses_repository import _candidate_program_codes  # noqa: E402
from app.services.document_parser import _find_header_row  # noqa: E402

logger = logging.getLogger("smartcampus.dashboard_coverage_report")

# Reserved synthetic seed_demo ID range (see docs/demo_data.md).
SEED_DEMO_MIN_ID = 990000001
SEED_DEMO_MAX_ID = 990000099

PRIMARY_SUBTYPES = frozenset({"LECT", "PRAC", "PROJ"})
WITHDRAWAL_GRADES = frozenset({"W", "WP", "WF"})

DEFAULT_DECISIONS_PATH = BACKEND_DIR / "data" / "unmapped_course_decisions.csv"
DEFAULT_REPRO_COMMAND = (
    "python -m scripts.dashboard_coverage_report "
    "--xlsx data/raw/ActiveStudentsAllProg_Anonymized.xlsx "
    "--output ../docs/dashboard_data_coverage.md"
)

REQUIRED_DEMO_CASES: tuple[str, ...] = (
    "repeat",
    "withdrawal",
    "transfer",
    "zero_credit",
    "only_fall_2026",
    "ai_student",
    "bi_student",
    "typical_cs",
)

# Token-level patterns so substrings like "MAIN" or "ARABIC" never false-match.
_AI_TOKEN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(AI\d*|ARTIFICIAL\s+INTELLIGENCE)(?:$|[^A-Z0-9])"
)
_BI_TOKEN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(BI\d*|BMD\d*|BMI\d*|BIOMEDICAL(?:\s+INFORMATICS)?)(?:$|[^A-Z0-9])"
)
_CS_TOKEN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(CS\d*|CSC\d*|CSCI\d*|COMPUTER\s+SCIENCE)(?:$|[^A-Z0-9])"
)


# --------------------------------------------------------------------------- #
# Pure data structures
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EnrollmentSnapshotRow:
    """One enrollment row joined with student profile, course, term, and grade metadata."""

    student_id: int
    curriculum: str | None
    program: str | None
    department: str | None
    term_id: str
    term_order: int
    course_id: int
    course_code: str
    canonical_code: str
    is_stub: bool
    sub_type: str
    credits: Decimal
    grade: str | None
    counts_in_gpa: bool
    is_passing: bool
    is_transfer: bool


@dataclass(frozen=True)
class StudyPlanInfo:
    """Summary of a confirmed degree plan (with non-empty requirements)."""

    program_code: str
    catalog_year: str
    track_count: int
    requirement_count: int


@dataclass(frozen=True)
class UnmappedCourseEntry:
    """One unmapped (stub) course aggregated across enrollment rows."""

    canonical_code: str
    raw_codes: tuple[str, ...]
    row_count: int
    curricula: tuple[str, ...]
    decision: str
    reason: str


@dataclass(frozen=True)
class MultiCreditCourseEntry:
    """A (canonical_code, sub_type) pair observed with multiple distinct credit values."""

    canonical_code: str
    sub_type: str
    credit_values: tuple[Decimal, ...]
    row_count: int


@dataclass(frozen=True)
class CurriculumCoverage:
    """Aggregate coverage and quality metrics for a single curriculum (ID-free)."""

    curriculum: str
    students: int
    total_rows: int
    mapped_rows: int
    primary_total_rows: int
    primary_mapped_rows: int
    unmapped_codes: tuple[UnmappedCourseEntry, ...]
    unknown_grades: dict[str, int] | None
    multi_credit_courses: tuple[MultiCreditCourseEntry, ...]
    students_no_completed_term: int
    students_only_non_gpa_grades: int
    confirmed_study_plan: StudyPlanInfo | None

    @property
    def mapped_pct(self) -> float:
        return (100.0 * self.mapped_rows / self.total_rows) if self.total_rows else 0.0

    @property
    def primary_mapped_pct(self) -> float:
        return (
            (100.0 * self.primary_mapped_rows / self.primary_total_rows)
            if self.primary_total_rows
            else 0.0
        )


@dataclass(frozen=True)
class CoverageReport:
    """Full aggregate report across all curricula (strictly ID-free)."""

    curricula: tuple[CurriculumCoverage, ...]
    total_students: int
    total_rows: int
    total_mapped_rows: int
    unmapped_codes: tuple[UnmappedCourseEntry, ...]
    multi_credit_courses: tuple[MultiCreditCourseEntry, ...]
    unknown_grades_audited: bool
    unknown_grades_by_value: dict[str, int]
    excluded_seed_demo_range: tuple[int, int] | None

    @property
    def total_mapped_pct(self) -> float:
        return (
            (100.0 * self.total_mapped_rows / self.total_rows)
            if self.total_rows
            else 0.0
        )


@dataclass(frozen=True)
class DemoStudentSelection:
    """One selected demo student (kept outside Git)."""

    student_id: int
    curriculum: str
    department: str | None
    terms: int
    rows: int
    cases: tuple[str, ...]


# --------------------------------------------------------------------------- #
# Decisions file loader
# --------------------------------------------------------------------------- #
def load_unmapped_decisions(path: Path | None = None) -> dict[str, tuple[str, str]]:
    """Load ``{canonical_code: (decision, reason)}`` from a CSV file.

    Expected columns: ``canonical_code,decision,reason``.
    Blank lines and lines starting with ``#`` are ignored.
    """
    source = path if path is not None else DEFAULT_DECISIONS_PATH
    if not source.is_file():
        return {}

    decisions: dict[str, tuple[str, str]] = {}
    with source.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.reader(handle):
            if not row or not any(cell.strip() for cell in row):
                continue
            if row[0].lstrip().startswith("#"):
                continue
            code = row[0].strip().upper()
            if code in {"CANONICAL_CODE", "COURSE_CODE", "CODE"}:
                continue
            decision = row[1].strip() if len(row) > 1 and row[1].strip() else "Pending"
            reason = row[2].strip() if len(row) > 2 else ""
            decisions[code] = (decision, reason)
    return decisions


# --------------------------------------------------------------------------- #
# Pure report computation
# --------------------------------------------------------------------------- #
def _curriculum_label(row: EnrollmentSnapshotRow) -> str:
    for value in (row.curriculum, row.program):
        if value and value.strip():
            return value.strip()
    return "(unknown)"


def resolve_study_plan(
    curriculum: str | None,
    program: str | None,
    department: str | None,
    plan_by_program_code: Mapping[str, StudyPlanInfo],
) -> StudyPlanInfo | None:
    """Match a student's profile fields to a confirmed degree plan."""
    candidates = _candidate_program_codes(curriculum, program, department)
    for code in candidates:
        if code in plan_by_program_code:
            return plan_by_program_code[code]
    return None


def _compute_multi_credit(
    rows: Sequence[EnrollmentSnapshotRow],
) -> tuple[MultiCreditCourseEntry, ...]:
    credits_by_key: dict[tuple[str, str], set[Decimal]] = defaultdict(set)
    counts_by_key: Counter[tuple[str, str]] = Counter()
    for r in rows:
        key = (r.canonical_code, r.sub_type)
        credits_by_key[key].add(r.credits.normalize())
        counts_by_key[key] += 1

    entries = [
        MultiCreditCourseEntry(
            canonical_code=code,
            sub_type=sub_type,
            credit_values=tuple(sorted(vals)),
            row_count=counts_by_key[(code, sub_type)],
        )
        for (code, sub_type), vals in credits_by_key.items()
        if len(vals) > 1
    ]
    entries.sort(key=lambda e: (-e.row_count, e.canonical_code, e.sub_type))
    return tuple(entries)


def _compute_unmapped(
    rows: Sequence[EnrollmentSnapshotRow],
    decisions: Mapping[str, tuple[str, str]],
) -> tuple[UnmappedCourseEntry, ...]:
    raw_by_canon: dict[str, set[str]] = defaultdict(set)
    curricula_by_canon: dict[str, set[str]] = defaultdict(set)
    count_by_canon: Counter[str] = Counter()

    for r in rows:
        if not r.is_stub:
            continue
        raw_by_canon[r.canonical_code].add(r.course_code)
        curricula_by_canon[r.canonical_code].add(_curriculum_label(r))
        count_by_canon[r.canonical_code] += 1

    entries: list[UnmappedCourseEntry] = []
    for canon, count in count_by_canon.items():
        decision, reason = decisions.get(canon, ("Pending", ""))
        entries.append(
            UnmappedCourseEntry(
                canonical_code=canon,
                raw_codes=tuple(sorted(raw_by_canon[canon])),
                row_count=count,
                curricula=tuple(sorted(curricula_by_canon[canon])),
                decision=decision,
                reason=reason,
            )
        )
    entries.sort(key=lambda e: (-e.row_count, e.canonical_code))
    return tuple(entries)


def compute_coverage_report(
    rows: Sequence[EnrollmentSnapshotRow],
    known_grades: set[str],
    plan_by_program_code: Mapping[str, StudyPlanInfo],
    *,
    raw_unknown_grades: Mapping[str, Mapping[str, int]] | None = None,
    decisions: Mapping[str, tuple[str, str]] | None = None,
    excluded_seed_demo_range: tuple[int, int] | None = (
        SEED_DEMO_MIN_ID,
        SEED_DEMO_MAX_ID,
    ),
) -> CoverageReport:
    """Compute the aggregate, ID-free coverage and quality report."""
    decision_map = decisions or {}
    by_curriculum: dict[str, list[EnrollmentSnapshotRow]] = defaultdict(list)
    for r in rows:
        by_curriculum[_curriculum_label(r)].append(r)

    # Also include any curriculum present only in raw_unknown_grades (e.g. if all
    # rows of that curriculum had unknown grades and were skipped on import).
    if raw_unknown_grades:
        for cur in raw_unknown_grades:
            by_curriculum.setdefault(cur, [])

    curriculum_reports: list[CurriculumCoverage] = []
    all_unknown_grades: Counter[str] = Counter()

    for cur in sorted(by_curriculum):
        cur_rows = by_curriculum[cur]
        by_student: dict[int, list[EnrollmentSnapshotRow]] = defaultdict(list)
        for r in cur_rows:
            by_student[r.student_id].append(r)

        total_rows = len(cur_rows)
        mapped_rows = sum(1 for r in cur_rows if not r.is_stub)
        primary_rows = [r for r in cur_rows if r.sub_type in PRIMARY_SUBTYPES]
        primary_total = len(primary_rows)
        primary_mapped = sum(1 for r in primary_rows if not r.is_stub)

        no_completed = 0
        only_non_gpa = 0
        for s_rows in by_student.values():
            graded = [r for r in s_rows if r.grade is not None]
            if not graded:
                no_completed += 1
            elif not any(r.counts_in_gpa or r.is_passing for r in graded):
                only_non_gpa += 1

        # Determine confirmed study plan using representative profile fields.
        plan_info: StudyPlanInfo | None = None
        if cur_rows:
            sample = cur_rows[0]
            plan_info = resolve_study_plan(
                sample.curriculum,
                sample.program,
                sample.department,
                plan_by_program_code,
            )
        else:
            plan_info = resolve_study_plan(cur, None, None, plan_by_program_code)

        # Unknown grades: authoritative when raw_unknown_grades is provided from
        # --xlsx; otherwise check DB rows (which will normally be empty due to FK)
        # and mark unknown_grades=None so the report renders N/A.
        cur_unknown: dict[str, int] | None
        if raw_unknown_grades is not None:
            cur_unknown = dict(sorted(raw_unknown_grades.get(cur, {}).items()))
            for g, cnt in cur_unknown.items():
                all_unknown_grades[g] += cnt
        else:
            db_unknown = Counter(
                r.grade
                for r in cur_rows
                if r.grade is not None and r.grade not in known_grades
            )
            if db_unknown:
                cur_unknown = dict(sorted(db_unknown.items()))
                for g, cnt in cur_unknown.items():
                    all_unknown_grades[g] += cnt
            else:
                cur_unknown = None

        curriculum_reports.append(
            CurriculumCoverage(
                curriculum=cur,
                students=len(by_student),
                total_rows=total_rows,
                mapped_rows=mapped_rows,
                primary_total_rows=primary_total,
                primary_mapped_rows=primary_mapped,
                unmapped_codes=_compute_unmapped(cur_rows, decision_map),
                unknown_grades=cur_unknown,
                multi_credit_courses=_compute_multi_credit(cur_rows),
                students_no_completed_term=no_completed,
                students_only_non_gpa_grades=only_non_gpa,
                confirmed_study_plan=plan_info,
            )
        )

    curriculum_reports.sort(key=lambda c: (-c.students, c.curriculum))
    total_students = len({r.student_id for r in rows})
    total_rows = len(rows)
    total_mapped = sum(1 for r in rows if not r.is_stub)

    return CoverageReport(
        curricula=tuple(curriculum_reports),
        total_students=total_students,
        total_rows=total_rows,
        total_mapped_rows=total_mapped,
        unmapped_codes=_compute_unmapped(rows, decision_map),
        multi_credit_courses=_compute_multi_credit(rows),
        unknown_grades_audited=raw_unknown_grades is not None,
        unknown_grades_by_value=dict(sorted(all_unknown_grades.items())),
        excluded_seed_demo_range=excluded_seed_demo_range,
    )


# --------------------------------------------------------------------------- #
# Raw workbook unknown-grade audit (--xlsx)
# --------------------------------------------------------------------------- #
def audit_xlsx_unknown_grades(
    xlsx_path: Path,
    known_grades: set[str],
    *,
    sheet_name: str | None = None,
) -> tuple[dict[str, dict[str, int]], int]:
    """Scan raw workbook rows for grades missing from ``known_grades``.

    Returns ``({curriculum: {grade: count}}, total_data_rows)``.
    """
    import openpyxl

    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        if sheet_name:
            ws = wb[sheet_name]
        else:
            ws = wb.worksheets[0]
            for candidate in wb.worksheets:
                row_idx, _ = _find_header_row(candidate)
                if row_idx is not None:
                    ws = candidate
                    break

        header_idx, header_map = _find_header_row(ws)
        if header_idx is None:
            raise ValueError(f"could not locate header row in {xlsx_path}")

        grade_col = header_map.get("Grade")
        cur_col = header_map.get("Curriculum")
        sid_col = header_map.get("Student ID")

        unknown: dict[str, Counter[str]] = defaultdict(Counter)
        total_rows = 0
        for row_idx, cells in enumerate(ws.iter_rows(values_only=True), start=1):
            if row_idx <= header_idx:
                continue
            if sid_col is not None and (
                sid_col >= len(cells) or cells[sid_col] is None
            ):
                continue
            total_rows += 1
            if grade_col is None or grade_col >= len(cells):
                continue
            raw_grade = cells[grade_col]
            if raw_grade is None or not str(raw_grade).strip():
                continue
            grade_str = str(raw_grade).strip().upper()
            if grade_str not in known_grades:
                cur_val = (
                    str(cells[cur_col]).strip()
                    if cur_col is not None
                    and cur_col < len(cells)
                    and cells[cur_col] not in (None, "")
                    else "(unknown)"
                )
                unknown[cur_val][grade_str] += 1
        return {k: dict(v) for k, v in unknown.items()}, total_rows
    finally:
        wb.close()


# --------------------------------------------------------------------------- #
# Demo-student selector (8-10 students covering all required cases)
# --------------------------------------------------------------------------- #
def _matches_curriculum_pattern(
    pattern: re.Pattern[str],
    curriculum: str | None,
    program: str | None,
    department: str | None,
) -> bool:
    for value in (curriculum, program, department):
        if value and pattern.search(value.strip().upper()):
            return True
    return False


def _student_cases(
    rows: Sequence[EnrollmentSnapshotRow],
    plan_by_program_code: Mapping[str, StudyPlanInfo],
) -> tuple[set[str], bool]:
    """Return ``(cases_set, has_cross_term_repeat)`` for one student's rows."""
    cases: set[str] = set()
    sample = rows[0]

    # 1. repeat: >=2 GPA-counting attempts of the same (course_id, sub_type)
    gpa_attempts_by_key: dict[tuple[int, str], list[str]] = defaultdict(list)
    for r in rows:
        if r.counts_in_gpa:
            gpa_attempts_by_key[(r.course_id, r.sub_type)].append(r.term_id)
    has_cross_term_repeat = any(
        len(set(terms)) >= 2 for terms in gpa_attempts_by_key.values()
    )
    if has_cross_term_repeat or any(
        len(terms) >= 2 for terms in gpa_attempts_by_key.values()
    ):
        cases.add("repeat")

    # 2. withdrawal
    if any(r.grade in WITHDRAWAL_GRADES for r in rows):
        cases.add("withdrawal")

    # 3. transfer
    if any(r.is_transfer or r.grade == "TR" for r in rows):
        cases.add("transfer")

    # 4. zero_credit (credit-based, no hardcoded ENGL 001-003)
    credits_by_term_course: dict[tuple[str, int], Decimal] = defaultdict(
        lambda: Decimal("0")
    )
    has_zero_primary = False
    for r in rows:
        credits_by_term_course[(r.term_id, r.course_id)] += r.credits
        if r.sub_type in PRIMARY_SUBTYPES and r.credits == 0:
            has_zero_primary = True
    if has_zero_primary or any(total == 0 for total in credits_by_term_course.values()):
        cases.add("zero_credit")

    # 5. only_fall_2026 (strictly 2026FALL and all rows ungraded)
    if all(r.term_id == "2026FALL" and r.grade is None for r in rows):
        cases.add("only_fall_2026")

    # 6 & 7. AI / Biomedical Informatics student (token-level match)
    if _matches_curriculum_pattern(
        _AI_TOKEN_RE, sample.curriculum, sample.program, sample.department
    ):
        cases.add("ai_student")
    if _matches_curriculum_pattern(
        _BI_TOKEN_RE, sample.curriculum, sample.program, sample.department
    ):
        cases.add("bi_student")

    # 8. typical_cs: CS curriculum with confirmed plan, >=2 completed terms, passing grades
    plan = resolve_study_plan(
        sample.curriculum, sample.program, sample.department, plan_by_program_code
    )
    completed_terms = {r.term_id for r in rows if r.grade is not None}
    has_passing = any(r.is_passing for r in rows)
    is_cs = _matches_curriculum_pattern(
        _CS_TOKEN_RE, sample.curriculum, sample.program, sample.department
    )
    if (
        is_cs
        and plan is not None
        and len(completed_terms) >= 2
        and has_passing
        and "only_fall_2026" not in cases
    ):
        cases.add("typical_cs")

    return cases, has_cross_term_repeat


def select_demo_students(
    rows: Sequence[EnrollmentSnapshotRow],
    plan_by_program_code: Mapping[str, StudyPlanInfo],
    *,
    target_min: int = 8,
    target_max: int = 10,
) -> tuple[list[DemoStudentSelection], list[str]]:
    """Select 8-10 deterministic demo students covering all required edge cases.

    Returns ``(selected_students, uncovered_cases)``.
    """
    by_student: dict[int, list[EnrollmentSnapshotRow]] = defaultdict(list)
    for r in rows:
        by_student[r.student_id].append(r)

    profiles: dict[int, tuple[set[str], bool, DemoStudentSelection]] = {}
    for sid, s_rows in sorted(by_student.items()):
        cases, cross_term_repeat = _student_cases(s_rows, plan_by_program_code)
        sample = s_rows[0]
        selection = DemoStudentSelection(
            student_id=sid,
            curriculum=_curriculum_label(sample),
            department=sample.department,
            terms=len({r.term_id for r in s_rows}),
            rows=len(s_rows),
            cases=tuple(sorted(cases)),
        )
        profiles[sid] = (cases, cross_term_repeat, selection)

    chosen_ids: list[int] = []
    chosen_set: set[int] = set()
    uncovered: list[str] = []

    # Pick one clean exemplar per required case in priority order.
    for case in REQUIRED_DEMO_CASES:
        candidates = [
            sid
            for sid, (cases, _, _) in profiles.items()
            if case in cases and sid not in chosen_set
        ]
        if not candidates:
            # Check if an already-selected student covers it.
            if any(case in profiles[sid][0] for sid in chosen_ids):
                continue
            uncovered.append(case)
            continue

        def _score(sid: int, _case: str = case) -> tuple[int, int, int, int]:
            cases, cross_term_repeat, sel = profiles[sid]
            prefer_cross = 0 if (_case == "repeat" and cross_term_repeat) else 1
            if _case == "typical_cs":
                # Prefer a clean mid/upper-division CS student without extreme anomalies.
                extra_edge = len(cases - {"typical_cs"})
                return (extra_edge, -sel.terms, -sel.rows, sid)
            if _case == "only_fall_2026":
                return (len(cases), -sel.rows, 0, sid)
            return (prefer_cross, len(cases), -sel.terms, sid)

        best = min(candidates, key=_score)
        chosen_ids.append(best)
        chosen_set.add(best)
        if len(chosen_ids) >= target_max:
            break

    # Pad to target_min (if dataset has enough students) using clean exemplars.
    if len(chosen_ids) < target_min:
        remaining = [sid for sid in profiles if sid not in chosen_set]
        remaining.sort(
            key=lambda sid: (
                0 if "typical_cs" in profiles[sid][0] else 1,
                -profiles[sid][2].terms,
                sid,
            )
        )
        for sid in remaining[: target_min - len(chosen_ids)]:
            chosen_ids.append(sid)
            chosen_set.add(sid)

    return [profiles[sid][2] for sid in chosen_ids], uncovered


# --------------------------------------------------------------------------- #
# Markdown rendering (strictly ID-free)
# --------------------------------------------------------------------------- #
def _format_decimal(value: Decimal) -> str:
    norm = value.normalize()
    text = format(norm, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def render_markdown(
    report: CoverageReport,
    *,
    command: str = DEFAULT_REPRO_COMMAND,
    demo_case_coverage: Mapping[str, bool] | None = None,
) -> str:
    """Render the aggregate coverage report as Markdown (zero student IDs)."""
    lines: list[str] = []
    lines.append("# Dashboard Data Coverage & Quality Report (Task 2.14)")
    lines.append("")
    lines.append(
        "> Aggregate report over the imported student records. "
        "**No student IDs** are included in this document."
    )
    lines.append("")

    # Summary metadata table
    lines.append("## Summary")
    lines.append("")
    lines.append("| Field | Value |")
    lines.append("| --- | --- |")
    lines.append(f"| Total students | **{report.total_students:,}** |")
    lines.append(f"| Total enrollment rows | **{report.total_rows:,}** |")
    lines.append(
        f"| Catalog-mapped rows | **{report.total_mapped_rows:,} / {report.total_rows:,}** "
        f"({report.total_mapped_pct:.2f}%) |"
    )
    lines.append(f"| Unmapped (stub) course codes | **{len(report.unmapped_codes)}** |")
    if report.unknown_grades_audited:
        unknown_total = sum(report.unknown_grades_by_value.values())
        lines.append(
            f"| Unknown grade values (raw `.xlsx` audit) | **{unknown_total}** |"
        )
    else:
        lines.append(
            "| Unknown grade values | N/A (DB-only; pass `--xlsx` to audit raw grades) |"
        )
    lines.append(
        f"| Multi-credit `(course, sub_type)` pairs | **{len(report.multi_credit_courses)}** |"
    )
    if report.excluded_seed_demo_range is not None:
        lo, hi = report.excluded_seed_demo_range
        lines.append(f"| Synthetic `seed_demo` filter | Excluded IDs `{lo}`–`{hi}` |")
    lines.append(f"| Reproduce command | `{command}` |")
    lines.append("")

    # Per-curriculum coverage table
    lines.append("## Coverage by Curriculum")
    lines.append("")
    lines.append(
        "| Curriculum | Students | Rows | Catalog Mapped | Primary Mapped | "
        "Unmapped Codes | Unknown Grades | Multi-Credit Courses | "
        "No Completed Term | Confirmed Study Plan |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- |")
    for c in report.curricula:
        if c.unknown_grades is None:
            unk_str = "N/A"
        elif not c.unknown_grades:
            unk_str = "0"
        else:
            unk_str = ", ".join(f"`{g}` ({n})" for g, n in c.unknown_grades.items())

        if c.confirmed_study_plan is not None:
            plan_str = (
                f"Yes (`{c.confirmed_study_plan.program_code}` "
                f"{c.confirmed_study_plan.catalog_year}, "
                f"{c.confirmed_study_plan.track_count} track(s))"
            )
        else:
            plan_str = "No"

        lines.append(
            f"| `{c.curriculum}` | {c.students:,} | {c.total_rows:,} | "
            f"{c.mapped_pct:.1f}% ({c.mapped_rows:,}/{c.total_rows:,}) | "
            f"{c.primary_mapped_pct:.1f}% | {len(c.unmapped_codes)} | "
            f"{unk_str} | {len(c.multi_credit_courses)} | "
            f"{c.students_no_completed_term:,} | {plan_str} |"
        )
    lines.append("")
    lines.append(
        "_Notes: **Catalog Mapped** counts rows whose course exists in the loaded bylaws "
        "catalog (`courses.is_stub = FALSE`). **Primary Mapped** restricts to credit-bearing "
        "components (`LECT`, `PRAC`, `PROJ`). **No Completed Term** counts students whose "
        "enrollments are all ungraded (`grade IS NULL`, e.g. Fall 2026-only students)._"
    )
    only_non_gpa_notes = [
        f"`{c.curriculum}`: {c.students_only_non_gpa_grades}"
        for c in report.curricula
        if c.students_only_non_gpa_grades > 0
    ]
    if only_non_gpa_notes:
        lines.append("")
        lines.append(
            "_Additional footnote — students with only non-GPA / non-passing grades "
            "(e.g. `W`/`WP`/`I` only, `cum_gpa IS NULL`): "
            + ", ".join(only_non_gpa_notes)
            + "._"
        )
    lines.append("")

    # Unmapped course codes & decisions
    lines.append("## Unmapped Course Codes & Decisions")
    lines.append("")
    if not report.unmapped_codes:
        lines.append(
            "All enrollment course codes map to the catalog (0 unmapped codes)."
        )
    else:
        lines.append(
            "| Canonical Code | Raw Export Spelling(s) | Rows | Curricula | Decision | Reason |"
        )
        lines.append("| --- | --- | ---: | --- | --- | --- |")
        for u in report.unmapped_codes:
            raws = ", ".join(f"`{code}`" for code in u.raw_codes)
            curs = ", ".join(f"`{cur}`" for cur in u.curricula)
            lines.append(
                f"| `{u.canonical_code}` | {raws} | {u.row_count:,} | {curs} | "
                f"{u.decision} | {u.reason or '—'} |"
            )
    lines.append("")

    # Unknown grades
    lines.append("## Unknown Grade Values")
    lines.append("")
    if not report.unknown_grades_audited:
        lines.append(
            "Not audited in DB-only mode (`enrollments.grade` enforces a foreign key to "
            "`grade_scale`). Re-run with `--xlsx` to inspect raw workbook grades."
        )
    elif not report.unknown_grades_by_value:
        lines.append(
            "None — every non-empty grade value in the workbook exists in `grade_scale`."
        )
    else:
        lines.append("| Grade | Rows |")
        lines.append("| --- | ---: |")
        for g, cnt in report.unknown_grades_by_value.items():
            lines.append(f"| `{g}` | {cnt:,} |")
    lines.append("")

    # Multi-credit courses
    lines.append("## Courses with Multiple Credit Values")
    lines.append("")
    lines.append(
        "_Grouped by `(canonical_code, sub_type)` so expected Lecture (`3 cr`) vs "
        "Lab/Tutorial (`0 cr`) component splits are excluded._"
    )
    lines.append("")
    if not report.multi_credit_courses:
        lines.append("None — every `(course, sub_type)` uses a single credit value.")
    else:
        lines.append("| Canonical Code | Sub-Type | Observed Credits | Rows |")
        lines.append("| --- | --- | --- | ---: |")
        for m in report.multi_credit_courses:
            vals = ", ".join(_format_decimal(v) for v in m.credit_values)
            lines.append(
                f"| `{m.canonical_code}` | `{m.sub_type}` | {vals} | {m.row_count:,} |"
            )
    lines.append("")

    # Demo-student case checklist (strictly ID-free)
    if demo_case_coverage is not None:
        lines.append("## Demo-Student Edge-Case Coverage")
        lines.append("")
        lines.append(
            "_Selected student IDs are kept outside Git (local environment file / team notes)._"
        )
        lines.append("")
        lines.append("| Edge Case | Covered |")
        lines.append("| --- | --- |")
        for case in REQUIRED_DEMO_CASES:
            covered = demo_case_coverage.get(case, False)
            lines.append(f"| `{case}` | {'Yes' if covered else 'No'} |")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_demo_env(
    selected: Sequence[DemoStudentSelection],
    uncovered: Sequence[str],
) -> str:
    """Format selected demo students as an env file (to be stored outside Git)."""
    lines = [
        "# Demo student IDs for Smart Campus dashboard testing (DO NOT COMMIT TO GIT)",
        f"# Selected {len(selected)} students covering required Task 2.14 edge cases.",
    ]
    if uncovered:
        lines.append(f"# WARNING — uncovered cases: {', '.join(uncovered)}")
    for idx, s in enumerate(selected, start=1):
        sid = str(s.student_id).zfill(9)
        cases = ", ".join(s.cases) if s.cases else "general"
        lines.append(
            f"# {idx}. {sid} | curriculum={s.curriculum} | terms={s.terms} | "
            f"rows={s.rows} | cases=[{cases}]"
        )
    all_ids = ",".join(str(s.student_id).zfill(9) for s in selected)
    lines.append(f'DEMO_STUDENT_IDS="{all_ids}"')
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Database loader (read-only)
# --------------------------------------------------------------------------- #
async def fetch_from_db(
    pool: Any,
    *,
    include_seed_demo: bool = False,
) -> tuple[list[EnrollmentSnapshotRow], set[str], dict[str, StudyPlanInfo]]:
    """Fetch enrollment rows, known grades, and confirmed degree plans from Postgres."""
    where_clause = (
        ""
        if include_seed_demo
        else f"WHERE s.student_id NOT BETWEEN {SEED_DEMO_MIN_ID} AND {SEED_DEMO_MAX_ID}"
    )

    enrollment_records = await pool.fetch(f"""
        SELECT
            e.student_id,
            s.curriculum,
            s.program,
            s.department,
            e.term_id,
            t.term_order,
            e.course_id,
            e.course_code,
            c.canonical_code,
            c.is_stub,
            e.sub_type,
            e.credits,
            e.grade,
            COALESCE(gs.counts_in_gpa, FALSE) AS counts_in_gpa,
            COALESCE(gs.is_passing, FALSE) AS is_passing,
            (e.is_transfer OR COALESCE(e.grade, '') = 'TR') AS is_transfer
        FROM enrollments e
        JOIN students s ON s.student_id = e.student_id
        JOIN terms t ON t.term_id = e.term_id
        JOIN courses c ON c.course_id = e.course_id
        LEFT JOIN grade_scale gs ON gs.grade = e.grade
        {where_clause}
        ORDER BY e.student_id, t.term_order, e.enrollment_id
        """)

    rows = [
        EnrollmentSnapshotRow(
            student_id=int(r["student_id"]),
            curriculum=r["curriculum"],
            program=r["program"],
            department=r["department"],
            term_id=str(r["term_id"]),
            term_order=int(r["term_order"]),
            course_id=int(r["course_id"]),
            course_code=str(r["course_code"]),
            canonical_code=str(r["canonical_code"]),
            is_stub=bool(r["is_stub"]),
            sub_type=str(r["sub_type"]),
            credits=Decimal(str(r["credits"])),
            grade=str(r["grade"]) if r["grade"] is not None else None,
            counts_in_gpa=bool(r["counts_in_gpa"]),
            is_passing=bool(r["is_passing"]),
            is_transfer=bool(r["is_transfer"]),
        )
        for r in enrollment_records
    ]

    grade_rows = await pool.fetch("SELECT grade FROM grade_scale")
    known_grades = {str(r["grade"]).strip().upper() for r in grade_rows}

    plan_rows = await pool.fetch("""
        SELECT
            UPPER(p.code) AS program_code,
            UPPER(p.name) AS program_name,
            MAX(dp.catalog_year) AS catalog_year,
            COUNT(DISTINCT dp.plan_id) AS track_count,
            COUNT(dr.requirement_id) AS requirement_count
        FROM programs p
        JOIN degree_plans dp ON dp.program_id = p.program_id
        JOIN degree_requirements dr ON dr.plan_id = dp.plan_id
        GROUP BY UPPER(p.code), UPPER(p.name)
        HAVING COUNT(dr.requirement_id) > 0
        """)
    plan_by_program_code: dict[str, StudyPlanInfo] = {}
    for r in plan_rows:
        info = StudyPlanInfo(
            program_code=str(r["program_code"]),
            catalog_year=str(r["catalog_year"]),
            track_count=int(r["track_count"]),
            requirement_count=int(r["requirement_count"]),
        )
        plan_by_program_code[str(r["program_code"])] = info
        if r["program_name"]:
            plan_by_program_code[str(r["program_name"])] = info

    return rows, known_grades, plan_by_program_code


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scripts.dashboard_coverage_report",
        description="Generate an aggregate dashboard data coverage & quality report.",
    )
    p.add_argument(
        "--xlsx",
        type=Path,
        default=None,
        help="Optional source .xlsx workbook to audit raw unknown grade values.",
    )
    p.add_argument(
        "--sheet",
        default=None,
        help="Optional worksheet name when --xlsx is provided.",
    )
    p.add_argument(
        "--decisions",
        type=Path,
        default=None,
        help=f"Optional CSV of unmapped-code decisions (default: {DEFAULT_DECISIONS_PATH}).",
    )
    p.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write the aggregate Markdown report to this file (default: stdout).",
    )
    p.add_argument(
        "--select-demo",
        action="store_true",
        help="Select 8-10 demo students covering all required edge cases.",
    )
    p.add_argument(
        "--demo-out",
        type=Path,
        default=None,
        help="Write selected demo student IDs to this file outside Git (default: stdout).",
    )
    p.add_argument(
        "--include-seed-demo",
        action="store_true",
        help="Include synthetic seed_demo students (990000001-990000099).",
    )
    return p


async def _run(args: argparse.Namespace) -> int:
    from app.core.config import settings
    from app.ingestion.store import create_pool

    assert settings.DATABASE_URL is not None, "DATABASE_URL must be configured"
    pool = await create_pool(settings.DATABASE_URL)
    try:
        rows, known_grades, plan_by_program_code = await fetch_from_db(
            pool, include_seed_demo=args.include_seed_demo
        )
    finally:
        await pool.close()

    raw_unknown: dict[str, dict[str, int]] | None = None
    if args.xlsx is not None:
        if not args.xlsx.is_file():
            logger.error("workbook not found: %s", args.xlsx)
            return 2
        raw_unknown, _ = audit_xlsx_unknown_grades(
            args.xlsx, known_grades, sheet_name=args.sheet
        )

    decisions = load_unmapped_decisions(args.decisions)
    excluded_range = (
        None if args.include_seed_demo else (SEED_DEMO_MIN_ID, SEED_DEMO_MAX_ID)
    )
    report = compute_coverage_report(
        rows,
        known_grades,
        plan_by_program_code,
        raw_unknown_grades=raw_unknown,
        decisions=decisions,
        excluded_seed_demo_range=excluded_range,
    )

    selected, uncovered = select_demo_students(rows, plan_by_program_code)
    demo_case_coverage = {case: case not in uncovered for case in REQUIRED_DEMO_CASES}

    if args.select_demo:
        env_text = render_demo_env(selected, uncovered)
        if args.demo_out is not None:
            args.demo_out.parent.mkdir(parents=True, exist_ok=True)
            args.demo_out.write_text(env_text, encoding="utf-8")
            print(f"Wrote {len(selected)} demo student IDs to {args.demo_out}")
        else:
            print(env_text, end="")
        if not args.output:
            return 0

    markdown = render_markdown(
        report,
        command=DEFAULT_REPRO_COMMAND,
        demo_case_coverage=demo_case_coverage,
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(markdown, encoding="utf-8")
        print(f"Wrote aggregate coverage report to {args.output}")
    else:
        print(markdown, end="")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
