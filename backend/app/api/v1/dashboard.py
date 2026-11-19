"""Academic dashboard route handler (``GET /api/v1/students/me/dashboard``)."""

from __future__ import annotations

from typing import Annotated

import asyncpg
from fastapi import APIRouter, Depends

from app.api.deps.identity import get_current_student_id
from app.db.session import get_db
from app.schemas.dashboard import DashboardResponse
from app.services.dashboard_service import DashboardService, build_dashboard_service

router = APIRouter(prefix="/students/me", tags=["students"])


def get_dashboard_service(
    pool: Annotated[asyncpg.Pool, Depends(get_db)],
) -> DashboardService:
    """FastAPI dependency providing a ``DashboardService``."""
    return build_dashboard_service(pool)


@router.get(
    "/dashboard",
    response_model=DashboardResponse,
    summary="Get current student's academic dashboard",
)
async def get_my_dashboard(
    student_id: Annotated[str, Depends(get_current_student_id)],
    service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> DashboardResponse:
    """Return GPA, credits, academic standing, and internship eligibility."""
    return await service.get_dashboard(student_id)
