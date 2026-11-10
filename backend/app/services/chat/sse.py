"""Server-Sent Events (SSE) framing, heartbeat wrapper, and frame parser."""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Dict, List, Tuple

from app.schemas.chat import (
    CitationsEventPayload,
    DoneEventPayload,
    ErrorEventDetail,
    ErrorEventPayload,
    TokenEventPayload,
)
from app.services.chat.events import (
    ChatEvent,
    CitationsEvent,
    DoneEvent,
    ErrorEvent,
    TokenEvent,
)

HEARTBEAT_FRAME = ": ping\n\n"


def encode_sse_frame(event_name: str, payload: Dict[str, Any]) -> str:
    """Format a single SSE frame with single-line UTF-8 JSON ``data``."""
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    single_line = raw_json.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f"event: {event_name}\ndata: {single_line}\n\n"


def encode_chat_event(event: ChatEvent) -> str:
    """Serialize a typed :data:`ChatEvent` into an SSE wire frame."""
    if isinstance(event, TokenEvent):
        data = TokenEventPayload(text=event.text).model_dump(mode="json")
        return encode_sse_frame("token", data)
    if isinstance(event, CitationsEvent):
        data = CitationsEventPayload(citations=event.citations).model_dump(mode="json")
        return encode_sse_frame("citations", data)
    if isinstance(event, DoneEvent):
        data = DoneEventPayload(
            session_id=event.session_id,
            user_message_id=event.user_message_id,
            message_id=event.message_id,
            latency_ms=event.latency_ms,
        ).model_dump(mode="json")
        return encode_sse_frame("done", data)
    if isinstance(event, ErrorEvent):
        data = ErrorEventPayload(
            error=ErrorEventDetail(code=event.code, message=event.message)
        ).model_dump(mode="json")
        return encode_sse_frame("error", data)
    raise TypeError(f"Unsupported ChatEvent type: {type(event)!r}")


async def _encode_event_stream(
    events: AsyncIterator[ChatEvent],
) -> AsyncIterator[str]:
    """Yield SSE wire frames from an async iterator of :data:`ChatEvent`."""
    try:
        async for event in events:
            yield encode_chat_event(event)
    finally:
        aclose = getattr(events, "aclose", None)
        if callable(aclose):
            await aclose()


async def _next_frame(iterator: AsyncIterator[str]) -> str:
    """Await the next frame from ``iterator`` inside a typed coroutine."""
    return await anext(iterator)


async def with_heartbeat(
    source: AsyncIterator[str],
    interval_seconds: float,
) -> AsyncIterator[str]:
    """Wrap an SSE frame iterator and emit ``: ping\\n\\n`` when idle.

    Uses ``asyncio.wait`` rather than ``asyncio.wait_for`` so a heartbeat
    timeout never cancels the in-flight ``anext(iterator)`` coroutine, and
    cleans up the pending task + underlying generator on exit or cancellation.
    """
    iterator = aiter(source)
    next_task: asyncio.Task[str] | None = None
    try:
        while True:
            if next_task is None:
                next_task = asyncio.create_task(_next_frame(iterator))
            done, _ = await asyncio.wait(
                {next_task},
                timeout=interval_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                yield HEARTBEAT_FRAME
                continue
            try:
                frame = next_task.result()
            except StopAsyncIteration:
                next_task = None
                break
            next_task = None
            yield frame
    finally:

        async def _cleanup() -> None:
            if next_task is not None:
                if not next_task.done():
                    next_task.cancel()
                try:
                    await next_task
                except (BaseException, asyncio.CancelledError):
                    pass
            aclose = getattr(iterator, "aclose", None)
            if callable(aclose):
                try:
                    await aclose()
                except (BaseException, asyncio.CancelledError):
                    pass

        cleanup_task = asyncio.create_task(_cleanup())
        try:
            await asyncio.shield(cleanup_task)
        except (BaseException, asyncio.CancelledError):
            pass


def stream_chat_sse(
    events: AsyncIterator[ChatEvent],
    *,
    heartbeat_seconds: float,
) -> AsyncIterator[str]:
    """Convert :data:`ChatEvent` items into SSE frames with idle heartbeats."""
    return with_heartbeat(
        _encode_event_stream(events), interval_seconds=heartbeat_seconds
    )


def parse_sse_frames(raw_stream: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Parse an SSE stream string into ``(event_name, json_payload)`` pairs.

    Ignores SSE comment lines (starting with ``:``, such as ``: ping``).
    """
    parsed: List[Tuple[str, Dict[str, Any]]] = []
    blocks = raw_stream.split("\n\n")
    for block in blocks:
        if not block.strip():
            continue
        event_name: str | None = None
        data_lines: List[str] = []
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if event_name is not None and data_lines:
            payload = json.loads("\n".join(data_lines))
            parsed.append((event_name, payload))
    return parsed
