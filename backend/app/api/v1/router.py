"""Version 1 API router aggregating all v1 endpoint modules."""

from fastapi import APIRouter

from app.api.v1.advising import router as advising_router
from app.api.v1.auth import router as auth_router
from app.api.v1.chat import router as chat_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.eligible_courses import router as eligible_courses_router
from app.api.v1.health import router as health_router
from app.api.v1.sessions import router as sessions_router
from app.api.v1.student_degree_audit import router as student_degree_audit_router
from app.api.v1.student_transcript import router as student_transcript_router
from app.api.v1.transcripts import router as transcripts_router
from app.core.config import settings

api_router = APIRouter(prefix=settings.API_V1_PREFIX)
api_router.include_router(health_router)
api_router.include_router(advising_router)
api_router.include_router(auth_router)
api_router.include_router(chat_router)
api_router.include_router(dashboard_router)
api_router.include_router(eligible_courses_router)
api_router.include_router(sessions_router)
api_router.include_router(student_transcript_router)
api_router.include_router(student_degree_audit_router)
api_router.include_router(transcripts_router)
