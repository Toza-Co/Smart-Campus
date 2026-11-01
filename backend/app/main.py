"""Smart Campus FastAPI application factory and ASGI entrypoint."""

from __future__ import annotations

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

logging.basicConfig(
    level=settings.LOG_LEVEL,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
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
]


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Create the shared DB pool and LLM client on startup; close both on shutdown."""
    application.state.db_pool = await create_db_pool()
    application.state.llm_client = build_llm_client()
    logger.info(
        "LLM client ready (provider=%s, model=%s)",
        application.state.llm_client.provider,
        application.state.llm_client.model,
    )
    try:
        yield
    finally:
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
    return application


app: FastAPI = create_app()
