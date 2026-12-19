"""Smart Campus FastAPI application factory and ASGI entrypoint."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator, List

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.db.session import close_db_pool, create_db_pool
from app.llm.factory import build_llm_client
from app.llm.health import LLMHealthCache
from app.services.embedding_client import get_embedder, warmup_with_retry
from app.services.reranker import NoOpReranker, get_reranker

logging.basicConfig(
    level=settings.LOG_LEVEL,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
# httpx logs every request at INFO with the full URL, which would put the
# Colab tunnel URL in the backend logs. Keep only its warnings and errors.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

logger = logging.getLogger("smartcampus.api")

CORS_ALLOW_CREDENTIALS: bool = True
CORS_ALLOWED_METHODS: List[str] = [
    "GET",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "OPTIONS",
]
CORS_ALLOWED_HEADERS: List[str] = [
    "Authorization",
    "Content-Type",
    "Accept",
    "Origin",
    "X-Requested-With",
    "X-Request-ID",
    # Demo student-ID login (Task 7.15): sent only when AUTH_MODE=dev.
    "X-Student-Id",
]


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Create the DB pool and LLM client, and start embedder (and re-ranker) warm-up.

    Warm-up runs as a background task so the server answers the liveness and
    readiness probes while ``bge-m3`` loads (readiness stays 503 until then).
    On shutdown the task is cancelled and awaited. A load already running on
    its daemon thread cannot be interrupted; its result is simply discarded.

    The re-ranker is warmed up the same way, but only when
    ``RERANKER_ENABLED=true``. Disabled, it is a no-op that never loads or
    downloads anything and is not part of readiness.
    """
    application.state.db_pool = await create_db_pool()
    application.state.llm_client = build_llm_client()
    logger.info(
        "LLM client ready (provider=%s, model=%s)",
        application.state.llm_client.provider,
        application.state.llm_client.model,
    )
    embedder = get_embedder()
    application.state.embedder = embedder
    warmup_task = asyncio.create_task(
        warmup_with_retry(embedder), name="embedder-warmup"
    )
    application.state.embedder_warmup_task = warmup_task
    reranker = get_reranker()
    application.state.reranker = reranker
    reranker_task: asyncio.Task[None] | None = None
    if not isinstance(reranker, NoOpReranker):
        reranker_task = asyncio.create_task(
            warmup_with_retry(reranker, name="reranker"), name="reranker-warmup"
        )
    application.state.reranker_warmup_task = reranker_task
    try:
        yield
    finally:
        # Teams bot turns still running (Task 7.16); built only when used.
        teams_runtime = getattr(application.state, "teams_bot_runtime", None)
        if teams_runtime is not None:
            await teams_runtime.aclose()
            application.state.teams_bot_runtime = None
        for task in (warmup_task, reranker_task):
            if task is None:
                continue
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        application.state.embedder_warmup_task = None
        application.state.reranker_warmup_task = None
        await reranker.aclose()
        application.state.reranker = None
        await embedder.aclose()
        application.state.embedder = None
        await application.state.llm_client.aclose()
        application.state.llm_client = None
        await close_db_pool(application.state.db_pool)
        application.state.db_pool = None


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    if CORS_ALLOW_CREDENTIALS and "*" in settings.ALLOWED_ORIGINS:
        raise ValueError(
            "Wildcard '*' in ALLOWED_ORIGINS is not permitted when "
            "allow_credentials=True."
        )

    application = FastAPI(
        title=settings.PROJECT_NAME,
        description=(
            f"{settings.PROJECT_DESCRIPTION}\n\n"
            f"**Environment:** `{settings.ENVIRONMENT}`"
        ),
        version=settings.VERSION,
        debug=False,
        openapi_url="/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.ALLOWED_ORIGINS),
        allow_credentials=CORS_ALLOW_CREDENTIALS,
        allow_methods=CORS_ALLOWED_METHODS,
        allow_headers=CORS_ALLOWED_HEADERS,
    )

    register_exception_handlers(application)

    @application.get("/", tags=["root"])
    async def root() -> dict[str, str]:
        """Basic service information."""
        return {
            "message": f"Welcome to the {settings.PROJECT_NAME}",
            "environment": settings.ENVIRONMENT,
            "docs": "/docs",
        }

    application.include_router(api_router)
    # Per-app cache for GET /api/v1/health/llm (never part of the probes).
    application.state.llm_health_cache = LLMHealthCache()
    return application


app: FastAPI = create_app()
