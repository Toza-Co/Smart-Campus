"""Unit and integration tests for ``app.llm.errors``."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.errors import AppError
from app.llm.errors import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from app.main import create_app


@pytest.mark.parametrize(
    ("exc_cls", "expected_status", "expected_code"),
    [
        (LLMError, 502, "llm_error"),
        (LLMTimeoutError, 504, "llm_timeout"),
        (LLMRateLimitError, 429, "llm_rate_limited"),
        (LLMAuthenticationError, 502, "llm_auth_error"),
        (LLMProviderError, 502, "llm_provider_error"),
        (LLMConfigurationError, 500, "llm_configuration_error"),
    ],
)
def test_llm_error_hierarchy_attributes(
    exc_cls: type[LLMError],
    expected_status: int,
    expected_code: str,
) -> None:
    """Every LLM error subclasses AppError and LLMError with typed metadata."""
    err = exc_cls()
    assert isinstance(err, AppError)
    assert isinstance(err, LLMError)
    assert err.status_code == expected_status
    assert err.code == expected_code
    assert err.message


def test_rate_limit_and_provider_error_extra_fields() -> None:
    """LLMRateLimitError stores retry_after; LLMProviderError stores upstream_status."""
    rate_err = LLMRateLimitError(retry_after=2.5)
    assert rate_err.retry_after == 2.5

    prov_err = LLMProviderError("Upstream failed.", upstream_status=503)
    assert prov_err.upstream_status == 503
    assert prov_err.message == "Upstream failed."


def test_llm_errors_render_as_unified_json_envelope() -> None:
    """FastAPI global error handlers serialize LLM errors without stack traces."""
    application = create_app()

    @application.get("/api/v1/_test/llm-rate-limit")
    async def _rate_limit_route() -> dict[str, str]:
        raise LLMRateLimitError()

    @application.get("/api/v1/_test/llm-timeout")
    async def _timeout_route() -> dict[str, str]:
        raise LLMTimeoutError()

    client = TestClient(application)

    res_429 = client.get("/api/v1/_test/llm-rate-limit")
    assert res_429.status_code == 429
    assert res_429.json() == {
        "error": {
            "code": "llm_rate_limited",
            "message": "The language model is rate limited. Please retry shortly.",
        }
    }

    res_504 = client.get("/api/v1/_test/llm-timeout")
    assert res_504.status_code == 504
    assert res_504.json() == {
        "error": {
            "code": "llm_timeout",
            "message": "The language model did not respond in time.",
        }
    }
