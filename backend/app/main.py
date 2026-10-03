"""Smart Campus FastAPI entrypoint."""

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings

app = FastAPI(
    title=settings.PROJECT_NAME,
    version="0.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# Allow the local Next.js dev server to call the API from the browser
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

api_v1 = APIRouter(prefix=settings.API_V1_PREFIX)


@app.get("/", tags=["root"])
async def root() -> dict[str, str]:
    """Basic service information."""
    return {
        "message": f"Welcome to the {settings.PROJECT_NAME}",
        "environment": settings.ENVIRONMENT,
        "docs": "/docs",
    }


@api_v1.get("/health", tags=["health"])
async def health_check() -> dict[str, str]:
    """Liveness probe used by the Docker Compose health check."""
    return {"status": "healthy", "service": settings.SERVICE_NAME}


app.include_router(api_v1)
