"""Unit tests for ``app.llm.openai_compatible.OpenAICompatibleClient``."""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator, Callable

import httpx
import pytest
from pydantic import SecretStr

from app.llm.base import ChatMessage, LLMClient
from app.llm.errors import (
    LLMAuthenticationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from app.llm.openai_compatible import OpenAICompatibleClient
from app.llm.retry import RetryPolicy

_SECRET_KEY = "sk-live-very-secret-test-key-do-not-log-777"


def _make_client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    max_retries: int = 2,
    api_key: str = _SECRET_KEY,
) -> tuple[OpenAICompatibleClient, list[float]]:
    """Build an OpenAICompatibleClient wired to httpx.MockTransport."""
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    policy = RetryPolicy(
        max_retries=max_retries,
        base_delay=0.5,
        max_delay=8.0,
        sleep=_fake_sleep,
        rng=lambda: 0.0,
    )
    client = OpenAICompatibleClient(
        base_url="https://api.openai.com/v1/",
        api_key=SecretStr(api_key),
        model="gpt-4o-mini",
        timeout=5.0,
        retry=policy,
        temperature=0.2,
        max_tokens=512,
        transport=httpx.MockTransport(handler),
    )
    return client, sleeps


async def test_complete_sends_expected_payload_and_headers() -> None:
    """complete() posts to /chat/completions with Bearer header and system first."""
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "Hello!"}}]},
        )

    client, _ = _make_client(_handler)
    try:
        reply = await client.complete(
            [ChatMessage(role="user", content="Hi")],
            system="You are helpful.",
        )
    finally:
        await client.aclose()

    assert reply == "Hello!"
    assert len(captured) == 1
    req = captured[0]
    assert str(req.url) == "https://api.openai.com/v1/chat/completions"
    assert req.headers["Authorization"] == f"Bearer {_SECRET_KEY}"
    body = json.loads(req.content.decode("utf-8"))
    assert body == {
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "Hi"},
        ],
        "temperature": 0.2,
        "max_tokens": 512,
        "stream": False,
    }


async def test_complete_json_mode_and_empty_api_key_for_ollama() -> None:
    """json_mode sets response_format; empty API key omits Authorization header."""
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"intent": "advising"}'}}]},
        )

    client, _ = _make_client(_handler, api_key="")
    try:
        out = await client.complete(
            [ChatMessage(role="user", content="Route this")],
            json_mode=True,
        )
    finally:
        await client.aclose()

    assert out == '{"intent": "advising"}'
    req = captured[0]
    assert "Authorization" not in req.headers
    body = json.loads(req.content.decode("utf-8"))
    assert body["response_format"] == {"type": "json_object"}


async def test_stream_parses_sse_chunks_comments_and_done() -> None:
    """stream() parses SSE deltas, ignores keep-alives/role chunks, stops at [DONE]."""
    sse_lines = [
        ": keep-alive comment",
        "",
        'data: {"choices": [{"delta": {"role": "assistant"}}]}',
        'data: {"choices": [{"delta": {"content": " Article "}}]}',
        'data: {"choices": [{"delta": {"content": "12 "}}]}',
        'data: {"choices": [{"delta": {"content": "applies."}}]}',
        'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}',
        "data: [DONE]",
    ]
    sse_body = "\n".join(sse_lines) + "\n"

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["stream"] is True
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_body.encode("utf-8"),
        )

    client, _ = _make_client(_handler)
    try:
        tokens = [
            tok
            async for tok in client.stream(
                [ChatMessage(role="user", content="Which article?")]
            )
        ]
    finally:
        await client.aclose()

    assert tokens == [" Article ", "12 ", "applies."]


async def test_429_retries_with_retry_after_then_succeeds() -> None:
    """HTTP 429 honors Retry-After and succeeds when the next attempt returns 200."""
    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "Recovered"}}]}
        )

    client, sleeps = _make_client(_handler, max_retries=2)
    try:
        result = await client.complete([ChatMessage(role="user", content="Retry me")])
    finally:
        await client.aclose()

    assert result == "Recovered"
    assert attempts == 2
    assert sleeps == [2.0]


async def test_429_exhausts_retries_and_raises_typed_rate_limit_error() -> None:
    """Persistent HTTP 429 raises LLMRateLimitError with retry_after after retries."""
    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(429, headers={"Retry-After": "3.5"})

    client, sleeps = _make_client(_handler, max_retries=2)
    try:
        with pytest.raises(LLMRateLimitError) as exc_info:
            await client.complete([ChatMessage(role="user", content="Rate limit")])
    finally:
        await client.aclose()

    assert exc_info.value.retry_after == 3.5
    assert attempts == 3
    assert sleeps == [3.5, 3.5]


async def test_read_timeout_retries_and_raises_typed_timeout_error() -> None:
    """httpx.ReadTimeout is retried and surfaces as LLMTimeoutError."""
    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("read timed out")

    client, sleeps = _make_client(_handler, max_retries=2)
    try:
        with pytest.raises(LLMTimeoutError):
            await client.complete([ChatMessage(role="user", content="Slow query")])
    finally:
        await client.aclose()

    assert attempts == 3
    assert sleeps == [0.5, 1.0]


async def test_5xx_retries_and_raises_provider_error_when_exhausted() -> None:
    """503 recovers on retry; persistent 500 raises LLMProviderError(500)."""
    calls = 0

    def _flaky_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="upstream overloaded")
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    client, _ = _make_client(_flaky_handler, max_retries=2)
    try:
        assert await client.complete([ChatMessage(role="user", content="Hi")]) == "OK"
    finally:
        await client.aclose()
    assert calls == 2

    def _down_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="internal upstream crash")

    client_down, _ = _make_client(_down_handler, max_retries=1)
    try:
        with pytest.raises(LLMProviderError) as exc_info:
            await client_down.complete([ChatMessage(role="user", content="Hi")])
    finally:
        await client_down.aclose()
    assert exc_info.value.upstream_status == 500


async def test_401_and_400_do_not_retry() -> None:
    """401 raises LLMAuthenticationError immediately; 400 raises LLMProviderError."""
    auth_calls = 0

    def _auth_handler(request: httpx.Request) -> httpx.Response:
        nonlocal auth_calls
        auth_calls += 1
        return httpx.Response(401, json={"error": {"message": "Invalid API key"}})

    client_401, sleeps_401 = _make_client(_auth_handler, max_retries=3)
    try:
        with pytest.raises(LLMAuthenticationError):
            await client_401.complete([ChatMessage(role="user", content="Hi")])
    finally:
        await client_401.aclose()
    assert auth_calls == 1
    assert sleeps_401 == []

    bad_calls = 0

    def _bad_req_handler(request: httpx.Request) -> httpx.Response:
        nonlocal bad_calls
        bad_calls += 1
        return httpx.Response(400, json={"error": {"message": "Bad request"}})

    client_400, _ = _make_client(_bad_req_handler, max_retries=3)
    try:
        with pytest.raises(LLMProviderError) as exc_info:
            await client_400.complete([ChatMessage(role="user", content="Hi")])
    finally:
        await client_400.aclose()
    assert bad_calls == 1
    assert exc_info.value.upstream_status == 400


async def test_malformed_json_or_missing_choices_raises_provider_error() -> None:
    """Invalid JSON or missing choices raises LLMProviderError."""
    client_bad_json, _ = _make_client(lambda req: httpx.Response(200, text="not-json"))
    try:
        with pytest.raises(LLMProviderError):
            await client_bad_json.complete([ChatMessage(role="user", content="Hi")])
    finally:
        await client_bad_json.aclose()

    client_no_choices, _ = _make_client(
        lambda req: httpx.Response(200, json={"unexpected": []})
    )
    try:
        with pytest.raises(LLMProviderError):
            await client_no_choices.complete([ChatMessage(role="user", content="Hi")])
    finally:
        await client_no_choices.aclose()


class _MidStreamFailStream(httpx.AsyncByteStream):
    """Yields two valid SSE chunks, then raises httpx.ReadError."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'data: {"choices": [{"delta": {"content": "Part 1 "}}]}\n\n'
        yield b'data: {"choices": [{"delta": {"content": "Part 2"}}]}\n\n'
        raise httpx.ReadError("connection reset mid-stream")

    async def aclose(self) -> None:
        return None


async def test_stream_does_not_retry_after_first_token_is_yielded() -> None:
    """Mid-stream failure yields initial tokens, raises LLMProviderError, 1 request."""
    requests_made = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests_made
        requests_made += 1
        return httpx.Response(200, stream=_MidStreamFailStream())

    client, sleeps = _make_client(_handler, max_retries=3)
    received: list[str] = []
    try:
        with pytest.raises(LLMProviderError):
            async for tok in client.stream([ChatMessage(role="user", content="Go")]):
                received.append(tok)
    finally:
        await client.aclose()

    assert received == ["Part 1 ", "Part 2"]
    assert requests_made == 1
    assert sleeps == []


async def test_api_key_never_leaks_in_logs_repr_or_exceptions(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Secret API key never appears in logs, repr(client), or raised errors."""
    caplog.set_level(logging.DEBUG)
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(500, text=f"upstream echoed {_SECRET_KEY}")

    client, _ = _make_client(_handler, max_retries=1)
    try:
        assert _SECRET_KEY not in repr(client)
        with pytest.raises(LLMProviderError) as exc_info:
            await client.complete([ChatMessage(role="user", content="Check logs")])
    finally:
        await client.aclose()

    assert _SECRET_KEY not in str(exc_info.value)
    assert _SECRET_KEY not in caplog.text


async def test_protocol_conformance_and_aclose() -> None:
    """OpenAICompatibleClient satisfies LLMClient and closes its httpx client."""
    client, _ = _make_client(
        lambda req: httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}}]}
        )
    )
    assert isinstance(client, LLMClient)
    assert client._http.is_closed is False
    await client.aclose()
    assert client._http.is_closed is True
