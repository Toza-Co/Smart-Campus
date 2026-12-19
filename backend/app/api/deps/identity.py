"""Student identity dependency for student-scoped API endpoints (Task 7.3).

TODO(Task 7.9): Replace the ``AUTH_MODE=dev`` header stand-in with verified
JWT / session authentication from Task 7.9 while preserving the 9-digit text
student ID contract (``^[0-9]{9}$``).
"""

from __future__ import annotations

import re
from typing import Annotated, Optional

from fastapi import Depends, Header, Request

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


async def get_optional_student_id(
    settings: Annotated[Settings, Depends(get_settings)],
    x_student_id: Annotated[
        Optional[str], Header(alias="X-Student-Id", include_in_schema=False)
    ] = None,
) -> Optional[str]:
    """Like :func:`get_current_student_id`, but ``None`` when nobody is identified.

    For ``POST /api/v1/chat``, which stays usable without a login until Task
    7.9. Outside ``AUTH_MODE == "dev"`` the header is ignored. A header that is
    present but malformed is still rejected with 401.
    """
    if settings.AUTH_MODE != "dev" or x_student_id is None:
        return None
    return normalize_student_id(x_student_id)


async def require_admin(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    x_admin_email: Annotated[
        Optional[str], Header(alias="X-Admin-Email", include_in_schema=False)
    ] = None,
) -> None:
    """Allow only an admin user; reject everyone else, students included.

    TODO(Task 7.9): replace with verified staff authentication. Until then, as
    with ``X-Student-Id``, only ``AUTH_MODE == "dev"`` accepts a stand-in: the
    ``X-Admin-Email`` header must match a ``users`` row with ``role = 'admin'``.
    ``X-Student-Id`` never grants access. Outside dev mode every call gets 401.
    The email is never logged or echoed.
    """
    if settings.AUTH_MODE != "dev" or not x_admin_email:
        raise AppError(
            "Authentication required.", code="unauthenticated", status_code=401
        )
    pool = getattr(request.app.state, "db_pool", None)
    role = None
    if pool is not None:
        role = await pool.fetchval(
            "SELECT role FROM users WHERE lower(email) = lower($1)",
            x_admin_email.strip(),
        )
    if role != "admin":
        raise AppError(
            "Administrator access required.", code="forbidden", status_code=403
        )
