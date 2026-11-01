"""Unit tests for ``app.llm.fake.FakeLLMClient``."""

from __future__ import annotations

import json

import pytest

from app.llm.base import ChatMessage, LLMClient
from app.llm.errors import LLMRateLimitError, LLMTimeoutError
from app.llm.fake import FakeLLMClient


async def test_fake_client_implements_protocol_and_matches_stream_and_complete() -> (
    None
):
    """FakeLLMClient satisfies LLMClient and yields tokens equal to complete()."""
    client = FakeLLMClient(model="test-fake")
    assert isinstance(client, LLMClient)
    assert client.provider == "fake"
    assert client.model == "test-fake"

    msgs = [ChatMessage(role="user", content="Can I take CSC 301 next term?")]
    full = await client.complete(msgs, system="Be concise.")
    chunks = [chunk async for chunk in client.stream(msgs, system="Be concise.")]

    assert "".join(chunks) == full
    assert full == "[fake:test-fake] Can I take CSC 301 next term?"
    assert len(chunks) > 1
    assert len(client.calls) == 2
    assert client.calls[0] == (msgs, "Be concise.", False)

    await client.aclose()
    assert client.closed is True


async def test_fake_client_cycles_canned_responses_and_supports_json_mode() -> None:
    """Canned responses cycle in order; default json_mode produces valid JSON."""
    canned = FakeLLMClient(responses=["First answer", "Second answer"])
    msg = [ChatMessage(role="user", content="Ping")]

    assert await canned.complete(msg) == "First answer"
    assert await canned.complete(msg) == "Second answer"
    assert await canned.complete(msg) == "First answer"

    default_client = FakeLLMClient(model="router-fake")
    raw_json = await default_client.complete(msg, json_mode=True)
    parsed = json.loads(raw_json)
    assert parsed == {"echo": "Ping", "model": "router-fake"}


async def test_fake_client_simulates_immediate_and_mid_stream_errors() -> None:
    """FakeLLMClient raises configured errors immediately or after N tokens."""
    msg = [ChatMessage(role="user", content="One two three four")]

    failing = FakeLLMClient(error=LLMRateLimitError(retry_after=1.0))
    with pytest.raises(LLMRateLimitError):
        await failing.complete(msg)
    with pytest.raises(LLMRateLimitError):
        _ = [t async for t in failing.stream(msg)]

    mid_stream = FakeLLMClient(
        responses=["alpha beta gamma delta"],
        error=LLMTimeoutError(),
        error_after_tokens=2,
    )
    received: list[str] = []
    with pytest.raises(LLMTimeoutError):
        async for tok in mid_stream.stream(msg):
            received.append(tok)

    assert received == ["alpha ", "beta "]
