"""Pydantic v2 response schemas for ``GET /api/v1/students/me/eligible-courses``."""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class EligibleCourseItem(BaseModel):
    """A catalog course the student can unconditionally register for."""

    model_config = ConfigDict(extra="forbid")

    course_code: str = Field(..., description="Canonical catalog course code.")
    title: Optional[str] = Field(
        default=None,
        description="Course title, or null when unknown (e.g. unenriched stub).",
    )
    credits: float = Field(..., ge=0.0, description="Default credit hours.")
    in_degree_plan: Optional[bool] = Field(
        default=None,
        description=(
            "Whether the course belongs to the student's degree plan, or null "
            "when no degree plan is loaded for the student's curriculum."
        ),
    )
    retake: bool = Field(
        ...,
        description="True when the student previously failed this course and has not passed it.",
    )
    corequisites_needed: List[str] = Field(
        default_factory=list,
        description="Canonical course codes of co-requisites that must be taken concurrently.",
    )


class ConditionalCourseItem(EligibleCourseItem):
    """A catalog course whose prerequisites require non-transcript verification."""

    reasons: List[str] = Field(
        ...,
        description=(
            "Reason codes explaining why eligibility is conditional "
            "(e.g. APPROVAL, PLACEMENT, MIN_CREDITS, CLASS_STANDING)."
        ),
    )


class EligibleCoursesResponse(BaseModel):
    """Response envelope for ``GET /api/v1/students/me/eligible-courses``."""

    model_config = ConfigDict(extra="forbid")

    plan_available: bool = Field(
        ...,
        description="True when a degree plan is loaded for the student's curriculum.",
    )
    eligible: List[EligibleCourseItem] = Field(
        default_factory=list,
        description="Courses whose prerequisites are unconditionally satisfied.",
    )
    conditional: List[ConditionalCourseItem] = Field(
        default_factory=list,
        description="Courses requiring placement, approval, or non-transcript checks.",
    )
