"""Pydantic schemas for the temporary demo student-ID login (Task 7.15)."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class DemoLoginRequest(BaseModel):
    """Body of ``POST /api/v1/auth/demo-login``.

    ``student_id`` is a plain string on purpose: the 9-digit format is checked
    in code so that a malformed ID gets exactly the same 401 as an unknown one.
    """

    student_id: str = Field(..., description="9-digit student ID from the anonymized sheet.")


class DemoLoginResponse(BaseModel):
    """Successful demo login. The student ID is deliberately not echoed."""

    demo_mode: Literal[True] = True
    curriculum: Optional[str] = Field(None, description="Student curriculum (or program).")
    department: Optional[str] = Field(None, description="Student department.")
