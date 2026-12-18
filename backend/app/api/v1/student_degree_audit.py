"""Degree audit for the logged-in student (``GET /api/v1/students/me/degree-audit``).

The student comes only from :func:`get_current_student_id`; there is no student
id parameter. The plan comes from ``student_plan_map`` (program and major); an
unmapped curriculum gets a friendly ``plan_not_available`` answer with HTTP 200
instead of a guessed audit.

Privacy: the response never contains the student ID, name or email, and the
audit is never logged or sent to the LLM. Logs carry only the plan and status.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.deps.identity import get_current_student_id
from app.db.session import get_db
from app.schemas.degree_audit import (
    DegreeAuditOut,
    DegreeAuditResponse,
    PlanNotAvailableOut,
)
from app.services.dashboard_service import StudentNotFoundError
from app.services.degree_audit import PLAN_NOT_AVAILABLE, load_student_audit

logger = logging.getLogger("smartcampus.api.degree_audit")

router = APIRouter(prefix="/students/me", tags=["students"])


@router.get(
    "/degree-audit",
    response_model=DegreeAuditResponse,
    summary="Get the current student's degree audit",
    responses={404: {"description": "Student not found (`student_not_found`)."}},
)
async def get_my_degree_audit(
    student_id: Annotated[str, Depends(get_current_student_id)],
    conn: Annotated[Any, Depends(get_db)],
) -> DegreeAuditOut | PlanNotAvailableOut:
    """Progress against the student's degree plan, with citations for what is left.

    ``status`` is ``satisfied``, ``partial``, ``unmet`` or ``review`` (an adviser
    must confirm something, such as a placement course), or ``plan_not_available``
    with only a ``message`` when no plan is mapped for the student's program.
    """
    result = await load_student_audit(conn, int(student_id))
    if result is None:
        raise StudentNotFoundError()
    if result == PLAN_NOT_AVAILABLE:
        logger.info("degree audit: plan_not_available")
        return PlanNotAvailableOut()
    assert not isinstance(result, str)
    logger.info(
        "degree audit: program=%s track=%s status=%s requirements=%d",
        result.program_code,
        result.track,
        result.status,
        len(result.requirements),
    )
    return DegreeAuditOut.build(result)
