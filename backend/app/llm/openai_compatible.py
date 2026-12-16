"""OpenAI-compatible ``/chat/completions`` client built on ``httpx``."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator, Sequence

import httpx
from pydantic import SecretStr

from app.llm.base import ChatMessage, build_message_list
from app.llm.errors import (
    LLMAuthenticationError,
    LLMError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from app.llm.health import LLMHealthStatus
from app.llm.retry import RetryPolicy, parse_retry_after

logger = logging.getLogger(__name__)

# Upper bound for opening a connection (TCP + TLS) to the LLM endpoint.
CONNECT_TIMEOUT_SECONDS: float = 10.0


def _map_status_error(response: httpx.Response) -> tuple[LLMError, bool, float | None]:
    """Map a non-2xx ``httpx.Response`` to ``(error, retryable, retry_after)``."""
    status = response.status_code
    if status == 429:
        retry_after = parse_retry_after(response.headers.get("Retry-After"))
        return LLMRateLimitError(retry_after=retry_after), True, retry_after
    if status in (401, 403):
        return LLMAuthenticationError(), False, None
    if 500 <= status <= 599:
        return LLMProviderError(upstream_status=status), True, None
    return LLMProviderError(upstream_status=status), False, None


def _map_transport_error(exc: httpx.HTTPError) -> tuple[LLMError, bool]:
    """Map an ``httpx.HTTPError`` to ``(error, retryable)``."""
    if isinstance(exc, httpx.TimeoutException):
        return LLMTimeoutError(), True
    return LLMProviderError("Could not reach the language model service."), True


class OpenAICompatibleClient:
    """``LLMClient`` for any OpenAI-style ``POST {base_url}/chat/completions`` API.

    Works with OpenAI, Google Gemini (OpenAI compatibility endpoint), Groq,
    OpenRouter, Together, and local Ollama / vLLM without vendor SDKs.
    """

    provider: str = "openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        model: str,
        timeout: float,
        retry: RetryPolicy,
        temperature: float = 0.2,
        max_tokens: int = 1024,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url: str = base_url.rstrip("/")
        self.model: str = model
        self._retry: RetryPolicy = retry
        self._temperature: float = temperature
        self._max_tokens: int = max_tokens

        headers: dict[str, str] = {"Content-Type": "application/json"}
        raw_key = api_key.get_secret_value().strip()
        if raw_key:
            headers["Authorization"] = f"Bearer {raw_key}"

        self._http: httpx.AsyncClient = httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            # A dead tunnel should fail fast; generation keeps the full timeout.
            timeout=httpx.Timeout(
                timeout, connect=min(timeout, CONNECT_TIMEOUT_SECONDS)
            ),
            transport=transport,
        )

    def __repr__(self) -> str:
        return (
            f"OpenAICompatibleClient("
            f"base_url={self._base_url!r}, model={self.model!r})"
        )

    def _build_payload(
        self,
        messages: Sequence[ChatMessage],
        system: str | None,
        *,
        stream: bool,
        json_mode: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": build_message_list(messages, system),
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
            "stream": stream,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        system: str | None = None,
        *,
        json_mode: bool = False,
    ) -> str:
        """Send a non-streaming completion request with retry on transient errors."""
        payload = self._build_payload(
            messages, system, stream=False, json_mode=json_mode
        )
        start = time.perf_counter()
        max_attempts = self._retry.max_retries + 1

        for attempt in range(max_attempts):
            try:
                response = await self._http.post("/chat/completions", json=payload)
            except httpx.HTTPError as exc:
                mapped_err, retryable = _map_transport_error(exc)
                if retryable and attempt < self._retry.max_retries:
                    delay = self._retry.backoff(attempt)
                    logger.warning(
                        "LLM transport error, retrying "
                        "(provider=%s model=%s attempt=%d/%d error=%s delay=%.2fs)",
                        self.provider,
                        self.model,
                        attempt + 1,
                        max_attempts,
                        mapped_err.code,
                        delay,
                    )
                    await self._retry.sleep(delay)
                    continue
                raise mapped_err from exc

            if response.status_code >= 400:
                mapped_err, retryable, retry_after = _map_status_error(response)
                if retryable and attempt < self._retry.max_retries:
                    delay = self._retry.backoff(attempt, retry_after=retry_after)
                    logger.warning(
                        "LLM transient HTTP status, retrying "
                        "(provider=%s model=%s attempt=%d/%d status=%d delay=%.2fs)",
                        self.provider,
                        self.model,
                        attempt + 1,
                        max_attempts,
                        response.status_code,
                        delay,
                    )
                    await self._retry.sleep(delay)
                    continue
                raise mapped_err

            content = _extract_complete_content(response)
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            logger.info(
                "LLM call ok (provider=%s model=%s mode=complete "
                "elapsed_ms=%d attempts=%d)",
                self.provider,
                self.model,
                elapsed_ms,
                attempt + 1,
            )
            return content

        raise LLMProviderError()  # pragma: no cover

    async def stream(
        self, messages: Sequence[ChatMessage], system: str | None = None
    ) -> AsyncIterator[str]:
        """Stream SSE completion deltas, retrying only before the first token."""
        payload = self._build_payload(messages, system, stream=True)
        start = time.perf_counter()
        max_attempts = self._retry.max_retries + 1

        for attempt in range(max_attempts):
            yielded_any = False
            try:
                async with self._http.stream(
                    "POST", "/chat/completions", json=payload
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        mapped_err, retryable, retry_after = _map_status_error(response)
                        if retryable and attempt < self._retry.max_retries:
                            delay = self._retry.backoff(
                                attempt, retry_after=retry_after
                            )
                            logger.warning(
                                "LLM transient HTTP status on stream, retrying "
                                "(provider=%s model=%s attempt=%d/%d "
                                "status=%d delay=%.2fs)",
                                self.provider,
                                self.model,
                                attempt + 1,
                                max_attempts,
                                response.status_code,
                                delay,
                            )
                            await self._retry.sleep(delay)
                            continue
                        raise mapped_err

                    async for line in response.aiter_lines():
                        stripped = line.strip()
                        if not stripped or stripped.startswith(":"):
                            continue
                        if not stripped.startswith("data:"):
                            continue
                        data_str = stripped[len("data:") :].strip()
                        if data_str == "[DONE]":
                            break
                        delta = _extract_stream_delta(data_str)
                        if delta:
                            yielded_any = True
                            yield delta

                    elapsed_ms = int((time.perf_counter() - start) * 1000)
                    logger.info(
                        "LLM call ok (provider=%s model=%s mode=stream "
                        "elapsed_ms=%d attempts=%d)",
                        self.provider,
                        self.model,
                        elapsed_ms,
                        attempt + 1,
                    )
                    return

            except httpx.HTTPError as exc:
                mapped_err, retryable = _map_transport_error(exc)
                if not yielded_any and retryable and attempt < self._retry.max_retries:
                    delay = self._retry.backoff(attempt)
                    logger.warning(
                        "LLM stream transport error before first token, retrying "
                        "(provider=%s model=%s attempt=%d/%d error=%s delay=%.2fs)",
                        self.provider,
                        self.model,
                        attempt + 1,
                        max_attempts,
                        mapped_err.code,
                        delay,
                    )
                    await self._retry.sleep(delay)
                    continue
                raise mapped_err from exc

    async def check_health(self, timeout: float) -> LLMHealthStatus:
        """Cheap authenticated reachability check: ``GET {base_url}/models``.

        Listing models needs the key (the Colab proxy rejects requests without
        it) but runs no generation, so it never competes with a chat answer on
        the GPU. ``ok`` only if the configured model is listed. No retries; any
        failure maps to a status word and nothing upstream is logged.
        """
        try:
            response = await asyncio.wait_for(
                self._http.get("/models", timeout=timeout), timeout=timeout
            )
        except (asyncio.TimeoutError, httpx.HTTPError) as exc:
            logger.debug("LLM health check failed (error_type=%s)", type(exc).__name__)
            return "down"

        if response.status_code in (401, 403):
            return "unauthorized"
        if not 200 <= response.status_code < 300:
            return "down"
        try:
            data = response.json()
        except ValueError:
            return "down"
        models = data.get("data") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return "down"
        listed = {m.get("id") for m in models if isinstance(m, dict)}
        return "ok" if self.model in listed else "down"

    async def aclose(self) -> None:
        """Close the underlying ``httpx.AsyncClient``."""
        await self._http.aclose()


def _extract_complete_content(response: httpx.Response) -> str:
    """Validate and return ``choices[0].message.content`` from a JSON response."""
    try:
        data = response.json()
    except ValueError as exc:
        raise LLMProviderError("Malformed JSON response from language model.") from exc

    if not isinstance(data, dict):
        raise LLMProviderError("Malformed response from language model.")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMProviderError("Malformed response from language model.")
    first = choices[0]
    if not isinstance(first, dict):
        raise LLMProviderError("Malformed response from language model.")
    message = first.get("message")
    if not isinstance(message, dict):
        raise LLMProviderError("Malformed response from language model.")
    content = message.get("content")
    if not isinstance(content, str):
        raise LLMProviderError("Malformed response from language model.")
    return content


def _extract_stream_delta(data_str: str) -> str | None:
    """Parse one SSE JSON line and return ``choices[0].delta.content`` if present."""
    try:
        chunk = json.loads(data_str)
    except ValueError as exc:
        raise LLMProviderError("Malformed SSE chunk from language model.") from exc

    if not isinstance(chunk, dict):
        raise LLMProviderError("Malformed SSE chunk from language model.")
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        raise LLMProviderError("Malformed SSE chunk from language model.")
    delta = first.get("delta")
    if not isinstance(delta, dict):
        return None
    content = delta.get("content")
    if isinstance(content, str) and content:
        return content
    return None
