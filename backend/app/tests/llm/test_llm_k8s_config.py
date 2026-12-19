"""LLM key rules at startup, key secrecy in logs, and the k8s manifests (Task 1.8).

Only a distinctive fake key is used here; no real key or tunnel URL.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
import yaml
from pydantic import SecretStr, ValidationError

from app.core import config as config_module
from app.core.config import Settings
from app.llm.base import ChatMessage
from app.llm.errors import LLMAuthenticationError, LLMTimeoutError
from app.llm.openai_compatible import OpenAICompatibleClient
from app.llm.retry import RetryPolicy

FAKE_KEY = "test-fake-key-9f3a"
# Contains a placeholder marker but stays distinctive, so leaks are detectable.
FAKE_PLACEHOLDER_KEY = "test-fake-key-9f3a-placeholder"

_REPO_ROOT = Path(__file__).resolve().parents[4]
_K8S = _REPO_ROOT / "k8s"

NEW_LLM_CONFIGMAP_KEYS = (
    "LLM_PROVIDER",
    "LLM_BASE_URL",
    "DEFAULT_LLM_MODEL",
    "LLM_TIMEOUT_SECONDS",
    "LLM_MAX_RETRIES",
    "LLM_RETRY_BACKOFF_SECONDS",
    "LLM_RETRY_MAX_BACKOFF_SECONDS",
    "LLM_TEMPERATURE",
    "LLM_MAX_TOKENS",
)


def _make_settings(**overrides: Any) -> Settings:
    """Isolated Settings with safe non-LLM values (strong DB password, no DEBUG)."""
    base: dict[str, Any] = {
        "POSTGRES_USER": "test_user",
        "POSTGRES_PASSWORD": SecretStr("strong_test_password_123"),
        "POSTGRES_SERVER": "localhost",
        "POSTGRES_PORT": 5432,
        "POSTGRES_DB": "test_db",
        "ENVIRONMENT": "development",
        "DEBUG": False,
        "ALLOWED_ORIGINS": ["https://campus.example.edu"],
        # CI sets placeholder values for these; production would reject them.
        "OPENAI_API_KEY": SecretStr(""),
        "HUGGINGFACE_API_KEY": SecretStr(""),
    }
    base.update(overrides)
    return Settings(**base)


def _assert_no_key(*texts: str, key: str = FAKE_KEY) -> None:
    for text in texts:
        assert key not in text


def _error_texts(exc: BaseException) -> tuple[str, ...]:
    """What gets printed or logged for an error: its message, repr and traceback.

    ``ValidationError.errors()`` would still carry the raw input by default;
    nothing in the app logs it for Settings, so only the rendered parts and the
    input-free error details are checked.
    """
    texts = [str(exc), repr(exc)]
    if isinstance(exc, ValidationError):
        texts.append(repr(exc.errors(include_input=False)))
    return tuple(texts)


# --------------------------------------------------------------------------- #
# 1-4. Startup rules for LLM_API_KEY
# --------------------------------------------------------------------------- #
def test_production_openai_compatible_with_empty_key_refuses_to_start() -> None:
    with pytest.raises(ValidationError) as exc_info:
        _make_settings(
            ENVIRONMENT="production",
            LLM_PROVIDER="openai_compatible",
            LLM_API_KEY=SecretStr(""),
        )
    assert "LLM_API_KEY is required" in str(exc_info.value)


def test_whitespace_only_key_counts_as_empty() -> None:
    with pytest.raises(ValidationError, match="LLM_API_KEY is required"):
        _make_settings(
            ENVIRONMENT="production",
            LLM_PROVIDER="openai_compatible",
            LLM_API_KEY="   ",
        )


def test_production_openai_compatible_with_placeholder_key_refuses_to_start() -> None:
    with pytest.raises(ValidationError) as exc_info:
        _make_settings(
            ENVIRONMENT="production",
            LLM_PROVIDER="openai_compatible",
            LLM_API_KEY=SecretStr(FAKE_PLACEHOLDER_KEY),
        )
    assert "LLM_API_KEY is still a placeholder value" in str(exc_info.value)
    _assert_no_key(*_error_texts(exc_info.value))


def test_staging_openai_compatible_with_empty_key_refuses_to_start() -> None:
    with pytest.raises(ValidationError, match="LLM_API_KEY is required"):
        _make_settings(
            ENVIRONMENT="staging",
            LLM_PROVIDER="openai_compatible",
            LLM_API_KEY=SecretStr(""),
        )


def test_staging_openai_compatible_with_real_looking_key_is_accepted() -> None:
    cfg = _make_settings(
        ENVIRONMENT="staging",
        LLM_PROVIDER="openai_compatible",
        LLM_API_KEY=SecretStr(FAKE_KEY),
    )
    assert cfg.LLM_API_KEY.get_secret_value() == FAKE_KEY


def test_production_openai_compatible_with_real_looking_key_is_accepted() -> None:
    cfg = _make_settings(
        ENVIRONMENT="production",
        LLM_PROVIDER="openai_compatible",
        LLM_API_KEY=SecretStr(FAKE_KEY),
    )
    assert cfg.is_production


@pytest.mark.parametrize("environment", ["development", "staging", "production"])
def test_fake_provider_needs_no_key_in_any_environment(environment: str) -> None:
    cfg = _make_settings(
        ENVIRONMENT=environment, LLM_PROVIDER="fake", LLM_API_KEY=SecretStr("")
    )
    assert cfg.LLM_PROVIDER == "fake"


def test_development_openai_compatible_allows_empty_key_for_local_ollama() -> None:
    cfg = _make_settings(
        ENVIRONMENT="development",
        LLM_PROVIDER="openai_compatible",
        LLM_API_KEY=SecretStr(""),
    )
    assert cfg.LLM_API_KEY.get_secret_value() == ""


# --------------------------------------------------------------------------- #
# 5. The key never appears in logs, exception messages or repr
# --------------------------------------------------------------------------- #
def test_config_summary_and_config_failure_never_show_the_key(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    log = logging.getLogger("smartcampus.test.config")

    # Startup / config summary
    cfg = _make_settings(
        ENVIRONMENT="staging",
        LLM_PROVIDER="openai_compatible",
        LLM_API_KEY=SecretStr(FAKE_KEY),
    )
    log.debug("config summary: %s", cfg.safe_summary())
    log.debug("settings repr: %r", cfg)
    _assert_no_key(repr(cfg), str(cfg), str(cfg.safe_summary()))

    # Configuration failure, built directly ...
    with pytest.raises(ValidationError) as exc_info:
        _make_settings(
            ENVIRONMENT="production",
            LLM_PROVIDER="openai_compatible",
            LLM_API_KEY=SecretStr(FAKE_PLACEHOLDER_KEY),
        )
    log.exception("config failed", exc_info=exc_info.value)
    _assert_no_key(*_error_texts(exc_info.value))

    # ... and through the real startup loader reading the environment.
    for name, value in {
        "ENVIRONMENT": "production",
        "DEBUG": "False",
        "POSTGRES_USER": "test_user",
        "POSTGRES_PASSWORD": "strong_test_password_123",
        "POSTGRES_SERVER": "localhost",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "test_db",
        "ALLOWED_ORIGINS": "https://campus.example.edu",
        "OPENAI_API_KEY": "",
        "HUGGINGFACE_API_KEY": "",
        "LLM_PROVIDER": "openai_compatible",
        "LLM_API_KEY": FAKE_PLACEHOLDER_KEY,
    }.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as loader_exc:
        config_module._load_settings()
    log.exception("startup failed", exc_info=loader_exc.value)
    captured = capsys.readouterr()

    _assert_no_key(*_error_texts(loader_exc.value), captured.out, captured.err)
    _assert_no_key(caplog.text, *(r.getMessage() for r in caplog.records))


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> OpenAICompatibleClient:
    async def _no_sleep(_: float) -> None:
        return None

    return OpenAICompatibleClient(
        base_url="https://colab-tunnel.invalid/v1",
        api_key=SecretStr(FAKE_KEY),
        model="qwen2.5:7b-instruct",
        timeout=60.0,
        retry=RetryPolicy(
            max_retries=1, base_delay=1.0, max_delay=5.0, sleep=_no_sleep
        ),
        transport=httpx.MockTransport(handler),
    )


async def test_llm_401_and_timeout_never_show_the_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    seen_auth: list[str] = []

    def _unauthorized(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization", ""))
        # A hostile upstream echoing the key back must not leak it either.
        return httpx.Response(401, text=f"bad key {FAKE_KEY}")

    def _timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out (key {FAKE_KEY})", request=request)

    errors: list[BaseException] = []
    for handler, expected in (
        (_unauthorized, LLMAuthenticationError),
        (_timeout, LLMTimeoutError),
    ):
        client = _client(handler)
        try:
            _assert_no_key(repr(client))
            with pytest.raises(expected) as exc_info:
                await client.complete([ChatMessage(role="user", content="hi")])
            errors.append(exc_info.value)
            with pytest.raises(expected) as stream_info:
                async for _ in client.stream([ChatMessage(role="user", content="hi")]):
                    pass
            errors.append(stream_info.value)
        finally:
            await client.aclose()

    # The key was really sent (so the test exercises the secret path) ...
    assert seen_auth and all(h == f"Bearer {FAKE_KEY}" for h in seen_auth)
    # ... and shows up in no error text or log record.
    for err in errors:
        _assert_no_key(*_error_texts(err))
    _assert_no_key(caplog.text, *(r.getMessage() for r in caplog.records))


# --------------------------------------------------------------------------- #
# 7. Manifests
# --------------------------------------------------------------------------- #
def _load_manifest(name: str) -> dict[str, Any]:
    with open(_K8S / name, encoding="utf-8") as fh:
        doc: dict[str, Any] = yaml.safe_load(fh)
    return doc


def test_configmap_has_every_llm_key_and_safe_defaults() -> None:
    data = _load_manifest("configmap.yaml")["data"]
    missing = [key for key in NEW_LLM_CONFIGMAP_KEYS if key not in data]
    assert missing == []
    assert data["LLM_PROVIDER"] == "fake"
    assert data["DEFAULT_LLM_MODEL"] == "qwen2.5:7b-instruct"
    # No real tunnel URL is committed: the host is reserved (.invalid).
    assert re.fullmatch(r"https://[a-z0-9.-]+\.invalid/v1", data["LLM_BASE_URL"])
    assert "LLM_API_KEY" not in data

    # Every value is accepted by Settings (the ConfigMap must not break boot).
    llm_values = {key: data[key] for key in NEW_LLM_CONFIGMAP_KEYS}
    cfg = _make_settings(ENVIRONMENT=data["ENVIRONMENT"], **llm_values)
    assert cfg.LLM_TIMEOUT_SECONDS >= 60
    assert cfg.LLM_MAX_RETRIES == 1


def test_secret_contains_only_placeholders() -> None:
    secret = _load_manifest("secret.yaml")
    values: dict[str, str] = secret["stringData"]
    assert "LLM_API_KEY" in values
    assert "data" not in secret  # no pre-encoded values hiding real secrets
    for name, value in values.items():
        if name == "POSTGRES_PASSWORD":
            # The staging demo password, also in .env.example / docker-compose.
            continue
        assert "placeholder" in value.lower(), name


async def test_connect_timeout_is_short_and_generation_keeps_the_full_timeout() -> None:
    def _ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    client = _client(_ok)
    try:
        timeout = client._http.timeout
        assert timeout.connect == 10.0
        assert timeout.read == 60.0
        assert timeout.write == 60.0
    finally:
        await client.aclose()
