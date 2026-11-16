"""Factory and FastAPI dependency for the shared ``LLMClient``."""

from __future__ import annotations

from fastapi import Request

from app.core.config import Settings, settings
from app.llm.base import LLMClient
from app.llm.errors import LLMConfigurationError
from app.llm.fake import FakeLLMClient
from app.llm.openai_compatible import OpenAICompatibleClient
from app.llm.retry import RetryPolicy


def build_llm_client(s: Settings = settings) -> LLMClient:
    """Instantiate the ``LLMClient`` selected by ``s.LLM_PROVIDER``."""
    if s.LLM_PROVIDER == "fake":
        return FakeLLMClient(model=s.DEFAULT_LLM_MODEL)
    if s.LLM_PROVIDER == "openai_compatible":
        return OpenAICompatibleClient(
            base_url=s.LLM_BASE_URL,
            api_key=s.LLM_API_KEY,
            model=s.DEFAULT_LLM_MODEL,
            timeout=s.LLM_TIMEOUT_SECONDS,
            retry=RetryPolicy.from_settings(s),
            temperature=s.LLM_TEMPERATURE,
            max_tokens=s.LLM_MAX_TOKENS,
        )
    raise LLMConfigurationError(f"Unknown LLM_PROVIDER {s.LLM_PROVIDER!r}")


def get_llm_client(request: Request) -> LLMClient:
    """FastAPI dependency returning the shared ``LLMClient`` from app state."""
    client: LLMClient | None = getattr(request.app.state, "llm_client", None)
    if client is None:
        raise LLMConfigurationError("LLM client is not initialised.")
    return client
