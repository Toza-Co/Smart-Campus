"""Academic dashboard route handler (``GET /api/v1/students/me/dashboard``)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.deps.identity import get_current_student_id
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.schemas.dashboard import DashboardResponse
from app.services.dashboard_service import DashboardService, build_dashboard_service

router = APIRouter(prefix="/students/me", tags=["students"])


def get_dashboard_service(
    db: Annotated[Any, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> DashboardService:
    """FastAPI dependency providing a ``DashboardService``."""
    return build_dashboard_service(db, settings)


@router.get(
    "/dashboard",
    response_model=DashboardResponse,
    summary="Get current student's chart-ready academic dashboard",
)
async def get_my_dashboard(
    student_id: Annotated[str, Depends(get_current_student_id)],
    service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> DashboardResponse:
    """Return chart-ready GPA, credits, term series, grades, current courses, and degree progress."""
    return await service.get_dashboard(student_id)
