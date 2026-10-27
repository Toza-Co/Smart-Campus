"""Health check endpoint used by container and cluster probes."""

from typing import Any

from fastapi import APIRouter, Depends

from app.core.config import settings
from app.db.session import DB_UNAVAILABLE_ERRORS, DatabaseUnavailableError, get_db

router = APIRouter(tags=["health"])

# Upper bound for the probe query so a hung database fails fast with 503.
HEALTH_QUERY_TIMEOUT_SECONDS = 5.0


@router.get("/health")
async def health_check(conn: Any = Depends(get_db)) -> dict[str, str]:
    """Readiness probe: returns 200 only if the database answers ``SELECT 1``."""
    try:
        await conn.fetchval("SELECT 1", timeout=HEALTH_QUERY_TIMEOUT_SECONDS)
    except DB_UNAVAILABLE_ERRORS as exc:
        raise DatabaseUnavailableError() from exc
    return {
        "status": "healthy",
        "service": settings.SERVICE_NAME,
        "environment": settings.ENVIRONMENT,
    }
