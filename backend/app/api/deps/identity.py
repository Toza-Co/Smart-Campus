"""Student identity dependency for student-scoped API endpoints (Task 7.3).

TODO(Task 7.9): Replace the ``AUTH_MODE=dev`` header stand-in with verified
JWT / session authentication from Task 7.9 while preserving the 9-digit text
student ID contract (``^[0-9]{9}$``).
"""

from __future__ import annotations

import re
from typing import Annotated, Optional

from fastapi import Depends, Header

from app.core.config import Settings, get_settings
from app.core.errors import AppError

STUDENT_ID_PATTERN = re.compile(r"^[0-9]{9}$")


def normalize_student_id(value: str) -> str:
    """Validate and return a 9-digit text student ID, preserving leading zeros."""
    cleaned = value.strip() if isinstance(value, str) else ""
    if not STUDENT_ID_PATTERN.fullmatch(cleaned):
        raise AppError(
            "Invalid student identifier format; expected a 9-digit string.",
            code="unauthenticated",
            status_code=401,
        )
    return cleaned


def mask_student_id(value: object) -> str:
    """Mask a student ID for logs: keep only the last 3 characters.

    Works on any input (including malformed IDs) and never returns the full
    value, e.g. ``"000000101"`` -> ``"******101"``; inputs of 3 characters or
    fewer become ``"***"``.
    """
    text = value.strip() if isinstance(value, str) else ""
    if len(text) <= 3:
        return "***"
    return "*" * (len(text) - 3) + text[-3:]


async def get_current_student_id(
    settings: Annotated[Settings, Depends(get_settings)],
    x_student_id: Annotated[
        Optional[str], Header(alias="X-Student-Id", include_in_schema=False)
    ] = None,
) -> str:
    """Return the authenticated student's 9-digit text ID.

    Only when ``settings.AUTH_MODE == "dev"`` is the ``X-Student-Id`` request
    header accepted. Never accepts a student ID from a request body or query
    string. Overridable via ``app.dependency_overrides[get_current_student_id]``
    in tests.
    """
    if settings.AUTH_MODE != "dev":
        raise AppError(
            "Authentication required.",
            code="unauthenticated",
            status_code=401,
        )
    if x_student_id is None:
        raise AppError(
            "Authentication required.",
            code="unauthenticated",
            status_code=401,
        )
    return normalize_student_id(x_student_id)
