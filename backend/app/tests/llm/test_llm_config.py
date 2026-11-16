"""Tests for LLM client settings in ``app.core.config``."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings


def _make_settings(**overrides: Any) -> Settings:
    """Build an isolated Settings instance with required DB defaults."""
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


def test_llm_settings_defaults() -> None:
    """Default LLM provider is 'fake' with sensible timeout and retry bounds."""
    cfg = _make_settings()
    assert cfg.LLM_PROVIDER == "fake"
    assert cfg.LLM_BASE_URL == "https://api.openai.com/v1"
    assert cfg.LLM_API_KEY.get_secret_value() == ""
    assert cfg.LLM_TIMEOUT_SECONDS == 30.0
    assert cfg.LLM_MAX_RETRIES == 2
    assert cfg.LLM_RETRY_BACKOFF_SECONDS == 0.5
    assert cfg.LLM_RETRY_MAX_BACKOFF_SECONDS == 8.0
    assert cfg.LLM_TEMPERATURE == 0.2
    assert cfg.LLM_MAX_TOKENS == 1024


def test_llm_provider_rejects_unknown_value() -> None:
    """Unknown LLM_PROVIDER values fail validation immediately."""
    with pytest.raises(ValidationError):
        _make_settings(LLM_PROVIDER="nope")


def test_llm_base_url_strips_trailing_slash_and_validates_scheme() -> None:
    """LLM_BASE_URL strips trailing slashes and requires http(s)://."""
    cfg = _make_settings(
        LLM_PROVIDER="openai_compatible",
        LLM_BASE_URL="https://api.groq.com/openai/v1/",
    )
    assert cfg.LLM_BASE_URL == "https://api.groq.com/openai/v1"

    with pytest.raises(ValidationError):
        _make_settings(LLM_BASE_URL="ftp://invalid.example.com/v1")


def test_llm_api_key_never_appears_in_repr_or_safe_summary() -> None:
    """LLM_API_KEY is masked in repr() and boolean-only in safe_summary()."""
    secret = "sk-super-secret-llm-key-value-999"
    cfg = _make_settings(
        LLM_PROVIDER="openai_compatible",
        LLM_API_KEY=SecretStr(secret),
    )

    assert secret not in repr(cfg)
    summary = cfg.safe_summary()
    assert secret not in str(summary)
    assert summary["llm_provider"] == "openai_compatible"
    assert summary["llm_base_url"] == "https://api.openai.com/v1"
    assert summary["llm_key_set"] is True


def test_production_rejects_placeholder_llm_api_key() -> None:
    """ENVIRONMENT=production rejects placeholder LLM_API_KEY values."""
    with pytest.raises(ValidationError):
        _make_settings(
            ENVIRONMENT="production",
            OPENAI_API_KEY=SecretStr("sk-real-key-1"),
            HUGGINGFACE_API_KEY=SecretStr("hf-real-key-2"),
            LLM_API_KEY=SecretStr("your_llm_api_key"),
        )
