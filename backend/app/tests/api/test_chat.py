"""Comprehensive unit and integration tests for Task 7.2 POST /api/v1/chat."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import List, Optional, Sequence
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.db.chat_repository import AsyncpgChatRepository, InMemoryChatRepository
from app.ingestion.store import create_pool, migrate_database
from app.llm.base import ChatMessage
from app.llm.errors import LLMRateLimitError
from app.llm.factory import get_llm_client
from app.llm.fake import FakeLLMClient
from app.main import create_app
from app.prompts.chat_placeholder import (
    FALLBACK_NOT_FOUND_AR,
    FALLBACK_NOT_FOUND_EN,
)
from app.schemas.chat import (
    ChatDomain,
    CitationsEventPayload,
    DoneEventPayload,
    ErrorEventPayload,
    TokenEventPayload,
)
from app.services.chat.defaults import (
    PassthroughRouter,
    PlaceholderPromptBuilder,
    RetrievalError,
    get_chat_repository,
    get_context_retriever,
    get_intent_router,
    get_prompt_builder,
)
from app.services.chat.events import TokenEvent
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import (
    ChatTurnInput,
    PromptBundle,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.chat.sse import (
    HEARTBEAT_FRAME,
    encode_sse_frame,
    parse_sse_frames,
    stream_chat_sse,
    with_heartbeat,
)
from app.services.retrieval import RetrievedChunk

pytestmark = pytest.mark.asyncio


def _sample_chunks() -> List[RetrievedChunk]:
    return [
        RetrievedChunk(
            chunk_id="cs_bylaws.md#0001",
            content="Students must complete 132 credit hours to graduate from CS.",
            source_file="cs_bylaws.md",
            section="Article 4: Graduation Requirements",
            score=0.91,
            language="en",
            domain="advising",
            department="CS",
            academic_year="2024-2025",
            chunk_index=1,
        ),
        RetrievedChunk(
            chunk_id="internship_guide.md#0002",
            content="يتطلب التدريب الصيفي إتمام 90 ساعة معتمدة على الأقل.",
            source_file="internship_guide.md",
            section="شروط التدريب",
            score=0.84,
            language="ar",
            domain="internships",
            department="CS",
            academic_year="2024-2025",
            chunk_index=2,
        ),
    ]


class StubRetriever:
    """Configurable test double for :class:`ContextRetriever`."""

    def __init__(
        self,
        chunks: Optional[Sequence[RetrievedChunk]] = None,
        *,
        error: Optional[Exception] = None,
    ) -> None:
        self.chunks: List[RetrievedChunk] = (
            list(chunks) if chunks is not None else _sample_chunks()
        )
        self.error = error
        self.calls: List[tuple[str, RoutingDecision, RetrievalFilters]] = []

    async def retrieve(
        self,
        query: str,
        decision: RoutingDecision,
        filters: RetrievalFilters,
    ) -> List[RetrievedChunk]:
        self.calls.append((query, decision, filters))
        if self.error is not None:
            raise self.error
        return list(self.chunks)


def _build_test_app(
    *,
    repo: InMemoryChatRepository,
    llm: FakeLLMClient,
    retriever: StubRetriever,
) -> FastAPI:
    application = create_app()
    application.dependency_overrides[get_chat_repository] = lambda: repo
    application.dependency_overrides[get_llm_client] = lambda: llm
    application.dependency_overrides[get_context_retriever] = lambda: retriever
    return application


# --------------------------------------------------------------------------- #
# 1. Success path: event order, payload schemas, X-Session-Id, persistence
# --------------------------------------------------------------------------- #
async def test_chat_success_event_order_schemas_and_persistence() -> None:
    """Verify token+, citations, done order, schema validation, and DB state."""
    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["Graduation requires 132 credits [1]."])
    retriever = StubRetriever(_sample_chunks())
    app = _build_test_app(repo=repo, llm=llm, retriever=retriever)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={
                "message": "How many credits are required to graduate?",
                "domain": "advising",
                "department": "CS",
                "academic_year": "2024-2025",
            },
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers.get("cache-control") == "no-cache"
    assert response.headers.get("x-accel-buffering") == "no"
    session_header = response.headers.get("x-session-id")
    assert session_header is not None

    frames = parse_sse_frames(response.text)
    event_names = [name for name, _ in frames]
    assert len(event_names) >= 3
    assert all(name == "token" for name in event_names[:-2])
    assert event_names[-2] == "citations"
    assert event_names[-1] == "done"

    token_texts: List[str] = []
    for name, data in frames[:-2]:
        assert name == "token"
        parsed_token = TokenEventPayload.model_validate(data)
        token_texts.append(parsed_token.text)

    citations_payload = CitationsEventPayload.model_validate(frames[-2][1])
    done_payload = DoneEventPayload.model_validate(frames[-1][1])

    assert str(done_payload.session_id) == session_header
    assert len(citations_payload.citations) == 2
    assert citations_payload.citations[0].index == 1
    assert citations_payload.citations[0].chunk_id == "cs_bylaws.md#0001"
    assert citations_payload.citations[1].index == 2
    assert citations_payload.citations[1].chunk_id == "internship_guide.md#0002"

    stored_msgs = repo.get_messages(done_payload.session_id)
    assert len(stored_msgs) == 2
    user_msg, assistant_msg = stored_msgs
    assert user_msg.id == done_payload.user_message_id
    assert user_msg.role == "user"
    assert user_msg.content == "How many credits are required to graduate?"

    assert assistant_msg.id == done_payload.message_id
    assert assistant_msg.role == "assistant"
    assert assistant_msg.content == "".join(token_texts)
    assert assistant_msg.content == "Graduation requires 132 credits [1]."
    assert len(assistant_msg.citations) == 2


# --------------------------------------------------------------------------- #
# 2. Session creation, reuse, and history inclusion without duplication
# --------------------------------------------------------------------------- #
async def test_session_reuse_includes_history_without_duplicating_current_turn() -> (
    None
):
    """Reusing session_id sends prior turns to LLM without duplicating the new message."""
    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["First answer.", "Second answer."])
    retriever = StubRetriever(_sample_chunks())
    app = _build_test_app(repo=repo, llm=llm, retriever=retriever)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res1 = await client.post(
            "/api/v1/chat",
            json={"message": "First question"},
        )
        session_id = res1.headers["x-session-id"]

        res2 = await client.post(
            "/api/v1/chat",
            json={"session_id": session_id, "message": "Second question"},
        )
        assert res2.status_code == 200
        assert res2.headers["x-session-id"] == session_id

    assert len(llm.calls) == 2
    first_call_msgs, _, _ = llm.calls[0]
    assert [(m.role, m.content) for m in first_call_msgs] == [
        ("user", "First question"),
    ]

    second_call_msgs, _, _ = llm.calls[1]
    assert [(m.role, m.content) for m in second_call_msgs] == [
        ("user", "First question"),
        ("assistant", "First answer."),
        ("user", "Second question"),
    ]


# --------------------------------------------------------------------------- #
# 3. Unknown session_id returns 404 session_not_found and persists nothing
# --------------------------------------------------------------------------- #
async def test_unknown_session_id_returns_404_and_persists_nothing() -> None:
    """A non-existent session_id returns HTTP 404 session_not_found."""
    repo = InMemoryChatRepository()
    llm = FakeLLMClient()
    retriever = StubRetriever()
    app = _build_test_app(repo=repo, llm=llm, retriever=retriever)

    missing_id = uuid4()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={"session_id": str(missing_id), "message": "Hello"},
        )

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "session_not_found"
    assert repo.sessions == {}
    assert repo.messages == {}
    assert llm.calls == []


# --------------------------------------------------------------------------- #
# 4. Validation: missing, empty, whitespace, oversized -> 422; max succeeds
# --------------------------------------------------------------------------- #
async def test_chat_validation_errors_and_exact_max_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid messages return 422 and persist nothing; exact max length succeeds."""
    monkeypatch.setattr(settings, "CHAT_MAX_MESSAGE_CHARS", 50)
    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["Boundary reply."])
    retriever = StubRetriever(_sample_chunks())
    app = _build_test_app(repo=repo, llm=llm, retriever=retriever)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for invalid_body in (
            {},
            {"message": ""},
            {"message": "   \n\t  "},
            {"message": "x" * 51},
        ):
            res = await client.post("/api/v1/chat", json=invalid_body)
            assert res.status_code == 422
            assert res.json()["error"]["code"] == "validation_error"

        assert repo.sessions == {}
        assert repo.messages == {}

        exact_max = "a" * 50
        ok_res = await client.post("/api/v1/chat", json={"message": exact_max})
        assert ok_res.status_code == 200
        frames = parse_sse_frames(ok_res.text)
        assert frames[-1][0] == "done"


# --------------------------------------------------------------------------- #
# 5. Disconnect mid-stream stores the partial assistant answer
# --------------------------------------------------------------------------- #
async def test_disconnect_mid_stream_persists_partial_answer() -> None:
    """Closing or cancelling the stream after 2 tokens still stores partial text."""
    repo = InMemoryChatRepository()
    session = await repo.create_session(domain="advising")
    user_msg = await repo.add_message(session.id, "user", "Explain CS plan")

    llm = FakeLLMClient(
        responses=["One Two Three Four Five"],
        token_delay=0.01,
    )
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=StubRetriever(_sample_chunks()),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=llm,
        repository=repo,
    )
    turn = ChatTurnInput(
        session_id=session.id,
        user_message_id=user_msg.id,
        message="Explain CS plan",
        hint_domain="advising",
    )

    # 5a. Generator-level aclose() after 2 tokens
    gen = aiter(orchestrator.run(turn))
    ev1 = await anext(gen)
    ev2 = await anext(gen)
    assert isinstance(ev1, TokenEvent) and ev1.text == "One "
    assert isinstance(ev2, TokenEvent) and ev2.text == "Two "
    aclose_gen = getattr(gen, "aclose", None)
    assert callable(aclose_gen)
    await aclose_gen()

    stored = repo.get_messages(session.id)
    assert len(stored) == 2
    assert stored[1].role == "assistant"
    assert stored[1].content == "One Two "

    # 5b. SSE stream cancellation after 2 frames
    session2 = await repo.create_session(domain="advising")
    user_msg2 = await repo.add_message(session2.id, "user", "Second disconnect")
    turn2 = ChatTurnInput(
        session_id=session2.id,
        user_message_id=user_msg2.id,
        message="Second disconnect",
        hint_domain="advising",
    )
    sse_gen = aiter(stream_chat_sse(orchestrator.run(turn2), heartbeat_seconds=15.0))
    frame1 = await anext(sse_gen)
    frame2 = await anext(sse_gen)
    assert "One " in frame1
    assert "Two " in frame2
    aclose_sse = getattr(sse_gen, "aclose", None)
    assert callable(aclose_sse)
    await aclose_sse()

    stored2 = repo.get_messages(session2.id)
    assert len(stored2) == 2
    assert stored2[1].role == "assistant"
    assert stored2[1].content == "One Two "


# --------------------------------------------------------------------------- #
# 6. LLM failure mid-stream vs. before first token
# --------------------------------------------------------------------------- #
async def test_llm_failure_after_two_tokens_and_before_first_token() -> None:
    """Mid-stream LLM error emits error event and saves partial; pre-token error saves no assistant row."""
    repo = InMemoryChatRepository()
    mid_error_llm = FakeLLMClient(
        responses=["Alpha Beta Gamma Delta"],
        error=LLMRateLimitError(),
        error_after_tokens=2,
    )
    retriever = StubRetriever(_sample_chunks())
    app = _build_test_app(repo=repo, llm=mid_error_llm, retriever=retriever)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res_mid = await client.post(
            "/api/v1/chat",
            json={"message": "Trigger mid-stream rate limit"},
        )

    frames_mid = parse_sse_frames(res_mid.text)
    names_mid = [name for name, _ in frames_mid]
    assert names_mid == ["token", "token", "error"]
    err_payload = ErrorEventPayload.model_validate(frames_mid[-1][1])
    assert err_payload.error.code == "llm_rate_limited"
    assert "done" not in names_mid

    mid_session_id = next(iter(repo.sessions.keys()))
    mid_msgs = repo.get_messages(mid_session_id)
    assert len(mid_msgs) == 2
    assert mid_msgs[0].role == "user"
    assert mid_msgs[1].role == "assistant"
    assert mid_msgs[1].content == "Alpha Beta "

    # Failure before first token
    repo_pre = InMemoryChatRepository()
    pre_error_llm = FakeLLMClient(
        responses=["Never yielded"],
        error=LLMRateLimitError(),
    )
    app_pre = _build_test_app(repo=repo_pre, llm=pre_error_llm, retriever=retriever)
    transport_pre = ASGITransport(app=app_pre)
    async with AsyncClient(transport=transport_pre, base_url="http://test") as client:
        res_pre = await client.post(
            "/api/v1/chat",
            json={"message": "Trigger immediate rate limit"},
        )

    frames_pre = parse_sse_frames(res_pre.text)
    assert [name for name, _ in frames_pre] == ["error"]
    pre_session_id = next(iter(repo_pre.sessions.keys()))
    pre_msgs = repo_pre.get_messages(pre_session_id)
    assert len(pre_msgs) == 1
    assert pre_msgs[0].role == "user"


# --------------------------------------------------------------------------- #
# 7. Empty retrieval: Arabic & English fallbacks, LLM not called, persisted
# --------------------------------------------------------------------------- #
async def test_empty_retrieval_returns_bilingual_fallback_without_calling_llm() -> None:
    """When retrieval returns 0 chunks, stream bilingual fallback and skip LLM."""
    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["Should never be called"])
    empty_retriever = StubRetriever([])
    app = _build_test_app(repo=repo, llm=llm, retriever=empty_retriever)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res_en = await client.post(
            "/api/v1/chat",
            json={"message": "What is the policy on spacecraft parking?"},
        )
        res_ar = await client.post(
            "/api/v1/chat",
            json={"message": "ما هي شروط التخرج من القسم؟"},
        )

    assert llm.calls == []

    frames_en = parse_sse_frames(res_en.text)
    assert [name for name, _ in frames_en] == ["token", "citations", "done"]
    assert frames_en[0][1]["text"] == FALLBACK_NOT_FOUND_EN
    assert frames_en[1][1]["citations"] == []

    frames_ar = parse_sse_frames(res_ar.text)
    assert [name for name, _ in frames_ar] == ["token", "citations", "done"]
    assert frames_ar[0][1]["text"] == FALLBACK_NOT_FOUND_AR
    assert frames_ar[1][1]["citations"] == []

    for session_id in repo.sessions:
        msgs = repo.get_messages(session_id)
        assert len(msgs) == 2
        assert msgs[1].role == "assistant"
        assert msgs[1].citations == []


# --------------------------------------------------------------------------- #
# 8. Retrieval or embedder failure: error event, user persisted, no done
# --------------------------------------------------------------------------- #
async def test_retrieval_or_embedder_failure_emits_error_event() -> None:
    """Retrieval failure yields an SSE error event, keeps user row, omits done."""
    repo = InMemoryChatRepository()
    llm = FakeLLMClient()
    failing_retriever = StubRetriever(error=RetrievalError("Embedder failed."))
    app = _build_test_app(repo=repo, llm=llm, retriever=failing_retriever)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={"message": "Check prerequisites for CSCI205"},
        )

    frames = parse_sse_frames(response.text)
    assert [name for name, _ in frames] == ["error"]
    assert frames[0][1]["error"]["code"] == "retrieval_error"

    session_id = next(iter(repo.sessions.keys()))
    msgs = repo.get_messages(session_id)
    assert len(msgs) == 1
    assert msgs[0].role == "user"


# --------------------------------------------------------------------------- #
# 9. Pluggability: override router, retriever, and prompt builder via Depends
# --------------------------------------------------------------------------- #
async def test_pluggable_router_retriever_and_prompt_builder_overrides() -> None:
    """Custom router, retriever, and prompt builder plug in cleanly via Depends."""

    class CustomRouter:
        async def route(
            self,
            message: str,
            hint_domain: Optional[ChatDomain],
            history: Sequence[ChatMessage],
        ) -> RoutingDecision:
            _ = (message, hint_domain, history)
            return RoutingDecision(
                domain="internships",
                intent="internship_eligibility",
                confidence=0.98,
            )

    class CustomPromptBuilder:
        def build(
            self,
            decision: RoutingDecision,
            history: Sequence[ChatMessage],
            chunks: Sequence[RetrievedChunk],
            message: str,
        ) -> PromptBundle:
            _ = (history, chunks)
            return PromptBundle(
                system=f"Custom domain={decision.domain} intent={decision.intent}",
                messages=[ChatMessage(role="user", content=message)],
                prompt_version="custom-advising-v3",
            )

    repo = InMemoryChatRepository()
    llm = FakeLLMClient(responses=["Custom response."])
    retriever = StubRetriever(_sample_chunks()[:1])
    app = _build_test_app(repo=repo, llm=llm, retriever=retriever)
    app.dependency_overrides[get_intent_router] = lambda: CustomRouter()
    app.dependency_overrides[get_prompt_builder] = lambda: CustomPromptBuilder()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={"message": "Can I register for summer internship?"},
        )

    assert response.status_code == 200
    frames = parse_sse_frames(response.text)
    done_data = DoneEventPayload.model_validate(frames[-1][1])

    assert retriever.calls[0][1].domain == "internships"
    assert retriever.calls[0][1].intent == "internship_eligibility"
    stored_msgs = repo.get_messages(done_data.session_id)
    assert stored_msgs[1].prompt_version == "custom-advising-v3"


# --------------------------------------------------------------------------- #
# 10. SSE framing: multi-line and Arabic text round-trip, comments ignored
# --------------------------------------------------------------------------- #
async def test_sse_framing_multiline_and_arabic_roundtrip() -> None:
    """Multi-line and Arabic tokens stay single-line on the wire and round-trip."""
    multiline_arabic = (
        "السطر الأول: متطلبات التخرج\nالسطر الثاني: 132 ساعة [1]\r\nالسطر الثالث"
    )
    frame = encode_sse_frame("token", {"text": multiline_arabic})
    assert frame.endswith("\n\n")
    lines = frame.strip().splitlines()
    assert len(lines) == 2
    assert lines[0] == "event: token"
    assert lines[1].startswith("data: ")

    combined = HEARTBEAT_FRAME + frame + HEARTBEAT_FRAME
    parsed = parse_sse_frames(combined)
    assert parsed == [("token", {"text": multiline_arabic})]


# --------------------------------------------------------------------------- #
# 11. Heartbeat: slow stream emits `: ping` and leaves no pending tasks
# --------------------------------------------------------------------------- #
async def test_heartbeat_emits_ping_and_cleans_up_tasks() -> None:
    """Idle streams emit ': ping' comments and leave zero leaked tasks."""

    async def _slow_source() -> AsyncIterator[str]:
        await asyncio.sleep(0.06)
        yield encode_sse_frame("token", {"text": "hello"})

    baseline_tasks = set(asyncio.all_tasks())
    collected: List[str] = []
    async for item in with_heartbeat(_slow_source(), interval_seconds=0.02):
        collected.append(item)

    assert HEARTBEAT_FRAME in collected
    parsed = parse_sse_frames("".join(collected))
    assert parsed == [("token", {"text": "hello"})]
    assert set(asyncio.all_tasks()) <= baseline_tasks


# --------------------------------------------------------------------------- #
# 12. Concurrency: two simultaneous chats on different sessions do not mix
# --------------------------------------------------------------------------- #
async def test_concurrent_chats_on_different_sessions_remain_isolated() -> None:
    """Simultaneous requests across two sessions never cross-contaminate messages."""
    repo = InMemoryChatRepository()
    llm = FakeLLMClient(
        responses=None,
        model="concurrent-fake",
        token_delay=0.005,
    )
    retriever = StubRetriever(_sample_chunks())
    app = _build_test_app(repo=repo, llm=llm, retriever=retriever)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res_a, res_b = await asyncio.gather(
            client.post("/api/v1/chat", json={"message": "Question from Alice"}),
            client.post("/api/v1/chat", json={"message": "Question from Bob"}),
        )

    sid_a = DoneEventPayload.model_validate(
        parse_sse_frames(res_a.text)[-1][1]
    ).session_id
    sid_b = DoneEventPayload.model_validate(
        parse_sse_frames(res_b.text)[-1][1]
    ).session_id
    assert sid_a != sid_b

    msgs_a = repo.get_messages(sid_a)
    msgs_b = repo.get_messages(sid_b)
    assert len(msgs_a) == 2 and len(msgs_b) == 2
    assert msgs_a[0].content == "Question from Alice"
    assert "Question from Alice" in msgs_a[1].content
    assert "Bob" not in msgs_a[1].content

    assert msgs_b[0].content == "Question from Bob"
    assert "Question from Bob" in msgs_b[1].content
    assert "Alice" not in msgs_b[1].content


# --------------------------------------------------------------------------- #
# 13. Real PostgreSQL persistence against Task 2.6 schema (0006_chat_persistence)
# --------------------------------------------------------------------------- #
@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    """Migrate the test database and yield a clean asyncpg pool for chat tests."""
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    db_pool = await create_pool(settings.DATABASE_URL)
    try:
        await db_pool.execute(
            "TRUNCATE message_feedback, chat_messages, chat_sessions, users CASCADE"
        )
        yield db_pool
    finally:
        await db_pool.execute(
            "TRUNCATE message_feedback, chat_messages, chat_sessions, users CASCADE"
        )
        await db_pool.close()


async def test_postgres_chat_repository_end_to_end(pool: asyncpg.Pool) -> None:
    """Verify session creation, message + citation persistence, and history in Postgres."""
    pg_repo = AsyncpgChatRepository(pool)
    llm = FakeLLMClient(responses=["DB persisted answer [1]."])
    retriever = StubRetriever(_sample_chunks())

    app = create_app()
    app.dependency_overrides[get_chat_repository] = lambda: pg_repo
    app.dependency_overrides[get_llm_client] = lambda: llm
    app.dependency_overrides[get_context_retriever] = lambda: retriever

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={
                "message": "Verify PostgreSQL persistence",
                "domain": "advising",
            },
        )

    assert response.status_code == 200
    frames = parse_sse_frames(response.text)
    done = DoneEventPayload.model_validate(frames[-1][1])

    session_row = await pg_repo.get_session(done.session_id)
    assert session_row is not None
    assert session_row.domain == "advising"

    history = await pg_repo.load_history(done.session_id)
    assert [(m.role, m.content) for m in history] == [
        ("user", "Verify PostgreSQL persistence"),
        ("assistant", "DB persisted answer [1]."),
    ]

    db_rows = await pool.fetch(
        "SELECT id, role, content, citations, prompt_version, latency_ms "
        "FROM chat_messages WHERE session_id = $1 ORDER BY created_at ASC",
        done.session_id,
    )
    assert len(db_rows) == 2
    assert db_rows[0]["id"] == done.user_message_id
    assert db_rows[1]["id"] == done.message_id
    assert db_rows[1]["prompt_version"] == "placeholder-v0"
    assert db_rows[1]["latency_ms"] is not None and db_rows[1]["latency_ms"] >= 0
