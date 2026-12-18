"""Response models for ``GET /api/v1/students/me/degree-audit`` (Task 7.11).

Two shapes, told apart by ``status``:

* ``plan_not_available``: only ``status`` and a short ``message``; no audit
  fields.
* ``satisfied`` / ``partial`` / ``unmet`` / ``review``: the full audit.

Neither shape carries the student ID, name or email.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from app.services.degree_audit import (
    Citation,
    CourseUse,
    DegreeAudit,
    InProgressCourse,
    RequirementResult,
)

AuditStatus = Literal["satisfied", "partial", "unmet", "review"]

PLAN_NOT_AVAILABLE_MESSAGE = (
    "A degree plan is not available for your program yet. "
    "Please contact your academic adviser."
)


def _num(value: Decimal) -> float:
    # Credits have at most two decimals, so a float is exact enough for JSON.
    return float(value)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CitationOut(_Strict):
    source_file: Optional[str] = Field(description="Plan source document.")
    article: Optional[str] = Field(
        description="Bylaws article number; null when the source has none."
    )
    page: Optional[int] = Field(description="Page of the requirement table.")

    @classmethod
    def build(cls, citation: Citation) -> "CitationOut":
        return cls(
            source_file=citation.source_file,
            article=citation.article,
            page=citation.page,
        )


class CourseUseOut(_Strict):
    code: str
    grade: Optional[str]
    credits: float

    @classmethod
    def build(cls, use: CourseUse) -> "CourseUseOut":
        return cls(code=use.code, grade=use.grade, credits=_num(use.credits))


class InProgressOut(_Strict):
    code: str
    title: str
    credits: float
    term_id: str

    @classmethod
    def build(cls, course: InProgressCourse) -> "InProgressOut":
        return cls(
            code=course.code,
            title=course.title,
            credits=_num(course.credits),
            term_id=course.term_id,
        )


class RequirementOut(_Strict):
    name: str
    category: str
    rule_type: str
    status: AuditStatus
    required_credits: float
    earned_credits: float
    missing_credits: float
    used_courses: list[CourseUseOut]
    missing_courses: list[str]
    review_courses: list[str]
    notes: list[str]
    citation: Optional[CitationOut] = Field(
        description="Set when the requirement is not satisfied."
    )
    children: list["RequirementOut"]

    @classmethod
    def build(cls, result: RequirementResult) -> "RequirementOut":
        return cls(
            name=result.name,
            category=result.category,
            rule_type=result.rule_type,
            status=result.status,  # type: ignore[arg-type]
            required_credits=_num(result.required_credits),
            earned_credits=_num(result.earned_credits),
            missing_credits=_num(result.missing_credits),
            used_courses=[CourseUseOut.build(u) for u in result.used_courses],
            missing_courses=list(result.missing_courses),
            review_courses=list(result.review_courses),
            notes=list(result.notes),
            citation=(
                CitationOut.build(result.citation)
                if result.citation is not None
                else None
            ),
            children=[RequirementOut.build(child) for child in result.children],
        )


class DegreeAuditOut(_Strict):
    status: AuditStatus
    program_code: str
    track: str
    catalog_year: str
    total_required: float
    total_earned: float
    total_missing: float
    requirements: list[RequirementOut]
    unused_courses: list[CourseUseOut] = Field(
        description="Completed courses no requirement used."
    )
    in_progress: list[InProgressOut] = Field(
        description="Registered courses without a grade; never credited."
    )
    warnings: list[str]

    @classmethod
    def build(cls, audit: DegreeAudit) -> "DegreeAuditOut":
        return cls(
            status=audit.status,  # type: ignore[arg-type]
            program_code=audit.program_code,
            track=audit.track,
            catalog_year=audit.catalog_year,
            total_required=_num(audit.total_required),
            total_earned=_num(audit.total_earned),
            total_missing=_num(
                max(audit.total_required - audit.total_earned, Decimal(0))
            ),
            requirements=[RequirementOut.build(r) for r in audit.requirements],
            unused_courses=[
                CourseUseOut(code=c.code, grade=c.grade, credits=_num(c.credits))
                for c in audit.unused_courses
            ],
            in_progress=[InProgressOut.build(c) for c in audit.in_progress],
            warnings=list(audit.warnings),
        )


class PlanNotAvailableOut(_Strict):
    status: Literal["plan_not_available"] = "plan_not_available"
    message: str = PLAN_NOT_AVAILABLE_MESSAGE


DegreeAuditResponse = Union[DegreeAuditOut, PlanNotAvailableOut]
