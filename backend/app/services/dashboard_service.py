"""Service layer for the chart-ready student academic dashboard (Task 7.3)."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional, Sequence, cast

from app.api.deps.identity import mask_student_id
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.student_records_repository import (
    DashboardEnrollmentRow,
    DashboardTermRecord,
    PostgresStudentRecordsRepository,
    StudentRecordsRepository,
)
from app.schemas.dashboard import (
    CategoryStatus,
    CurrentCourseSchema,
    DashboardResponse,
    DashboardStudentSchema,
    DashboardSummarySchema,
    DashboardTermSchema,
    DegreeProgressCategorySchema,
    DegreeProgressSchema,
    InternshipEligibilitySchema,
    InternshipReasonSchema,
    StandingSchema,
    TermSeason,
)
from app.services.degree_audit import DegreeAudit, RequirementResult
from app.services.rules import (
    InternshipRule,
    evaluate_internship_eligibility,
    evaluate_standing,
)

logger = logging.getLogger(__name__)

_ZERO = Decimal("0")

# Deterministic component priority when collapsing multiple components of one
# course in a term (credit-bearing always wins first, then sub_type rank).
_SUBTYPE_RANK: dict[str, int] = {
    "LECT": 0,
    "PROJ": 1,
    "PRAC": 2,
    "LAB": 3,
    "TUT": 4,
}

# Canonical display order for grade_distribution keys.
_GRADE_ORDER: tuple[str, ...] = (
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
)
_GRADE_RANK: dict[str, int] = {g: idx for idx, g in enumerate(_GRADE_ORDER)}


class StudentNotFoundError(AppError):
    """Raised when the authenticated student ID has no record in ``students``."""

    status_code = 404
    code = "student_not_found"
    message = "Student record not found."


def _num(value: Decimal) -> float:
    return round(float(value), 2)


def _opt(value: Optional[Decimal]) -> Optional[float]:
    return None if value is None else _num(value)


def _component_priority(row: DashboardEnrollmentRow) -> tuple[int, int, int]:
    """Smaller tuple wins: credit-bearing first, then sub_type rank, then latest row."""
    return (
        0 if row.credits > _ZERO else 1,
        _SUBTYPE_RANK.get(row.sub_type, 99),
        -row.enrollment_id,
    )


def _build_terms(terms: Sequence[DashboardTermRecord]) -> list[DashboardTermSchema]:
    out: list[DashboardTermSchema] = []
    for t in terms:
        in_progress = t.graded_rows == 0
        attempted = (
            _ZERO if in_progress else max(t.attempted - t.in_progress_credits, _ZERO)
        )
        out.append(
            DashboardTermSchema(
                year=t.year,
                term=cast(TermSeason, t.season),
                term_id=t.term_id,
                term_gpa=_opt(t.term_gpa),
                cum_gpa=_opt(t.cum_gpa),
                credits_earned=_num(t.earned),
                credits_attempted=_num(attempted),
                credits_in_progress=_num(t.in_progress_credits),
                status="in_progress" if in_progress else "complete",
            )
        )
    return out


def _build_grade_distribution(
    enrollments: Sequence[DashboardEnrollmentRow],
) -> dict[str, int]:
    """Count graded course attempts (one count per ``(term_id, course_id)``)."""
    by_term_course: dict[tuple[str, int], list[DashboardEnrollmentRow]] = defaultdict(
        list
    )
    for row in enrollments:
        if row.grade is not None:
            by_term_course[(row.term_id, row.course_id)].append(row)

    counts: Counter[str] = Counter()
    for group in by_term_course.values():
        rep = min(group, key=_component_priority)
        if rep.grade is not None:
            counts[rep.grade] += 1

    ordered_keys = sorted(
        counts.keys(),
        key=lambda g: (_GRADE_RANK.get(g, len(_GRADE_ORDER)), g),
    )
    return {g: counts[g] for g in ordered_keys}


def _build_current_courses(
    terms: Sequence[DashboardTermRecord],
    enrollments: Sequence[DashboardEnrollmentRow],
) -> list[CurrentCourseSchema]:
    """Collapse in-progress rows so each course counts once per term."""
    in_progress_term_ids = {t.term_id for t in terms if t.graded_rows == 0}
    grouped: dict[tuple[str, int], list[DashboardEnrollmentRow]] = defaultdict(list)
    for row in enrollments:
        if row.grade is None and (
            row.term_id in in_progress_term_ids or row.credits > _ZERO
        ):
            grouped[(row.term_id, row.course_id)].append(row)

    entries: list[tuple[int, str, CurrentCourseSchema]] = []
    for (term_id, _course_id), group in grouped.items():
        # Deduplicate per sub_type (latest enrollment_id wins) before summing credits.
        latest_by_sub: dict[str, DashboardEnrollmentRow] = {}
        for row in group:
            prev = latest_by_sub.get(row.sub_type)
            if prev is None or row.enrollment_id > prev.enrollment_id:
                latest_by_sub[row.sub_type] = row

        total_credits = sum((r.credits for r in latest_by_sub.values()), _ZERO)
        rep = min(latest_by_sub.values(), key=_component_priority)
        entries.append(
            (
                rep.term_order,
                rep.course_code,
                CurrentCourseSchema(
                    course_code=rep.course_code,
                    title=rep.course_title,
                    credits=_num(total_credits),
                    term_id=term_id,
                ),
            )
        )

    entries.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in entries]


def _aggregate_category_status(
    items: Sequence[RequirementResult], earned: Decimal
) -> CategoryStatus:
    statuses = [r.status for r in items]
    if any(s == "review" for s in statuses):
        return "review"
    if statuses and all(s == "satisfied" for s in statuses):
        return "satisfied"
    if any(s in {"satisfied", "partial"} for s in statuses) or earned > _ZERO:
        return "partial"
    return "unmet"


def _build_degree_progress(
    audit: Optional[DegreeAudit],
    unavailable_reason: Optional[str],
) -> DegreeProgressSchema:
    if audit is None:
        return DegreeProgressSchema(
            available=False,
            reason=unavailable_reason
            or "No confirmed degree plan is loaded for this curriculum.",
        )

    by_category: dict[str, list[RequirementResult]] = defaultdict(list)
    for req in audit.requirements:
        cat = req.category or "other"
        by_category[cat].append(req)

    categories: list[DegreeProgressCategorySchema] = []
    for cat, reqs in by_category.items():
        req_credits = sum((r.required_credits for r in reqs), _ZERO)
        earned = sum((r.earned_credits for r in reqs), _ZERO)
        remaining = sum((r.missing_credits for r in reqs), _ZERO)
        categories.append(
            DegreeProgressCategorySchema(
                category=cat,
                required_credits=_num(req_credits),
                earned_credits=_num(earned),
                remaining_credits=_num(remaining),
                status=_aggregate_category_status(reqs, earned),
            )
        )

    return DegreeProgressSchema(
        available=True,
        reason=None,
        program_code=audit.program_code,
        catalog_year=audit.catalog_year,
        total_required_credits=_num(audit.total_required),
        total_earned_credits=_num(audit.total_earned),
        categories=categories,
    )


class DashboardService:
    """Computes the chart-ready student academic dashboard from repository data."""

    def __init__(
        self,
        repository: StudentRecordsRepository,
        *,
        settings: Optional[Settings] = None,
        internship_rules: Optional[Mapping[str, InternshipRule]] = None,
        standing_rule_defined: bool = True,
    ) -> None:
        self._repo = repository
        self._settings = settings or get_settings()
        self._internship_rules = internship_rules
        self._standing_rule_defined = standing_rule_defined

    async def get_dashboard(self, student_id: str) -> DashboardResponse:
        """Build the chart-ready ``DashboardResponse`` for ``student_id``."""
        snapshot = await self._repo.get_dashboard_snapshot(student_id)
        if snapshot is None:
            logger.info("dashboard: student %s not found", mask_student_id(student_id))
            raise StudentNotFoundError()

        standing_eval = evaluate_standing(
            snapshot.cum_gpa,
            snapshot.curriculum,
            rule_defined=self._standing_rule_defined,
        )
        internship_eval = evaluate_internship_eligibility(
            snapshot.credits_earned,
            snapshot.cum_gpa,
            snapshot.curriculum,
            rules_by_curriculum=self._internship_rules,
        )

        terms = _build_terms(snapshot.terms)
        grade_distribution = _build_grade_distribution(snapshot.enrollments)
        current_courses = _build_current_courses(snapshot.terms, snapshot.enrollments)
        degree_progress = _build_degree_progress(
            snapshot.degree_audit,
            snapshot.degree_progress_unavailable_reason,
        )

        credits_attempted = max(
            snapshot.cum_attempted - snapshot.credits_in_progress, _ZERO
        )

        logger.info(
            "dashboard: student %s, %d terms, %d current_courses, degree_progress=%s",
            mask_student_id(student_id),
            len(terms),
            len(current_courses),
            degree_progress.available,
        )

        return DashboardResponse(
            student=DashboardStudentSchema(
                curriculum=snapshot.curriculum,
                department=snapshot.department,
            ),
            summary=DashboardSummarySchema(
                cumulative_gpa=_opt(snapshot.cum_gpa),
                credits_earned=_num(snapshot.credits_earned),
                credits_attempted=_num(credits_attempted),
                credits_in_progress=_num(snapshot.credits_in_progress),
                gpa_basis=snapshot.gpa_basis,
            ),
            current_term=snapshot.current_term,
            terms=terms,
            grade_distribution=grade_distribution,
            current_courses=current_courses,
            degree_progress=degree_progress,
            standing=StandingSchema(
                status=standing_eval.status,
                rule_reference=standing_eval.rule_reference,
            ),
            internship_eligibility=InternshipEligibilitySchema(
                eligible=internship_eval.eligible,
                reasons=[
                    InternshipReasonSchema(code=r.code, message=r.message)
                    for r in internship_eval.reasons
                ],
                rule_reference=internship_eval.rule_reference,
            ),
            data_source=snapshot.data_source,
            demo_mode=(self._settings.AUTH_MODE == "dev"),
            data_as_of=snapshot.data_as_of,
            generated_at=datetime.now(timezone.utc),
        )


def build_dashboard_service(
    db: Any, settings: Optional[Settings] = None
) -> DashboardService:
    """Construct the default ``DashboardService`` backed by ``PostgresStudentRecordsRepository``."""
    return DashboardService(
        PostgresStudentRecordsRepository(db),
        settings=settings,
    )
