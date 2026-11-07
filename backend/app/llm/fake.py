"""Deterministic, dependency-free fake ``LLMClient`` for tests and dev."""

from __future__ import annotations

import asyncio
import json
import re
from typing import AsyncIterator, Sequence

from app.llm.base import ChatMessage, build_message_list
from app.llm.errors import LLMError


class FakeLLMClient:
    """Deterministic, offline ``LLMClient`` that never touches the network.

    Parameters
    ----------
    responses:
        Optional sequence of canned replies returned in order (cycled when
        exhausted). When ``None``, replies with a stable echo of the last user
        message: ``f"[fake:{model}] {last_user_content}"``.
    model:
        Model identifier reported on ``client.model``.
    error:
        Optional ``LLMError`` raised on ``stream()`` / ``complete()`` to
        simulate rate limits, timeouts, or provider failures.
    error_after_tokens:
        When set alongside ``error``, ``stream()`` yields this many token
        chunks before raising ``error`` (simulates a mid-stream failure).
    token_delay:
        Optional sleep in seconds before each streamed token chunk.
    """

    provider: str = "fake"

    def __init__(
        self,
        responses: Sequence[str] | None = None,
        *,
        model: str = "fake-llm",
        error: LLMError | None = None,
        error_after_tokens: int | None = None,
        token_delay: float = 0.0,
    ) -> None:
        self.model: str = model
        self._responses: list[str] | None = (
            list(responses) if responses is not None else None
        )
        self._cursor: int = 0
        self._error: LLMError | None = error
        self._error_after_tokens: int | None = error_after_tokens
        self._token_delay: float = token_delay
        self.calls: list[tuple[list[ChatMessage], str | None, bool]] = []
        self.closed: bool = False

    def _next_reply(
        self,
        messages: Sequence[ChatMessage],
        system: str | None,
        *,
        json_mode: bool,
    ) -> str:
        build_message_list(messages, system)
        self.calls.append((list(messages), system, json_mode))

        if self._responses:
            reply = self._responses[self._cursor % len(self._responses)]
            self._cursor += 1
            return reply

        last_user = next(
            (m.content for m in reversed(messages) if m.role == "user"),
            messages[-1].content,
        )
        if json_mode:
            return json.dumps({"echo": last_user, "model": self.model})
        return f"[fake:{self.model}] {last_user}"

    async def stream(
        self, messages: Sequence[ChatMessage], system: str | None = None
    ) -> AsyncIterator[str]:
        """Yield word-sized tokens deterministically."""
        reply = self._next_reply(messages, system, json_mode=False)

        if self._error is not None and self._error_after_tokens is None:
            raise self._error

        tokens = re.findall(r"\S+\s*", reply)
        if not tokens and reply:
            tokens = [reply]

        for idx, token in enumerate(tokens):
            if (
                self._error is not None
                and self._error_after_tokens is not None
                and idx >= self._error_after_tokens
            ):
                raise self._error
            if self._token_delay > 0:
                await asyncio.sleep(self._token_delay)
            yield token

        if (
            self._error is not None
            and self._error_after_tokens is not None
            and len(tokens) <= self._error_after_tokens
        ):
            raise self._error

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        system: str | None = None,
        *,
        json_mode: bool = False,
    ) -> str:
        """Return the full reply string (or raise the configured ``LLMError``)."""
        reply = self._next_reply(messages, system, json_mode=json_mode)
        if self._error is not None:
            raise self._error
        return reply

    async def aclose(self) -> None:
        """Mark the fake client as closed."""
        self.closed = True
