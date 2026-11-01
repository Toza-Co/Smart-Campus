"""Provider-agnostic LLM client layer (Task 7.7).

Usage::

    from app.llm import ChatMessage, LLMClient, build_llm_client, get_llm_client
"""

from __future__ import annotations

from app.llm.base import ChatMessage, ChatRole, LLMClient, build_message_list
from app.llm.errors import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from app.llm.factory import build_llm_client, get_llm_client
from app.llm.fake import FakeLLMClient
from app.llm.openai_compatible import OpenAICompatibleClient
from app.llm.retry import RetryPolicy, parse_retry_after

__all__ = [
    "ChatMessage",
    "ChatRole",
    "FakeLLMClient",
    "LLMAuthenticationError",
    "LLMClient",
    "LLMConfigurationError",
    "LLMError",
    "LLMProviderError",
    "LLMRateLimitError",
    "LLMTimeoutError",
    "OpenAICompatibleClient",
    "RetryPolicy",
    "build_llm_client",
    "build_message_list",
    "get_llm_client",
    "parse_retry_after",
]
