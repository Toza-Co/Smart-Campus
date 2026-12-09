"""Temporary demo student-ID login (Task 7.15): identification, not authentication.

``POST /api/v1/auth/demo-login`` only checks that a 9-digit ID exists in
``students``. The frontend then sends that ID in the ``X-Student-Id`` header,
and :func:`app.api.deps.identity.get_current_student_id` stays the single place
where identity is resolved. Enabled only when ``AUTH_MODE == "dev"`` (which the
settings validator forbids in staging and production). Task 7.9 replaces it.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.deps.identity import mask_student_id, normalize_student_id
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.session import get_db
from app.db.student_identity_repository import StudentIdentityRepository
from app.schemas.auth import DemoLoginRequest, DemoLoginResponse

logger = logging.getLogger("smartcampus.auth")

router = APIRouter(prefix="/auth", tags=["auth"])

# One response for malformed and unknown IDs, so callers cannot tell them apart.
_INVALID_ID_MESSAGE = "Unknown or invalid student ID."


def require_demo_login_enabled(
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """404 ``feature_disabled`` unless ``AUTH_MODE == "dev"`` (checked before any DB access)."""
    if settings.AUTH_MODE != "dev":
        raise AppError(
            "Demo login is disabled.",
            code="feature_disabled",
            status_code=404,
        )


def _invalid_id() -> AppError:
    return AppError(_INVALID_ID_MESSAGE, code="unauthenticated", status_code=401)


@router.post(
    "/demo-login",
    response_model=DemoLoginResponse,
    summary="Demo mode: check that a student ID exists (no password, no token)",
    responses={
        401: {"description": "Unknown or malformed student ID (identical response)."},
        404: {"description": "Demo login disabled (AUTH_MODE is not 'dev')."},
    },
)
async def demo_login(
    payload: DemoLoginRequest,
    _enabled: Annotated[None, Depends(require_demo_login_enabled)],
    db: Annotated[Any, Depends(get_db)],
) -> DemoLoginResponse:
    """Return non-identifying profile fields if the student exists."""
    masked = mask_student_id(payload.student_id)
    try:
        student_id = normalize_student_id(payload.student_id)
    except AppError:
        logger.info("demo login rejected: reason=malformed student=%s", masked)
        raise _invalid_id() from None

    record = await StudentIdentityRepository(db).get_student(student_id)
    if record is None:
        logger.info("demo login rejected: reason=unknown student=%s", masked)
        raise _invalid_id()

    logger.info("demo login ok: student=%s", masked)
    return DemoLoginResponse(curriculum=record.curriculum, department=record.department)
