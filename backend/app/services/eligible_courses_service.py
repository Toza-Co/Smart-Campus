"""Service layer for ``GET /api/v1/students/me/eligible-courses`` (Task 7.3 Part A2)."""

from __future__ import annotations

from typing import List, Optional, Sequence

import asyncpg

from app.db.eligible_courses_repository import (
    BulkEligibilitySnapshot,
    CatalogCourseRow,
    EligibleCoursesRepository,
)
from app.schemas.eligible_courses import (
    ConditionalCourseItem,
    EligibleCourseItem,
    EligibleCoursesResponse,
)
from app.services.dashboard_service import StudentNotFoundError
from app.services.degree_audit import (
    RequirementPattern,
    course_identity,
    identity_prefix,
    parse_course_code,
)
from app.services.prereq_eligibility import PrereqCondition, PrereqEdge, is_eligible

_NON_COURSE_REASON_MAP = {
    "placement_test": "PLACEMENT",
    "advisor_approval": "APPROVAL",
    "instructor_approval": "APPROVAL",
    "program_restriction": "PROGRAM_RESTRICTION",
    "other": "OTHER",
}


def _map_review_reasons(
    review_conditions: Sequence[str],
    *,
    condition: Optional[PrereqCondition],
    placement_gated: bool,
) -> List[str]:
    """Map ``prereq_eligibility`` review condition tokens to API reason codes."""
    reasons: List[str] = []

    def _add(code: str) -> None:
        if code not in reasons:
            reasons.append(code)

    if placement_gated:
        _add("PLACEMENT")

    for token in review_conditions:
        if token.startswith("standing"):
            _add("CLASS_STANDING")
        elif token.startswith("credits"):
            _add("MIN_CREDITS")
        elif token.startswith("non-course"):
            alt = condition.non_course_alternative if condition is not None else None
            _add(_NON_COURSE_REASON_MAP.get(alt or "", "OTHER"))
        else:
            _add("OTHER")

    return reasons


def _matches_any_pattern(
    course_code: str, patterns: Sequence[RequirementPattern]
) -> bool:
    """Return True if ``course_code`` matches any degree requirement pattern."""
    if not patterns:
        return False
    parsed = parse_course_code(course_identity(course_code))
    if parsed is None:
        return False
    prefix = identity_prefix(parsed.prefix)
    level = int(parsed.number)
    for pattern in patterns:
        if prefix != identity_prefix(pattern.subject_prefix):
            continue
        if pattern.min_level is not None and level < pattern.min_level:
            continue
        if pattern.max_level is not None and level > pattern.max_level:
            continue
        return True
    return False


def _course_in_degree_plan(
    course: CatalogCourseRow,
    snapshot: BulkEligibilitySnapshot,
) -> Optional[bool]:
    """Determine ``in_degree_plan`` for ``course`` (`None` if no plan exists)."""
    if not snapshot.plan_available:
        return None
    if course.course_id in snapshot.plan_course_ids:
        return True
    return _matches_any_pattern(course.canonical_code, snapshot.plan_patterns)


def _corequisites_for_unmet_groups(
    edges: Sequence[PrereqEdge],
    unmet_groups: Sequence[int],
    snapshot: BulkEligibilitySnapshot,
) -> List[str]:
    """Collect canonical course codes for corequisites needed to satisfy ``unmet_groups``."""
    unmet_set = set(unmet_groups)
    codes: List[str] = []
    for edge in edges:
        if edge.group_id not in unmet_set or edge.type != "corequisite":
            continue
        if (
            edge.requires_course_id in snapshot.completed
            or edge.requires_course_id in snapshot.in_progress_ids
        ):
            continue
        code = snapshot.code_by_id.get(edge.requires_course_id)
        if code and code not in codes:
            codes.append(code)
    return codes


class EligibleCoursesService:
    """Evaluates course eligibility in memory over a bulk-loaded snapshot."""

    def __init__(self, repository: EligibleCoursesRepository) -> None:
        self._repo = repository

    async def get_eligible_courses(
        self,
        student_id: str,
        *,
        include_conditional: bool = True,
        in_plan_only: bool = False,
    ) -> EligibleCoursesResponse:
        """Compute eligible and conditional courses for ``student_id``."""
        snapshot = await self._repo.load_snapshot(student_id)
        if snapshot is None:
            raise StudentNotFoundError()

        eligible_items: List[EligibleCourseItem] = []
        conditional_items: List[ConditionalCourseItem] = []

        for course in snapshot.catalog:
            cid = course.course_id
            if cid in snapshot.completed or cid in snapshot.in_progress_ids:
                continue

            in_plan = _course_in_degree_plan(course, snapshot)
            if in_plan_only and in_plan is not True:
                continue

            edges = snapshot.edges_by_course.get(cid, ())
            conditions = snapshot.conditions_by_course.get(cid)

            base_eval = is_eligible(
                edges,
                snapshot.completed,
                snapshot.in_progress_ids,
                snapshot.grade_points,
                conditions=conditions,
                completed_credits=snapshot.completed_credits,
            )
            if base_eval.unmet_conditions:
                continue

            coreqs_needed: List[str] = []
            if base_eval.unmet_groups:
                potential_concurrent = set(snapshot.in_progress_ids) | {
                    e.requires_course_id
                    for e in edges
                    if e.type == "corequisite"
                    and e.requires_course_id not in snapshot.completed
                }
                with_coreqs = is_eligible(
                    edges,
                    snapshot.completed,
                    potential_concurrent,
                    snapshot.grade_points,
                    conditions=conditions,
                    completed_credits=snapshot.completed_credits,
                )
                if with_coreqs.unmet_groups or with_coreqs.unmet_conditions:
                    has_non_course_alt = any(
                        t.startswith("non-course alternative:")
                        for t in base_eval.review_conditions
                    )
                    if not has_non_course_alt or with_coreqs.unmet_conditions:
                        continue
                else:
                    coreqs_needed = _corequisites_for_unmet_groups(
                        edges, base_eval.unmet_groups, snapshot
                    )

            reasons = _map_review_reasons(
                base_eval.review_conditions,
                condition=conditions,
                placement_gated=(cid in snapshot.placement_gated_ids),
            )
            retake = cid in snapshot.failed_ids
            credits_float = round(float(course.credits), 2)

            if reasons:
                if include_conditional:
                    conditional_items.append(
                        ConditionalCourseItem(
                            course_code=course.canonical_code,
                            title=course.title,
                            credits=credits_float,
                            in_degree_plan=in_plan,
                            retake=retake,
                            corequisites_needed=coreqs_needed,
                            reasons=reasons,
                        )
                    )
            else:
                eligible_items.append(
                    EligibleCourseItem(
                        course_code=course.canonical_code,
                        title=course.title,
                        credits=credits_float,
                        in_degree_plan=in_plan,
                        retake=retake,
                        corequisites_needed=coreqs_needed,
                    )
                )

        return EligibleCoursesResponse(
            plan_available=snapshot.plan_available,
            eligible=eligible_items,
            conditional=conditional_items,
        )


def build_eligible_courses_service(pool: asyncpg.Pool) -> EligibleCoursesService:
    """Construct the default ``EligibleCoursesService`` backed by ``pool``."""
    return EligibleCoursesService(EligibleCoursesRepository(pool))
