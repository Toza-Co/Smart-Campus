"""Typed domain exception hierarchy for the LLM client layer."""

from __future__ import annotations

from app.core.errors import AppError


class LLMError(AppError):
    """Base class for every failure talking to a language model."""

    status_code: int = 502
    code: str = "llm_error"
    message: str = "The language model service failed to respond."


class LLMTimeoutError(LLMError):
    """Raised when an LLM request exceeds the configured timeout."""

    status_code: int = 504
    code: str = "llm_timeout"
    message: str = "The language model did not respond in time."


class LLMRateLimitError(LLMError):
    """Raised when the upstream LLM provider returns HTTP 429 after retries."""

    status_code: int = 429
    code: str = "llm_rate_limited"
    message: str = "The language model is rate limited. Please retry shortly."

    def __init__(
        self,
        message: str | None = None,
        *,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after: float | None = retry_after


class LLMAuthenticationError(LLMError):
    """Raised when upstream rejects server credentials (401/403).

    Returns 502 to API callers because the server's LLM key is misconfigured,
    not the end user's session.
    """

    status_code: int = 502
    code: str = "llm_auth_error"
    message: str = "The language model service rejected the server credentials."


class LLMProviderError(LLMError):
    """Raised on upstream 5xx, non-auth 4xx, transport, or payload errors."""

    status_code: int = 502
    code: str = "llm_provider_error"
    message: str = "The language model service returned an invalid or failed response."

    def __init__(
        self,
        message: str | None = None,
        *,
        upstream_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.upstream_status: int | None = upstream_status


class LLMConfigurationError(LLMError):
    """Raised when the LLM client is missing or misconfigured."""

    status_code: int = 500
    code: str = "llm_configuration_error"
    message: str = "The language model client is misconfigured."
