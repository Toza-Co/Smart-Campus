"""Automated baseline unit tests for FastAPI health check."""

from typing import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.session import get_db
from app.main import app


class _HealthyConn:
    """Stub connection whose ``SELECT 1`` probe always succeeds."""

    async def fetchval(self, query: str, timeout: float | None = None) -> int:
        return 1


async def _healthy_db() -> AsyncIterator[_HealthyConn]:
    yield _HealthyConn()


@pytest.mark.asyncio
async def test_health_check() -> None:
    """Verify that the /api/v1/health endpoint returns 200 OK and healthy status."""
    app.dependency_overrides[get_db] = _healthy_db
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/api/v1/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "healthy"
    assert payload["service"] == "smart-campus-api"


@pytest.mark.asyncio
async def test_root_endpoint() -> None:
    """Verify that the root GET / endpoint returns 200 OK and welcome message."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/")

    assert response.status_code == 200
    payload = response.json()
    assert "message" in payload
