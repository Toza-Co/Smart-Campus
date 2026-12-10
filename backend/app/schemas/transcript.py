"""Pydantic v2 response schemas for ``GET /api/v1/students/me/transcript``.

Numbers are serialised like the dashboard: floats rounded to 2 decimals, and
``null`` when there is nothing to compute (for example a GPA with no GPA
credits).
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

TermStatus = Literal["completed", "in_progress"]


class TranscriptSummarySchema(BaseModel):
    """Cumulative figures as of the latest term (same source as the dashboard)."""

    model_config = ConfigDict(extra="forbid")

    cum_gpa: Optional[float] = Field(
        default=None, description="Cumulative GPA, or null with no GPA credits."
    )
    earned_credits: float = Field(
        ..., description="Cumulative earned credits, transfer credits included."
    )
    transfer_credits: float = Field(
        ..., description="Cumulative transfer (TR) credits."
    )
    in_progress_credits: float = Field(
        ..., description="Credits of ungraded rows with credits > 0."
    )


class TranscriptCourseSchema(BaseModel):
    """One attempt of one course component (one spreadsheet row)."""

    model_config = ConfigDict(extra="forbid")

    course_code: str
    title: Optional[str] = None
    sub_type: str = Field(..., description="Component: LECT, LAB, TUT, PRAC, PROJ...")
    section: str
    credits: float
    grade: Optional[str] = Field(default=None, description="Null while in progress.")
    credits_earned: float
    counts_for_gpa: bool = Field(
        ..., description="True only for the latest GPA-counting attempt."
    )
    is_latest_attempt: bool = Field(
        ..., description="False when a later GPA-counting attempt replaced this one."
    )
    is_transfer: bool
    is_in_progress: bool = Field(
        ...,
        description="Ungraded and either credit-bearing or in an in-progress term.",
    )


class TranscriptTermSchema(BaseModel):
    """One term with its GPA series point and its rows."""

    model_config = ConfigDict(extra="forbid")

    year: int = Field(..., description="Calendar year of the term.")
    term: str = Field(..., description="Season: SPRG, SUMMER or FALL.")
    term_id: str
    status: TermStatus = Field(
        ..., description="in_progress when no row of the term has a grade yet."
    )
    term_gpa: Optional[float] = None
    cum_gpa: Optional[float] = None
    attempted_credits: float = Field(
        ..., description="Non-transfer credits attempted; 0 for an in-progress term."
    )
    earned_credits: float
    in_progress_credits: float = Field(
        ..., description="Credits of ungraded rows with credits > 0 in this term."
    )
    courses: List[TranscriptCourseSchema] = Field(default_factory=list)


class TranscriptResponse(BaseModel):
    """Full transcript of the authenticated student. Never includes the student ID."""

    model_config = ConfigDict(extra="forbid")

    curriculum: Optional[str] = None
    data_as_of: datetime = Field(
        ..., description="When the student's record was loaded."
    )
    summary: TranscriptSummarySchema
    terms: List[TranscriptTermSchema] = Field(
        default_factory=list, description="Chronological order."
    )
