"""Pydantic models for unified API error responses."""

from __future__ import annotations

from typing import List, Optional, Union

from pydantic import BaseModel, Field


class ValidationErrorItem(BaseModel):
    """Sanitized validation error entry (omits raw user input)."""

    loc: List[Union[str, int]] = Field(
        ..., description="Path to the invalid request field."
    )
    msg: str = Field(..., description="Human-readable validation failure reason.")
    type: str = Field(..., description="Pydantic error type identifier.")


class ErrorBody(BaseModel):
    """Inner error payload returned under the top-level ``error`` key."""

    code: str = Field(..., description="Machine-readable error code.")
    message: str = Field(..., description="Safe, human-readable error summary.")
    details: Optional[List[ValidationErrorItem]] = Field(
        default=None,
        description="Optional field-level validation issues (422 responses only).",
    )


class ErrorResponse(BaseModel):
    """Standard envelope for all API error responses."""

    error: ErrorBody
