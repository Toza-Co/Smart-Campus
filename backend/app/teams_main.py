"""Bot-only ASGI app for the Microsoft Teams bot (Task 7.16).

Serves exactly one route, ``POST /api/v1/teams/messages``. This is the only
process the public tunnel (or a future ingress) may point at: no student-data
route (transcripts, dashboard, degree audit, advising, chat sessions), no
health, docs or OpenAPI routes exist here.

Run it next to the main API, on its own port::

    uvicorn app.teams_main:app --host 0.0.0.0 --port 3978 --workers 1

One worker only: the rate limits and duplicate-delivery check live in memory.
It reuses the main app's lifespan (DB pool for retrieval, LLM client,
embedder warm-up, cancelling bot turns at shutdown), so it needs the same
environment as the API.
"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI

from app.api.v1.teams import router as teams_router
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.llm.health import LLMHealthCache
from app.main import lifespan


def create_teams_app() -> FastAPI:
    """The bot-only application: the Teams route and nothing else."""
    application = FastAPI(
        title=f"{settings.PROJECT_NAME} Teams bot",
        version=settings.VERSION,
        debug=False,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    register_exception_handlers(application)
    bot_router = APIRouter(prefix=settings.API_V1_PREFIX)
    bot_router.include_router(teams_router)
    application.include_router(bot_router)
    application.state.llm_health_cache = LLMHealthCache()
    return application


app: FastAPI = create_teams_app()
