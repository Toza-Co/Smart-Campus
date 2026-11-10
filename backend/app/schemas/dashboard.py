"""Pydantic v2 response schemas for ``GET /api/v1/students/me/dashboard``."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class StandingSchema(BaseModel):
    """Academic standing summary and its cited bylaw reference."""

    model_config = ConfigDict(extra="forbid")

    status: Optional[str] = Field(
        default=None,
        description=(
            "Standing status ('good_standing' or 'probation'), or null when "
            "no graded credit-bearing courses exist or the rule is undetermined."
        ),
    )
    rule_reference: Optional[str] = Field(
        default=None,
        description="Bylaw document, article, and page reference for the rule.",
    )


class InternshipReasonSchema(BaseModel):
    """Single machine-readable and human-readable internship eligibility reason."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., description="Machine-readable reason code.")
    message: str = Field(..., description="Human-readable explanation.")


class InternshipEligibilitySchema(BaseModel):
    """Internship eligibility summary, reasons, and cited bylaw reference."""

    model_config = ConfigDict(extra="forbid")

    eligible: Optional[bool] = Field(
        default=None,
        description=(
            "True when eligible, False when ineligible, or null when the rule "
            "cannot be determined from governance documents."
        ),
    )
    reasons: List[InternshipReasonSchema] = Field(
        default_factory=list,
        description="Reasons explaining the eligibility result or rule_not_determined.",
    )
    rule_reference: Optional[str] = Field(
        default=None,
        description="Document and page/article reference consulted.",
    )


class DashboardResponse(BaseModel):
    """Student academic dashboard response (intentionally omits ``student_id``)."""

    model_config = ConfigDict(extra="forbid")

    curriculum: Optional[str] = Field(
        default=None,
        description="Student's declared curriculum or program code.",
    )
    current_term: Optional[str] = Field(
        default=None,
        description="Latest enrollment term identifier (e.g. '2024FALL'), or null.",
    )
    gpa: Optional[float] = Field(
        default=None,
        description=(
            "Cumulative GPA rounded to two decimal places, or null when no "
            "graded credit-bearing course exists."
        ),
    )
    earned_credits: float = Field(
        ...,
        ge=0.0,
        description="Total earned credits from completed passing courses and transfers.",
    )
    in_progress_credits: float = Field(
        ...,
        ge=0.0,
        description="Total credits currently in progress (ungraded credit-bearing rows).",
    )
    standing: StandingSchema = Field(
        ...,
        description="Academic standing evaluation and rule reference.",
    )
    internship_eligibility: InternshipEligibilitySchema = Field(
        ...,
        description="Internship eligibility evaluation, reasons, and rule reference.",
    )
    data_as_of: datetime = Field(
        ...,
        description="Timestamp of the latest student record update.",
    )
