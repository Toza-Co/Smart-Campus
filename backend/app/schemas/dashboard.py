"""Pydantic v2 response schemas for ``GET /api/v1/students/me/dashboard`` (Task 7.3)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

TermSeason = Literal["SPRG", "SUMMER", "FALL"]
TermStatus = Literal["complete", "in_progress"]
GpaBasis = Literal["provisional", "confirmed"]
DataSource = Literal["demo_anonymized", "synthetic_demo", "university_sis"]
CategoryStatus = Literal["satisfied", "partial", "unmet", "review"]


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


class DashboardStudentSchema(BaseModel):
    """Non-identifying student profile summary (intentionally omits ``student_id``)."""

    model_config = ConfigDict(extra="forbid")

    curriculum: Optional[str] = Field(
        default=None,
        description="Student's declared curriculum or program name.",
    )
    department: Optional[str] = Field(
        default=None,
        description="Student's academic department.",
    )


class DashboardSummarySchema(BaseModel):
    """Top-level GPA and credit KPI summary."""

    model_config = ConfigDict(extra="forbid")

    cumulative_gpa: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=4.0,
        description=(
            "Cumulative GPA rounded to two decimal places, or null when no "
            "graded credit-bearing course exists."
        ),
    )
    credits_earned: float = Field(
        ...,
        ge=0.0,
        description="Total earned credits from completed passing courses and transfers.",
    )
    credits_attempted: float = Field(
        ...,
        ge=0.0,
        description=(
            "Total non-transfer credits attempted in completed courses "
            "(excludes ungraded in-progress credits)."
        ),
    )
    credits_in_progress: float = Field(
        ...,
        ge=0.0,
        description="Total credits currently in progress (ungraded credit-bearing rows).",
    )
    gpa_basis: GpaBasis = Field(
        default="provisional",
        description=(
            "'provisional' until all repeat and bylaw rules are formally confirmed "
            "in docs/academic_rules.md; 'confirmed' once verified."
        ),
    )


class DashboardTermSchema(BaseModel):
    """One chronological term entry for the GPA and credit progression charts."""

    model_config = ConfigDict(extra="forbid")

    year: int = Field(..., description="Calendar year of the term (e.g. 2025).")
    term: TermSeason = Field(
        ...,
        description="Calendar-ordered season within the year: SPRG, SUMMER, or FALL.",
    )
    term_id: str = Field(..., description="Term identifier (e.g. '2025FALL').")
    term_gpa: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=4.0,
        description="GPA for this term alone, or null when ungraded / non-GPA.",
    )
    cum_gpa: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=4.0,
        description="Cumulative GPA as of the end of this term, or null.",
    )
    credits_earned: float = Field(
        ..., ge=0.0, description="Credits earned in this term."
    )
    credits_attempted: float = Field(
        ...,
        ge=0.0,
        description="Non-transfer completed credits attempted in this term (0 if in_progress).",
    )
    credits_in_progress: float = Field(
        ..., ge=0.0, description="Ungraded credit-bearing credits in this term."
    )
    status: TermStatus = Field(
        ...,
        description="'in_progress' when the term has no graded rows yet; otherwise 'complete'.",
    )


class CurrentCourseSchema(BaseModel):
    """One course currently in progress (collapsed so each course counts once)."""

    model_config = ConfigDict(extra="forbid")

    course_code: str = Field(..., description="Course code registered by the student.")
    title: Optional[str] = Field(
        default=None, description="Course title from the catalog."
    )
    credits: float = Field(
        ...,
        ge=0.0,
        description="Total in-progress credits for this course (0.0 for zero-credit courses).",
    )
    term_id: str = Field(
        ..., description="Term identifier in which the course is currently in progress."
    )


class DegreeProgressCategorySchema(BaseModel):
    """Progress summary for a single degree-requirement category."""

    model_config = ConfigDict(extra="forbid")

    category: str = Field(
        ...,
        description="Requirement category (e.g. 'university', 'faculty', 'core', 'elective', 'free').",
    )
    required_credits: float = Field(
        ..., ge=0.0, description="Required credits for this category."
    )
    earned_credits: float = Field(
        ..., ge=0.0, description="Earned credits counted toward this category."
    )
    remaining_credits: float = Field(
        ..., ge=0.0, description="Remaining credits needed across unmet requirements."
    )
    status: CategoryStatus = Field(
        ...,
        description="Aggregated status: 'satisfied', 'partial', 'unmet', or 'review'.",
    )


class DegreeProgressSchema(BaseModel):
    """Per-category degree progress, or an explicit unavailable explanation."""

    model_config = ConfigDict(extra="forbid")

    available: bool = Field(
        ...,
        description="True only when a confirmed degree plan matches the student's curriculum and cohort.",
    )
    reason: Optional[str] = Field(
        default=None,
        description="Explanation populated when available is False.",
    )
    program_code: Optional[str] = Field(
        default=None, description="Matched program code when available is True."
    )
    catalog_year: Optional[str] = Field(
        default=None, description="Matched catalog year when available is True."
    )
    total_required_credits: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="Total plan required credits when available is True.",
    )
    total_earned_credits: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="Total earned credits counted toward the plan when available is True.",
    )
    categories: List[DegreeProgressCategorySchema] = Field(
        default_factory=list,
        description="Per-category progress breakdown (empty when available is False).",
    )


class DashboardResponse(BaseModel):
    """Chart-ready student academic dashboard response (intentionally omits ``student_id``)."""

    model_config = ConfigDict(extra="forbid")

    student: DashboardStudentSchema = Field(
        ..., description="Non-identifying student curriculum and department."
    )
    summary: DashboardSummarySchema = Field(
        ..., description="Cumulative GPA and credit KPI summary."
    )
    current_term: Optional[str] = Field(
        default=None,
        description="Latest enrollment term identifier (e.g. '2026FALL'), or null.",
    )
    terms: List[DashboardTermSchema] = Field(
        default_factory=list,
        description="Chronological term series (SPRG, SUMMER, FALL within each calendar year).",
    )
    grade_distribution: Dict[str, int] = Field(
        default_factory=dict,
        description="Counts per grade across graded course attempts (one count per term course).",
    )
    current_courses: List[CurrentCourseSchema] = Field(
        default_factory=list,
        description="Courses currently in progress (one entry per course, including 0-credit courses).",
    )
    degree_progress: DegreeProgressSchema = Field(
        ...,
        description="Per-category degree progress or available=False when no confirmed plan applies.",
    )
    standing: StandingSchema = Field(
        ...,
        description="Academic standing evaluation and rule reference.",
    )
    internship_eligibility: InternshipEligibilitySchema = Field(
        ...,
        description="Internship eligibility evaluation, reasons, and rule reference.",
    )
    data_source: DataSource = Field(
        ...,
        description="Origin of the student records ('demo_anonymized', 'synthetic_demo', or 'university_sis').",
    )
    demo_mode: bool = Field(
        ...,
        description="True when running with demo/dev student-ID login (AUTH_MODE=dev).",
    )
    data_as_of: datetime = Field(
        ...,
        description="Timestamp of the latest student record update.",
    )
    generated_at: datetime = Field(
        ...,
        description="UTC timestamp when this dashboard payload was generated.",
    )


def build_dashboard_openapi(full_openapi: Dict[str, Any]) -> Dict[str, Any]:
    """Extract a deterministic, environment-independent OpenAPI doc for the dashboard."""
    path_key = "/api/v1/students/me/dashboard"
    path_item = full_openapi["paths"][path_key]
    all_schemas = full_openapi.get("components", {}).get("schemas", {})

    needed: set[str] = set()
    queue: list[Any] = [path_item]
    while queue:
        node = queue.pop()
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                name = ref.rsplit("/", 1)[-1]
                if name not in needed and name in all_schemas:
                    needed.add(name)
                    queue.append(all_schemas[name])
            queue.extend(node.values())
        elif isinstance(node, list):
            queue.extend(node)

    return {
        "openapi": full_openapi["openapi"],
        "info": {
            "title": "Smart Campus — Student Academic Dashboard API",
            "version": full_openapi["info"]["version"],
        },
        "paths": {path_key: path_item},
        "components": {
            "schemas": {name: all_schemas[name] for name in sorted(needed)},
        },
    }
