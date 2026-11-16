"""Eligible courses route handler (``GET /api/v1/students/me/eligible-courses``)."""

from __future__ import annotations

from typing import Annotated

import asyncpg
from fastapi import APIRouter, Depends, Query

from app.api.deps.identity import get_current_student_id
from app.db.session import get_db
from app.schemas.eligible_courses import EligibleCoursesResponse
from app.services.eligible_courses_service import (
    EligibleCoursesService,
    build_eligible_courses_service,
)

router = APIRouter(prefix="/students/me", tags=["students"])


def get_eligible_courses_service(
    pool: Annotated[asyncpg.Pool, Depends(get_db)],
) -> EligibleCoursesService:
    """FastAPI dependency providing an ``EligibleCoursesService``."""
    return build_eligible_courses_service(pool)


@router.get(
    "/eligible-courses",
    response_model=EligibleCoursesResponse,
    summary="Get courses unlocked by the current student's completed prerequisites",
)
async def get_my_eligible_courses(
    student_id: Annotated[str, Depends(get_current_student_id)],
    service: Annotated[EligibleCoursesService, Depends(get_eligible_courses_service)],
    include_conditional: Annotated[
        bool,
        Query(
            description="Include courses requiring placement, approval, or manual review."
        ),
    ] = True,
    in_plan_only: Annotated[
        bool,
        Query(
            description="Filter results to courses belonging to the student's degree plan."
        ),
    ] = False,
) -> EligibleCoursesResponse:
    """Return unconditionally eligible and conditionally eligible catalog courses."""
    return await service.get_eligible_courses(
        student_id,
        include_conditional=include_conditional,
        in_plan_only=in_plan_only,
    )
