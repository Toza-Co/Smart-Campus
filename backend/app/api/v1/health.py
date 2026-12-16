"""Health endpoints used by container and cluster probes.

* ``GET /api/v1/health/live``: liveness. 200 while the process can answer HTTP.
  Checks neither the database nor the model, so a slow model load never makes
  Kubernetes restart the container.
* ``GET /api/v1/health/ready``: readiness. 200 only when the embedder reports
  ``ready`` and the database answers ``SELECT 1`` within a short timeout;
  otherwise 503. When ``RERANKER_ENABLED=true`` the re-ranker must also be
  ``ready`` and is reported as ``checks.reranker``; when disabled (default) it
  is left out entirely. The body names each check's state but never exception
  text, hostnames or connection strings.
* ``GET /api/v1/health/llm``: whether the configured LLM endpoint (the Colab
  tunnel) answers and accepts the key. For the Teams bot and operators only;
  never used by any probe (see the route below).
* ``GET /api/v1/health``: legacy database-only check, kept unchanged for the
  Docker ``HEALTHCHECK``, Compose and the README.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.db.session import DB_UNAVAILABLE_ERRORS, DatabaseUnavailableError, get_db
from app.llm.health import (
    LLM_HEALTH_TIMEOUT_SECONDS,
    LLMHealthCache,
    LLMHealthStatus,
)
from app.services.embedding_client import EmbedderStatus

logger = logging.getLogger("smartcampus.health")

router = APIRouter(tags=["health"])

# Upper bound for the legacy probe query so a hung database fails fast with 503.
HEALTH_QUERY_TIMEOUT_SECONDS = 5.0

# Readiness covers pool acquire + SELECT 1. Kept well under the probe's
# timeoutSeconds so the probe gets a clean 503 instead of a client timeout.
READY_DB_TIMEOUT_SECONDS = 2.0

DatabaseStatus = Literal["ok", "unavailable"]


@router.get("/health")
async def health_check(conn: Any = Depends(get_db)) -> dict[str, str]:
    """Legacy check: returns 200 only if the database answers ``SELECT 1``."""
    try:
        await conn.fetchval("SELECT 1", timeout=HEALTH_QUERY_TIMEOUT_SECONDS)
    except DB_UNAVAILABLE_ERRORS as exc:
        raise DatabaseUnavailableError() from exc
    return {
        "status": "healthy",
        "service": settings.SERVICE_NAME,
        "environment": settings.ENVIRONMENT,
    }


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Liveness probe: the event loop is running and answering requests."""
    return {"status": "alive", "service": settings.SERVICE_NAME}


def _embedder_status(request: Request) -> EmbedderStatus:
    embedder = getattr(request.app.state, "embedder", None)
    if embedder is None:
        return "warming_up"
    status: EmbedderStatus = embedder.status
    return status


async def _database_status(request: Request) -> DatabaseStatus:
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        return "unavailable"

    async def _probe() -> None:
        conn = await pool.acquire()
        try:
            await conn.fetchval("SELECT 1")
        finally:
            await pool.release(conn)

    try:
        await asyncio.wait_for(_probe(), timeout=READY_DB_TIMEOUT_SECONDS)
    except Exception as exc:  # any failure means "not ready"; never echo it
        logger.warning("readiness database check failed: %s", type(exc).__name__)
        return "unavailable"
    return "ok"


def _reranker_status(request: Request) -> str | None:
    """Re-ranker load state, or ``None`` when re-ranking is disabled.

    Disabled (the default), the re-ranker is not part of readiness at all.
    """
    reranker = getattr(request.app.state, "reranker", None)
    if reranker is None:
        return "warming_up" if settings.RERANKER_ENABLED else None
    status = getattr(reranker, "status", "ready")
    return None if status == "disabled" else str(status)


@router.get(
    "/health/ready",
    responses={
        503: {
            "description": "Embedder or re-ranker not ready, or database unavailable."
        }
    },
)
async def readiness(request: Request) -> JSONResponse:
    """Readiness probe: 200 when the embedder (and an enabled re-ranker) is ready and the database is up."""
    embedder = _embedder_status(request)
    database = await _database_status(request)
    reranker = _reranker_status(request)
    ready = embedder == "ready" and database == "ok" and reranker in (None, "ready")
    checks: dict[str, str] = {"embedder": embedder, "database": database}
    if reranker is not None:
        checks["reranker"] = reranker
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not_ready",
            "service": settings.SERVICE_NAME,
            "checks": checks,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/health/llm",
    responses={
        503: {"description": "LLM endpoint down or rejecting the key."},
    },
)
async def llm_health(request: Request) -> JSONResponse:
    """Is the configured LLM endpoint reachable, and is the key accepted?

    Body is only ``{"status": "ok" | "down" | "unauthorized" | "fake"}``:
    200 for ``ok`` and ``fake``, 503 otherwise. The upstream check is a cheap
    authenticated ``GET /models`` with a short timeout, cached for a few
    seconds so repeated calls do not hammer Colab.

    NOT a probe: do not wire this into liveness, readiness or startup probes,
    or the Docker/Compose health checks. The LLM runs on Colab and sleeps;
    when it is off only chat and the Teams bot are affected, and pods must stay
    ready (Task 1.8). The Teams bot calls this to fall back cleanly.
    """
    client = getattr(request.app.state, "llm_client", None)
    status: LLMHealthStatus
    if client is not None and getattr(client, "provider", None) == "fake":
        status = "fake"
    else:
        check = getattr(client, "check_health", None)
        cache: LLMHealthCache | None = getattr(
            request.app.state, "llm_health_cache", None
        )
        if check is None or cache is None:
            status = "down"
        else:

            async def _probe() -> LLMHealthStatus:
                result: LLMHealthStatus = await check(LLM_HEALTH_TIMEOUT_SECONDS)
                return result

            status = await cache.get(_probe)
    return JSONResponse(
        status_code=200 if status in ("ok", "fake") else 503,
        content={"status": status},
        headers={"Cache-Control": "no-store"},
    )
