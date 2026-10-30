"""Unit and integration tests for Task 7.1 FastAPI architecture scaffolding."""

from __future__ import annotations

from typing import AsyncIterator

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, ValidationError

from app.core.config import Settings, settings
from app.core.errors import AppError
from app.db.session import get_db
from app.main import app as main_app
from app.main import create_app


class _SamplePayload(BaseModel):
    """Test-only request schema for exercising 422 validation errors."""

    username: str = Field(..., min_length=3)
    age: int = Field(..., ge=18)


class _QuotaExceededError(AppError):
    """Test-only domain subclass of AppError."""

    status_code = 429
    code = "quota_exceeded"
    message = "Advising query quota exceeded for today."


@pytest.fixture
def test_app() -> FastAPI:
    """Create an isolated FastAPI instance with test-only routes attached."""
    application = create_app()

    @application.post("/api/v1/_test/validate")
    async def _validate_route(payload: _SamplePayload) -> dict[str, str]:
        return {"username": payload.username}

    @application.get("/api/v1/_test/boom")
    async def _boom_route() -> dict[str, str]:
        raise RuntimeError("secret detail")

    @application.get("/api/v1/_test/app-error")
    async def _app_error_route() -> dict[str, str]:
        raise _QuotaExceededError()

    @application.get("/api/v1/_test/http-headers")
    async def _http_headers_route() -> dict[str, str]:
        raise HTTPException(
            status_code=401,
            detail="Bearer token expired.",
            headers={"WWW-Authenticate": 'Bearer realm="smartcampus"'},
        )

    return application


def test_validation_error_returns_unified_422_without_echoing_input(
    test_app: FastAPI,
) -> None:
    """Invalid request bodies return 422 validation_error and never echo input."""
    client = TestClient(test_app)
    sensitive_input = "super-secret-submitted-value-999"
    response = client.post(
        "/api/v1/_test/validate",
        json={"username": "ab", "age": sensitive_input},
    )

    assert response.status_code == 422
    body = response.json()
    assert set(body.keys()) == {"error"}
    err = body["error"]
    assert err["code"] == "validation_error"
    assert isinstance(err["message"], str) and err["message"]
    assert isinstance(err["details"], list) and len(err["details"]) == 2
    for item in err["details"]:
        assert set(item.keys()) == {"loc", "msg", "type"}
    assert sensitive_input not in response.text
    assert '"ab"' not in response.text


def test_not_found_and_method_not_allowed_errors(test_app: FastAPI) -> None:
    """Unknown routes return 404 not_found; wrong HTTP verb returns 405."""
    client = TestClient(test_app)

    not_found = client.get("/api/v1/does-not-exist")
    assert not_found.status_code == 404
    assert not_found.json() == {
        "error": {
            "code": "not_found",
            "message": "Not Found",
        }
    }

    wrong_method = client.post("/api/v1/health")
    assert wrong_method.status_code == 405
    assert wrong_method.json() == {
        "error": {
            "code": "method_not_allowed",
            "message": "Method Not Allowed",
        }
    }


def test_unexpected_exception_returns_generic_500_without_leaking_details(
    test_app: FastAPI,
) -> None:
    """Unhandled exceptions return 500 internal_error and strip tracebacks."""
    client = TestClient(test_app, raise_server_exceptions=False)
    response = client.get("/api/v1/_test/boom")

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "An unexpected error occurred.",
        }
    }
    assert "secret detail" not in response.text
    assert "Traceback" not in response.text


def test_app_error_subclass_returns_domain_status_and_code(
    test_app: FastAPI,
) -> None:
    """Subclasses of AppError map cleanly to their status_code, code, and message."""
    client = TestClient(test_app)
    response = client.get("/api/v1/_test/app-error")

    assert response.status_code == 429
    assert response.json() == {
        "error": {
            "code": "quota_exceeded",
            "message": "Advising query quota exceeded for today.",
        }
    }


def test_http_exception_preserves_custom_headers(test_app: FastAPI) -> None:
    """Starlette/FastAPI HTTPException headers (e.g. WWW-Authenticate) are kept."""
    client = TestClient(test_app)
    response = client.get("/api/v1/_test/http-headers")

    assert response.status_code == 401
    assert response.headers.get("www-authenticate") == 'Bearer realm="smartcampus"'
    assert response.json() == {
        "error": {
            "code": "unauthorized",
            "message": "Bearer token expired.",
        }
    }


def test_cors_preflight_allowed_and_disallowed_origins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CORS allows configured origins, blocks unknown origins, and parses CSV env."""
    parsed = Settings._parse_allowed_origins(
        "https://campus.nu.edu.eg, http://localhost:3000/"
    )
    assert parsed == ["https://campus.nu.edu.eg", "http://localhost:3000"]

    monkeypatch.setattr(settings, "ALLOWED_ORIGINS", parsed)
    application = create_app()
    client = TestClient(application)

    allowed_res = client.options(
        "/api/v1/health",
        headers={
            "Origin": "https://campus.nu.edu.eg",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization,Content-Type",
        },
    )
    assert allowed_res.status_code == 200
    assert (
        allowed_res.headers.get("access-control-allow-origin")
        == "https://campus.nu.edu.eg"
    )
    assert allowed_res.headers.get("access-control-allow-credentials") == "true"

    disallowed_res = client.options(
        "/api/v1/health",
        headers={
            "Origin": "https://malicious.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in disallowed_res.headers


def test_cors_rejects_wildcard_with_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wildcard '*' origin is rejected both in Settings validation and create_app."""
    with pytest.raises((ValidationError, ValueError)):
        Settings._validate_origins(["*"])

    monkeypatch.setattr(settings, "ALLOWED_ORIGINS", ["*"])
    with pytest.raises(ValueError, match="Wildcard"):
        create_app()


def test_health_route_unchanged() -> None:
    """GET /api/v1/health returns the exact status and payload expected by probes."""

    class _HealthyConn:
        async def fetchval(self, query: str, timeout: float | None = None) -> int:
            return 1

    async def _healthy_db() -> AsyncIterator[_HealthyConn]:
        yield _HealthyConn()

    main_app.dependency_overrides[get_db] = _healthy_db
    try:
        client = TestClient(main_app)
        response = client.get("/api/v1/health")
    finally:
        main_app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": settings.SERVICE_NAME,
        "environment": settings.ENVIRONMENT,
    }


def test_main_app_exposes_openapi_schema() -> None:
    """The module-level app.main:app exposes GET /openapi.json with 200 OK."""
    client = TestClient(main_app)
    response = client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == settings.PROJECT_NAME
    assert "/api/v1/health" in schema["paths"]
