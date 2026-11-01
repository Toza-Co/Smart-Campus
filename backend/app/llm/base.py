"""Core ``LLMClient`` protocol, ``ChatMessage`` model, and wire helpers."""

from __future__ import annotations

from typing import AsyncIterator, Literal, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

ChatRole = Literal["system", "user", "assistant"]


class ChatMessage(BaseModel):
    """One turn in a chat transcript sent to the language model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: ChatRole
    content: str = Field(..., min_length=1)


@runtime_checkable
class LLMClient(Protocol):
    """Generation model interface.

    Implementations must be safe to share across concurrent requests for the
    lifetime of the application.
    """

    provider: str
    model: str

    def stream(
        self, messages: Sequence[ChatMessage], system: str | None = None
    ) -> AsyncIterator[str]:
        """Yield response text fragments as they are generated (used by /chat)."""
        ...

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        system: str | None = None,
        *,
        json_mode: bool = False,
    ) -> str:
        """Return the full response (used by the router and query rewriter)."""
        ...

    async def aclose(self) -> None:
        """Release underlying network resources."""
        ...


def build_message_list(
    messages: Sequence[ChatMessage], system: str | None = None
) -> list[dict[str, str]]:
    """Prepend ``system`` (if given) and convert ``messages`` to wire dicts."""
    if not messages:
        raise ValueError("messages must contain at least one ChatMessage")

    has_inline_system = any(msg.role == "system" for msg in messages)
    if system is not None and has_inline_system:
        raise ValueError(
            "Do not pass both `system` argument and a 'system' role in `messages`."
        )

    wire: list[dict[str, str]] = []
    if system is not None and system.strip():
        wire.append({"role": "system", "content": system})
    for msg in messages:
        wire.append({"role": msg.role, "content": msg.content})
    return wire
