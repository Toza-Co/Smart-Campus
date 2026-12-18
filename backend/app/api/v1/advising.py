"""Advising endpoints: prerequisite eligibility and degree audit.

These endpoints are thin wrappers around ``app.services.prereq_eligibility`` and
``app.services.degree_audit``.  The services own the SQL and the evaluation; the
router only maps domain errors to the API error envelope.
"""

from __future__ import annotations

from dataclasses import asdict
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query

from app.api.deps.identity import require_admin
from app.core.errors import AppError
from app.db.session import get_db
from app.services.degree_audit import load_audit
from app.services.prereq_eligibility import UnknownCourseError, check_eligibility

router = APIRouter(prefix="/advising", tags=["advising"])


def _not_found(message: str) -> AppError:
    return AppError(message, status_code=404, code="not_found")


def _jsonable(value: Any) -> Any:
    """Render Decimal credits as JSON numbers instead of strings.

    FastAPI otherwise serialises ``Decimal`` as a string. Credits and totals are
    numeric for clients, and the values in the audit have at most two decimal
    places, so a float is exact enough here.
    """
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


async def _require_student(conn: Any, student_id: int) -> None:
    exists = await conn.fetchval(
        "SELECT 1 FROM students WHERE student_id = $1", student_id
    )
    if exists is None:
        raise _not_found(f"student {student_id} does not exist")


@router.get("/students/{student_id}/eligibility")
async def eligibility(
    student_id: int,
    course: str = Query(..., description="Course code or any alias of it."),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    """Check whether one student may register for one course.

    Conditions that cannot be proven from a transcript (placement, instructor
    permission, ...) are returned in ``review_conditions`` and make the result
    not eligible until an adviser resolves them.
    """
    await _require_student(conn, student_id)
    try:
        result = await check_eligibility(conn, course, student_id)
    except UnknownCourseError as exc:
        raise _not_found(str(exc)) from exc
    return {
        "student_id": student_id,
        "course": course,
        "eligible": result.eligible,
        "needs_review": result.needs_review,
        "unmet_groups": list(result.unmet_groups),
        "unmet_conditions": list(result.unmet_conditions),
        "review_conditions": list(result.review_conditions),
    }


@router.get(
    "/students/{student_id}/degree-audit",
    dependencies=[Depends(require_admin)],
    responses={
        401: {"description": "Not authenticated as staff (`unauthenticated`)."},
        403: {"description": "Caller is not an administrator (`forbidden`)."},
    },
)
async def degree_audit(
    student_id: int,
    program: str = Query(..., description="Program code, for example CS."),
    track: str | None = Query(
        None, description="Plan track; the general plan if omitted."
    ),
    catalog_year: str | None = Query(
        None, description="Catalog year; newest if omitted."
    ),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    """Evaluate any student against one degree plan. Administrators only.

    Students use ``GET /api/v1/students/me/degree-audit`` instead.

    ``status`` is ``satisfied``, ``partial``, ``unmet`` or ``review`` (a
    placement-gated course or another manual condition needs an adviser).
    """
    await _require_student(conn, student_id)
    audit = await load_audit(
        conn,
        student_id,
        program,
        track=track,
        catalog_year=catalog_year,
    )
    if audit is None:
        raise _not_found(f"no degree plan found for program {program!r}")
    return _jsonable(asdict(audit))
