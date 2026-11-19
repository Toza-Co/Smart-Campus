"""Unit and integration tests for ``app.llm.factory`` and app lifespan wiring."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.db import session as db_session
from app.llm.base import LLMClient
from app.llm.errors import LLMConfigurationError
from app.llm.factory import build_llm_client, get_llm_client
from app.llm.fake import FakeLLMClient
from app.llm.openai_compatible import OpenAICompatibleClient
from app.main import create_app


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "POSTGRES_USER": "test_user",
        "POSTGRES_PASSWORD": SecretStr("strong_test_password_123"),
        "POSTGRES_SERVER": "localhost",
        "POSTGRES_PORT": 5432,
        "POSTGRES_DB": "test_db",
        "ENVIRONMENT": "development",
        "DEBUG": False,
    }
    base.update(overrides)
    return Settings(**base)


async def test_build_llm_client_selects_fake_or_openai_compatible() -> None:
    """build_llm_client returns FakeLLMClient or OpenAICompatibleClient by setting."""
    fake_cfg = _make_settings(LLM_PROVIDER="fake", DEFAULT_LLM_MODEL="fake-v1")
    fake_client = build_llm_client(fake_cfg)
    assert isinstance(fake_client, FakeLLMClient)
    assert fake_client.model == "fake-v1"
    await fake_client.aclose()

    real_cfg = _make_settings(
        LLM_PROVIDER="openai_compatible",
        LLM_BASE_URL="https://api.groq.com/openai/v1/",
        LLM_API_KEY=SecretStr("gsk-test-key"),
        DEFAULT_LLM_MODEL="llama-3.3-70b-versatile",
    )
    real_client = build_llm_client(real_cfg)
    try:
        assert isinstance(real_client, OpenAICompatibleClient)
        assert real_client.model == "llama-3.3-70b-versatile"
        assert real_client._base_url == "https://api.groq.com/openai/v1"
    finally:
        await real_client.aclose()


def test_build_llm_client_raises_on_unknown_provider() -> None:
    """Corrupted LLM_PROVIDER raises LLMConfigurationError."""
    cfg = _make_settings(LLM_PROVIDER="fake")
    object.__setattr__(cfg, "LLM_PROVIDER", "unrecognized")
    with pytest.raises(LLMConfigurationError):
        build_llm_client(cfg)


def test_get_llm_client_dependency_returns_500_when_uninitialised() -> None:
    """get_llm_client raises LLMConfigurationError if lifespan was not run."""
    application = create_app()

    @application.get("/api/v1/_test/llm-dep")
    async def _llm_route(
        client: LLMClient = Depends(get_llm_client),
    ) -> dict[str, str]:
        return {"provider": client.provider, "model": client.model}

    res = TestClient(application).get("/api/v1/_test/llm-dep")
    assert res.status_code == 500
    assert res.json() == {
        "error": {
            "code": "llm_configuration_error",
            "message": "LLM client is not initialised.",
        }
    }


def test_lifespan_initialises_and_closes_llm_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FastAPI lifespan creates app.state.llm_client on startup and closes it."""

    class _FakePool:
        closed = False

        async def close(self) -> None:
            self.closed = True

    pool = _FakePool()

    async def _fake_create_pool(**kwargs: Any) -> _FakePool:
        return pool

    monkeypatch.setattr(db_session.asyncpg, "create_pool", _fake_create_pool)

    application = create_app()

    @application.get("/api/v1/_test/llm-dep")
    async def _llm_route(
        client: LLMClient = Depends(get_llm_client),
    ) -> dict[str, str]:
        return {"provider": client.provider, "model": client.model}

    with TestClient(application) as client:
        res = client.get("/api/v1/_test/llm-dep")
        assert res.status_code == 200
        assert res.json()["provider"] == "fake"
        llm_instance = application.state.llm_client
        assert isinstance(llm_instance, FakeLLMClient)
        assert llm_instance.closed is False

    assert llm_instance.closed is True
    assert application.state.llm_client is None
    assert pool.closed is True
