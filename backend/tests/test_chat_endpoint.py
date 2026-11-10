"""Pytest suite for Task 7.2: streaming chat completion endpoint (``POST /api/v1/chat``).

Covers:
1. Input validation (HTTP 422) for empty, whitespace-only, and oversized messages
   (supporting both ``message`` and ``content`` request payload keys).
2. Event order and payload shape over ``text/event-stream`` with a
   ``MockChatOrchestrator`` yielding canned citations and ``["Hello", " from", " UniPulse"]``
   tokens, parsed line-by-line via ``httpx.AsyncClient`` + ``ASGITransport(app=app)``.
3. Automatic session creation in PostgreSQL when ``session_id`` is omitted/null
   and return of the created ``session_id`` in ``event: done``.
4. Mid-stream disconnect resilience (``finally`` block persistence shielded via
   ``asyncio.shield``) verifying that closing/cancelling the HTTP stream after
   2 tokens persists the user message and concatenated partial assistant tokens
   in PostgreSQL ``chat_messages`` without orphan or corrupted session state.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID, uuid4

import asyncpg
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.db.chat_repository import (
    ANONYMOUS_USER_EMAIL,
    ANONYMOUS_USER_ID,
    AsyncpgChatRepository,
)
from app.ingestion.store import create_pool, migrate_database
from app.llm.base import ChatMessage
from app.llm.factory import get_llm_client
from app.main import app as default_app, create_app
from app.schemas.chat import (
    CitationsEventPayload,
    Citation,
    DoneEventPayload,
    TokenEventPayload,
)
from app.services.chat.defaults import (
    PassthroughRouter,
    PlaceholderPromptBuilder,
    get_chat_orchestrator,
    get_chat_repository,
    get_context_retriever,
)
from app.services.chat.events import (
    ChatEvent,
    CitationsEvent,
    DoneEvent,
    TokenEvent,
)
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import (
    ChatRepository,
    ChatTurnInput,
    MessageRecord,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.retrieval import RetrievedChunk

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------------------- #
# Mock PostgreSQL Pool & Connection for Offline / Unit Execution
# --------------------------------------------------------------------------- #
class _FakeTransaction:
    """Async context manager simulating ``async with conn.transaction():``."""

    async def __aenter__(self) -> _FakeTransaction:
        return self

    async def __aexit__(
        self,
        exc_type: object,
        exc: object,
        tb: object,
    ) -> bool:
        return False


class MockPostgresState:
    """In-memory relational state backing :class:`MockAsyncpgPool`."""

    def __init__(self) -> None:
        self.users: Dict[UUID, Dict[str, Any]] = {}
        self.chat_sessions: Dict[UUID, Dict[str, Any]] = {}
        self.chat_messages: List[Dict[str, Any]] = []


class _MockAsyncpgConnection:
    """Asyncpg connection double executing SQL against :class:`MockPostgresState`."""

    def __init__(self, state: MockPostgresState) -> None:
        self._state = state

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction()

    async def fetchval(self, query: str, *args: Any) -> Any:
        sql = " ".join(query.split()).upper()
        if "INSERT INTO USERS" in sql:
            user_id: UUID = args[0] if args else ANONYMOUS_USER_ID
            email: str = args[1] if len(args) > 1 else ANONYMOUS_USER_EMAIL
            for existing in self._state.users.values():
                if existing["email"] == email:
                    return existing["id"]
            self._state.users[user_id] = {
                "id": user_id,
                "email": email,
                "role": "student",
                "created_at": datetime.now(timezone.utc),
            }
            return user_id
        if "SELECT COUNT(*)" in sql and "FROM CHAT_SESSIONS" in sql:
            if args:
                return 1 if args[0] in self._state.chat_sessions else 0
            return len(self._state.chat_sessions)
        return 1

    async def fetchrow(self, query: str, *args: Any) -> Optional[Dict[str, Any]]:
        sql = " ".join(query.split()).upper()
        now = datetime.now(timezone.utc)

        if "INSERT INTO CHAT_SESSIONS" in sql:
            user_id: UUID = args[0]
            domain: str = args[1]
            session_id = uuid4()
            row = {
                "id": session_id,
                "user_id": user_id,
                "domain": domain,
                "created_at": now,
                "last_message_at": now,
            }
            self._state.chat_sessions[session_id] = row
            return dict(row)

        if "FROM CHAT_SESSIONS" in sql and "WHERE ID = $1" in sql:
            session_id = args[0]
            found = self._state.chat_sessions.get(session_id)
            return dict(found) if found is not None else None

        if "INSERT INTO CHAT_MESSAGES" in sql:
            session_id = args[0]
            if session_id not in self._state.chat_sessions:
                raise RuntimeError(
                    f"Foreign key violation: session_id {session_id} not in chat_sessions"
                )
            role: str = args[1]
            content: str = args[2]
            raw_citations = args[3]
            if isinstance(raw_citations, str):
                citations_val = json.loads(raw_citations)
            elif isinstance(raw_citations, list):
                citations_val = list(raw_citations)
            else:
                citations_val = []
            prompt_version: Optional[str] = args[4]
            token_count: Optional[int] = args[5]
            latency_ms: Optional[int] = args[6]
            msg_row = {
                "id": uuid4(),
                "session_id": session_id,
                "role": role,
                "content": content,
                "citations": citations_val,
                "prompt_version": prompt_version,
                "token_count": token_count,
                "latency_ms": latency_ms,
                "created_at": now,
            }
            self._state.chat_messages.append(msg_row)
            return dict(msg_row)

        return None

    async def fetch(self, query: str, *args: Any) -> List[Dict[str, Any]]:
        sql = " ".join(query.split()).upper()
        if "FROM CHAT_MESSAGES" in sql:
            if args:
                target_sid = args[0]
                matching = [
                    dict(m)
                    for m in self._state.chat_messages
                    if m["session_id"] == target_sid
                ]
            else:
                matching = [dict(m) for m in self._state.chat_messages]

            if "ROLE IN ('USER', 'ASSISTANT')" in sql:
                matching = [m for m in matching if m["role"] in ("user", "assistant")]

            if "ORDER BY CREATED_AT DESC" in sql:
                matching = list(reversed(matching))
            if len(args) > 1 and isinstance(args[1], int):
                matching = matching[: args[1]]
            return matching

        if "FROM CHAT_SESSIONS" in sql:
            if args:
                target_sid = args[0]
                s = self._state.chat_sessions.get(target_sid)
                return [dict(s)] if s is not None else []
            return [dict(s) for s in self._state.chat_sessions.values()]

        return []

    async def execute(self, query: str, *args: Any) -> str:
        sql = " ".join(query.split()).upper()
        if "TRUNCATE" in sql:
            self._state.users.clear()
            self._state.chat_sessions.clear()
            self._state.chat_messages.clear()
            return "TRUNCATE TABLE"
        if "UPDATE CHAT_SESSIONS" in sql and args:
            sid = args[0]
            if sid in self._state.chat_sessions:
                self._state.chat_sessions[sid]["last_message_at"] = datetime.now(
                    timezone.utc
                )
            return "UPDATE 1"
        return "OK"


class _AcquireContext:
    def __init__(self, conn: _MockAsyncpgConnection) -> None:
        self._conn = conn

    async def __aenter__(self) -> _MockAsyncpgConnection:
        return self._conn

    async def __aexit__(
        self,
        exc_type: object,
        exc: object,
        tb: object,
    ) -> bool:
        return False


class MockAsyncpgPool:
    """Test double for ``asyncpg.Pool`` compatible with ``AsyncpgChatRepository``."""

    def __init__(self) -> None:
        self.state = MockPostgresState()
        self._conn = _MockAsyncpgConnection(self.state)

    def acquire(self) -> _AcquireContext:
        return _AcquireContext(self._conn)

    async def fetch(self, query: str, *args: Any) -> List[Dict[str, Any]]:
        return await self._conn.fetch(query, *args)

    async def fetchrow(self, query: str, *args: Any) -> Optional[Dict[str, Any]]:
        return await self._conn.fetchrow(query, *args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        return await self._conn.fetchval(query, *args)

    async def execute(self, query: str, *args: Any) -> str:
        return await self._conn.execute(query, *args)

    async def close(self) -> None:
        return None


@pytest_asyncio.fixture
async def db_pool() -> AsyncIterator[Any]:
    """Provide a PostgreSQL pool (live test DB when available, mock pool otherwise).

    Never downloads weights or calls external services.
    """
    db_url = settings.DATABASE_URL or ""
    if db_url.endswith("_test") or db_url.endswith("_test_db"):
        try:
            await migrate_database(db_url)
            real_pool = await create_pool(db_url)
            try:
                await real_pool.execute(
                    "TRUNCATE message_feedback, chat_messages, chat_sessions, users CASCADE"
                )
                yield real_pool
            finally:
                await real_pool.execute(
                    "TRUNCATE message_feedback, chat_messages, chat_sessions, users CASCADE"
                )
                await real_pool.close()
            return
        except (OSError, TimeoutError, asyncpg.PostgresError):
            pass

    mock_pool = MockAsyncpgPool()
    yield mock_pool


# --------------------------------------------------------------------------- #
# Canned Chunks, Citations, Fake LLM, and MockChatOrchestrator
# --------------------------------------------------------------------------- #
def _canned_chunks() -> List[RetrievedChunk]:
    return [
        RetrievedChunk(
            chunk_id="cs_bylaws.md#0001",
            content="Students must complete 132 credit hours to graduate from CS.",
            source_file="cs_bylaws.md",
            section="Article 4: Graduation Requirements",
            score=0.92,
            language="en",
            domain="advising",
            department="CS",
            academic_year="2024-2025",
            chunk_index=1,
        ),
        RetrievedChunk(
            chunk_id="internship_guide.md#0002",
            content="Industrial training requires completing 90 credit hours.",
            source_file="internship_guide.md",
            section="Section 2: Eligibility",
            score=0.87,
            language="en",
            domain="internships",
            department="CS",
            academic_year="2024-2025",
            chunk_index=2,
        ),
    ]


class _CannedRetriever:
    """Offline retriever returning canned chunks without loading bge-m3."""

    def __init__(self, chunks: Optional[Sequence[RetrievedChunk]] = None) -> None:
        self._chunks = list(chunks) if chunks is not None else _canned_chunks()

    async def retrieve(
        self,
        query: str,
        decision: RoutingDecision,
        filters: RetrievalFilters,
    ) -> List[RetrievedChunk]:
        _ = (query, decision, filters)
        return list(self._chunks)


class _ExactTokenFakeLLM:
    """Fake LLM streaming an exact list of token strings with optional delay."""

    provider: str = "fake"
    model: str = "fake-unipulse"

    def __init__(
        self,
        tokens: Sequence[str] = ("Hello", " from", " UniPulse"),
        *,
        token_delay: float = 0.0,
        second_token_event: Optional[asyncio.Event] = None,
    ) -> None:
        self.tokens = list(tokens)
        self.token_delay = token_delay
        self.second_token_event = second_token_event

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        system: Optional[str] = None,
    ) -> AsyncIterator[str]:
        _ = (messages, system)
        for idx, token in enumerate(self.tokens, start=1):
            if self.token_delay > 0:
                await asyncio.sleep(self.token_delay)
            yield token
            if idx == 2 and self.second_token_event is not None:
                self.second_token_event.set()
            if idx >= 2 and self.token_delay > 0:
                await asyncio.sleep(self.token_delay)

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        system: Optional[str] = None,
        *,
        json_mode: bool = False,
    ) -> str:
        _ = (messages, system, json_mode)
        return "".join(self.tokens)

    async def aclose(self) -> None:
        return None


class MockChatOrchestrator:
    """Fake :class:`ChatOrchestrator` yielding canned citations and tokens.

    Implements the same ``try / finally`` + ``asyncio.shield`` persistence
    contract as :class:`DefaultChatOrchestrator` so mid-stream client disconnects
    persist partial assistant tokens cleanly.
    """

    def __init__(
        self,
        repository: ChatRepository,
        *,
        tokens: Sequence[str] = ("Hello", " from", " UniPulse"),
        chunks: Optional[Sequence[RetrievedChunk]] = None,
        token_delay: float = 0.0,
        emit_citations_first: bool = False,
        second_token_emitted: Optional[asyncio.Event] = None,
    ) -> None:
        self._repository = repository
        self._tokens = list(tokens)
        raw_chunks = list(chunks) if chunks is not None else _canned_chunks()
        self.citations: List[Citation] = [
            Citation.from_chunk(idx, ch) for idx, ch in enumerate(raw_chunks, start=1)
        ]
        self._token_delay = token_delay
        self._emit_citations_first = emit_citations_first
        self._second_token_emitted = second_token_emitted
        self.turns_received: List[ChatTurnInput] = []

    async def _persist_shielded(
        self,
        *,
        turn: ChatTurnInput,
        content: str,
        token_count: int,
        latency_ms: int,
    ) -> Optional[MessageRecord]:
        async def _write() -> MessageRecord:
            rec = await self._repository.add_message(
                turn.session_id,
                "assistant",
                content,
                citations=self.citations,
                prompt_version="mock-orchestrator-v1",
                token_count=token_count,
                latency_ms=latency_ms,
            )
            await self._repository.touch_session(turn.session_id)
            return rec

        task = asyncio.create_task(_write())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            return await task

    async def run(self, turn: ChatTurnInput) -> AsyncIterator[ChatEvent]:
        self.turns_received.append(turn)
        start = time.perf_counter()
        accumulated: List[str] = []
        token_count = 0
        persisted = False

        try:
            if self._emit_citations_first:
                yield CitationsEvent(citations=self.citations)

            for idx, piece in enumerate(self._tokens, start=1):
                if self._token_delay > 0:
                    await asyncio.sleep(self._token_delay)
                accumulated.append(piece)
                token_count += 1
                yield TokenEvent(text=piece)
                if idx == 2 and self._second_token_emitted is not None:
                    self._second_token_emitted.set()
                if idx >= 2 and self._token_delay > 0:
                    await asyncio.sleep(self._token_delay)

            if not self._emit_citations_first:
                yield CitationsEvent(citations=self.citations)

            full_text = "".join(accumulated)
            latency_ms = max(0, int((time.perf_counter() - start) * 1000.0))
            record = await self._persist_shielded(
                turn=turn,
                content=full_text,
                token_count=token_count,
                latency_ms=latency_ms,
            )
            persisted = True
            assert record is not None
            yield DoneEvent(
                session_id=turn.session_id,
                user_message_id=turn.user_message_id,
                message_id=record.id,
                latency_ms=latency_ms,
            )
        finally:
            if not persisted and accumulated:
                partial_text = "".join(accumulated)
                latency_ms = max(0, int((time.perf_counter() - start) * 1000.0))
                await self._persist_shielded(
                    turn=turn,
                    content=partial_text,
                    token_count=token_count,
                    latency_ms=latency_ms,
                )


async def _parse_sse_stream_lines(
    response: Any,
) -> List[Tuple[str, Dict[str, Any]]]:
    """Parse an ``httpx.Response`` SSE stream line-by-line via ``aiter_lines()``."""
    events: List[Tuple[str, Dict[str, Any]]] = []
    current_event: Optional[str] = None
    data_lines: List[str] = []

    async for raw_line in response.aiter_lines():
        line = raw_line.rstrip("\r")
        if line == "":
            if current_event is not None and data_lines:
                payload = json.loads("\n".join(data_lines))
                events.append((current_event, payload))
            current_event = None
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            current_event = line[len("event:") :].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].strip())

    if current_event is not None and data_lines:
        payload = json.loads("\n".join(data_lines))
        events.append((current_event, payload))

    return events


def _build_app(
    *,
    repository: ChatRepository,
    orchestrator: Any,
) -> FastAPI:
    """Create a FastAPI app with repository and orchestrator dependencies overridden."""
    application = create_app()
    application.dependency_overrides[get_chat_repository] = lambda: repository
    application.dependency_overrides[get_chat_orchestrator] = lambda: orchestrator
    return application


# =========================================================================== #
# 1. Input Validation (HTTP 422)
# =========================================================================== #
async def test_chat_input_validation_empty_whitespace_and_oversized_return_422(
    db_pool: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HTTP 422 on empty, whitespace-only, and oversized (>4000 char) inputs.

    Covers both ``{"content": ...}`` and ``{"message": ...}`` payloads and
    verifies that zero sessions or messages are persisted on validation failure.
    """
    monkeypatch.setattr(settings, "CHAT_MAX_MESSAGE_CHARS", 4000)
    repository = AsyncpgChatRepository(db_pool)
    orchestrator = MockChatOrchestrator(repository)
    default_app.dependency_overrides[get_chat_repository] = lambda: repository
    default_app.dependency_overrides[get_chat_orchestrator] = lambda: orchestrator

    invalid_payloads = [
        # Empty string payloads
        {"content": ""},
        {"message": ""},
        # Whitespace-only payloads
        {"content": "    "},
        {"message": "    "},
        {"message": "  \t\n  "},
        # Oversized payloads exceeding max_length (4001 characters > 4000)
        {"content": "a" * 4001},
        {"message": "a" * 4001},
    ]

    try:
        transport = ASGITransport(app=default_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            for body in invalid_payloads:
                response = await client.post("/api/v1/chat", json=body)
                assert response.status_code == 422, f"Expected 422 for payload={body!r}"
                err_json = response.json()
                assert "error" in err_json
                assert err_json["error"]["code"] == "validation_error"
    finally:
        default_app.dependency_overrides.clear()

    assert orchestrator.turns_received == []
    sessions_in_db = await db_pool.fetch("SELECT id FROM chat_sessions")
    messages_in_db = await db_pool.fetch("SELECT id FROM chat_messages")
    assert sessions_in_db == []
    assert messages_in_db == []


# =========================================================================== #
# 2. Event Order and Payload Shape (Fake Orchestrator / Fake LLM)
# =========================================================================== #
async def test_chat_stream_event_order_headers_and_payload_shape(
    db_pool: Any,
) -> None:
    """Stream tokens ["Hello", " from", " UniPulse"] and citations via MockChatOrchestrator.

    Parses ``text/event-stream`` line-by-line using ``httpx.AsyncClient`` and
    asserts headers (``200 OK``, ``content-type: text/event-stream``,
    ``x-accel-buffering: no``), token payloads, citations schema
    (``chunk_id``, ``source_file``, ``section``, ``score``), and ``done``
    payload (``session_id``, ``message_id``, and ``latency_ms`` metrics).
    """
    repository = AsyncpgChatRepository(db_pool)
    expected_tokens = ["Hello", " from", " UniPulse"]
    orchestrator = MockChatOrchestrator(
        repository,
        tokens=expected_tokens,
        chunks=_canned_chunks(),
    )
    app = _build_app(repository=repository, orchestrator=orchestrator)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        async with client.stream(
            "POST",
            "/api/v1/chat",
            json={
                "message": "Tell me about graduation and internship requirements.",
                "domain": "advising",
            },
        ) as response:
            assert response.status_code == 200
            content_type = response.headers.get("content-type", "")
            assert content_type.startswith("text/event-stream")
            assert response.headers.get("x-accel-buffering") == "no"
            assert response.headers.get("cache-control") == "no-cache"
            header_session_id = response.headers.get("x-session-id")
            assert header_session_id is not None

            events = await _parse_sse_stream_lines(response)

    event_names = [name for name, _ in events]
    assert event_names == ["token", "token", "token", "citations", "done"]

    # Verify token frames
    received_tokens: List[str] = []
    for name, payload in events[:3]:
        assert name == "token"
        token_text = payload.get("text") or payload.get("delta")
        assert isinstance(token_text, str)
        TokenEventPayload.model_validate({"text": token_text})
        received_tokens.append(token_text)
    assert received_tokens == ["Hello", " from", " UniPulse"]

    # Verify citations frame schema: chunk_id, source_file, section, score
    citations_event_name, citations_raw = events[3]
    assert citations_event_name == "citations"
    citations_list = (
        citations_raw["citations"]
        if isinstance(citations_raw, dict) and "citations" in citations_raw
        else citations_raw
    )
    assert isinstance(citations_list, list)
    assert len(citations_list) == 2
    for item in citations_list:
        assert "chunk_id" in item and isinstance(item["chunk_id"], str)
        assert "source_file" in item and isinstance(item["source_file"], str)
        assert "section" in item
        assert "score" in item and isinstance(item["score"], float)
    validated_citations = CitationsEventPayload.model_validate(citations_raw)
    assert validated_citations.citations[0].chunk_id == "cs_bylaws.md#0001"
    assert validated_citations.citations[0].source_file == "cs_bylaws.md"
    assert (
        validated_citations.citations[0].section == "Article 4: Graduation Requirements"
    )
    assert validated_citations.citations[0].score == pytest.approx(0.92)

    # Verify done frame: session_id, message_id, and latency_ms metric
    done_event_name, done_raw = events[4]
    assert done_event_name == "done"
    assert "session_id" in done_raw
    assert "message_id" in done_raw
    assert "latency_ms" in done_raw and int(done_raw["latency_ms"]) >= 0
    done_payload = DoneEventPayload.model_validate(done_raw)
    assert str(done_payload.session_id) == header_session_id


# =========================================================================== #
# 3. Automatic Session Creation in PostgreSQL
# =========================================================================== #
async def test_automatic_session_creation_persists_in_postgres_and_returns_in_done(
    db_pool: Any,
) -> None:
    """When no ``session_id`` is supplied, create a new ``chat_sessions`` row in PostgreSQL."""
    repository = AsyncpgChatRepository(db_pool)
    orchestrator = MockChatOrchestrator(
        repository,
        tokens=["Hello", " from", " UniPulse"],
    )
    app = _build_app(repository=repository, orchestrator=orchestrator)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        async with client.stream(
            "POST",
            "/api/v1/chat",
            json={"message": "Create a brand new session automatically"},
        ) as response:
            assert response.status_code == 200
            header_session_id = response.headers.get("x-session-id")
            events = await _parse_sse_stream_lines(response)

    done_name, done_data = events[-1]
    assert done_name == "done"
    done_payload = DoneEventPayload.model_validate(done_data)
    created_session_id = done_payload.session_id
    assert isinstance(created_session_id, UUID)
    assert str(created_session_id) == header_session_id

    # Verify session exists in PostgreSQL chat_sessions table
    session_row = await db_pool.fetchrow(
        "SELECT id, user_id, domain, created_at, last_message_at "
        "FROM chat_sessions WHERE id = $1",
        created_session_id,
    )
    assert session_row is not None
    assert session_row["id"] == created_session_id
    assert session_row["domain"] == "general"

    # Verify both user and assistant messages were persisted for the new session
    msg_rows = await db_pool.fetch(
        "SELECT id, session_id, role, content FROM chat_messages "
        "WHERE session_id = $1 ORDER BY created_at ASC",
        created_session_id,
    )
    assert len(msg_rows) == 2
    assert msg_rows[0]["role"] == "user"
    assert msg_rows[0]["content"] == "Create a brand new session automatically"
    assert msg_rows[1]["id"] == done_payload.message_id
    assert msg_rows[1]["role"] == "assistant"
    assert msg_rows[1]["content"] == "Hello from UniPulse"


# =========================================================================== #
# 4. Mid-Stream Disconnect Resilience (Finally Block Persistence)
# =========================================================================== #
async def test_mid_stream_disconnect_persists_user_and_partial_assistant_tokens(
    db_pool: Any,
) -> None:
    """Simulate a client disconnect after consuming 2 tokens and closing the stream.

    Verifies that:
    - The user message was persisted in PostgreSQL ``chat_messages``.
    - The assistant message contains the concatenated partial tokens received
      prior to cancellation (``"Hello from"``).
    - No orphan or corrupted session states remain in ``chat_sessions``.
    """
    repository = AsyncpgChatRepository(db_pool)
    second_token_emitted = asyncio.Event()
    fake_llm = _ExactTokenFakeLLM(
        tokens=["Hello", " from", " UniPulse", " extra", " tail"],
        token_delay=0.04,
        second_token_event=second_token_emitted,
    )
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=_CannedRetriever(_canned_chunks()),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=fake_llm,
        repository=repository,
    )

    app = create_app()
    app.dependency_overrides[get_chat_repository] = lambda: repository
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    app.dependency_overrides[get_context_retriever] = lambda: _CannedRetriever(
        _canned_chunks()
    )
    app.dependency_overrides[get_chat_orchestrator] = lambda: orchestrator

    consumed_tokens: List[str] = []
    session_id: Optional[UUID] = None

    # 4a. Exercise HTTP stream over ASGITransport and close after consuming 2 tokens
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        stream_ctx = client.stream(
            "POST",
            "/api/v1/chat",
            json={
                "message": "What are the graduation requirements?",
                "domain": "advising",
            },
        )
        response = await stream_ctx.__aenter__()
        try:
            assert response.status_code == 200
            raw_sid = response.headers.get("x-session-id")
            assert raw_sid is not None
            session_id = UUID(raw_sid)

            current_event: Optional[str] = None
            data_lines: List[str] = []
            async for raw_line in response.aiter_lines():
                line = raw_line.rstrip("\r")
                if line == "":
                    if current_event == "token" and data_lines:
                        payload = json.loads("\n".join(data_lines))
                        consumed_tokens.append(payload["text"])
                        if len(consumed_tokens) == 2:
                            break
                    current_event = None
                    data_lines = []
                    continue
                if line.startswith("event:"):
                    current_event = line[len("event:") :].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[len("data:") :].strip())
        finally:
            await response.aclose()
            await stream_ctx.__aexit__(None, None, None)

    assert session_id is not None
    assert consumed_tokens[:2] == ["Hello", " from"]

    # 4b. Deterministically verify mid-stream aclose() after exactly 2 tokens
    # against PostgreSQL (since in-process ASGITransport buffers the body before
    # yielding to the client).
    disconnect_session = await repository.create_session(domain="advising")
    disconnect_user_msg = await repository.add_message(
        disconnect_session.id,
        "user",
        "Disconnect after two tokens",
    )
    disconnect_turn = ChatTurnInput(
        session_id=disconnect_session.id,
        user_message_id=disconnect_user_msg.id,
        message="Disconnect after two tokens",
        hint_domain="advising",
    )

    stream_gen = aiter(orchestrator.run(disconnect_turn))
    first_ev = await anext(stream_gen)
    second_ev = await anext(stream_gen)
    assert isinstance(first_ev, TokenEvent) and first_ev.text == "Hello"
    assert isinstance(second_ev, TokenEvent) and second_ev.text == " from"

    # Immediately close the stream before the 3rd token (" UniPulse") is yielded
    aclose_fn = getattr(stream_gen, "aclose", None)
    assert callable(aclose_fn)
    await aclose_fn()

    # Query PostgreSQL (chat_messages & chat_sessions) for disconnect_session.id
    persisted_rows = await db_pool.fetch(
        "SELECT id, session_id, role, content, citations, latency_ms "
        "FROM chat_messages WHERE session_id = $1 ORDER BY created_at ASC",
        disconnect_session.id,
    )
    assert len(persisted_rows) == 2

    user_row, assistant_row = persisted_rows[0], persisted_rows[1]
    assert user_row["id"] == disconnect_user_msg.id
    assert user_row["role"] == "user"
    assert user_row["content"] == "Disconnect after two tokens"

    assert assistant_row["role"] == "assistant"
    assert assistant_row["content"] == "Hello from"
    assert "UniPulse" not in assistant_row["content"]

    # Verify no orphan or corrupted session state remains in PostgreSQL
    session_record = await db_pool.fetchrow(
        "SELECT id, user_id, domain, created_at, last_message_at "
        "FROM chat_sessions WHERE id = $1",
        disconnect_session.id,
    )
    assert session_record is not None
    assert session_record["id"] == disconnect_session.id
    assert session_record["domain"] == "advising"
    assert session_record["last_message_at"] >= session_record["created_at"]
