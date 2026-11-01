"""Unit tests for ``app.llm.base`` (ChatMessage and build_message_list)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.llm.base import ChatMessage, build_message_list


def test_chat_message_validates_role_content_and_forbids_extras() -> None:
    """ChatMessage requires a valid role, non-empty content, and no extra keys."""
    msg = ChatMessage(role="user", content="What are the CS graduation requirements?")
    assert msg.role == "user"
    assert msg.content.startswith("What are")

    with pytest.raises(ValidationError):
        ChatMessage(role="tool", content="nope")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        ChatMessage(role="user", content="")

    with pytest.raises(ValidationError):
        ChatMessage(
            role="user", content="ok", extra_field="bad"  # type: ignore[call-arg]
        )


def test_build_message_list_prepends_system_and_validates_inputs() -> None:
    """build_message_list puts system first and rejects empty or conflicting inputs."""
    msgs = [
        ChatMessage(role="user", content="Hello"),
        ChatMessage(role="assistant", content="Hi there!"),
    ]
    wire = build_message_list(msgs, system="You are an academic advisor.")
    assert wire == [
        {"role": "system", "content": "You are an academic advisor."},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there!"},
    ]

    with pytest.raises(ValueError, match="at least one"):
        build_message_list([])

    with pytest.raises(ValueError, match="both `system`"):
        build_message_list(
            [
                ChatMessage(role="system", content="Inline system"),
                ChatMessage(role="user", content="Hi"),
            ],
            system="Explicit system",
        )
