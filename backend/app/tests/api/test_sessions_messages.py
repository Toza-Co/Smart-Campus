"""Task 7.8: ``GET /api/v1/sessions/{id}/messages`` and live-vs-reloaded citations.

Fake LLM provider only (no Colab). Students are the synthetic demo ids
990000049-990000051; no real student data. Expected values come from the test
inputs (the stub chunks and the stored rows), never from the code's output.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence
from uuid import UUID, uuid4

import asyncpg
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings, settings
from app.db.chat_repository import AsyncpgChatRepository, InMemoryChatRepository
from app.ingestion.store import create_pool, migrate_database
from app.llm.errors import LLMRateLimitError
from app.llm.factory import get_llm_client
from app.llm.fake import FakeLLMClient
from app.main import create_app
from app.services.chat.defaults import (
    PassthroughRouter,
    PlaceholderPromptBuilder,
    get_chat_repository,
    get_context_retriever,
)
from app.services.chat.events import CitationsEvent, TokenEvent
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import (
    ChatTurnInput,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.chat.sse import parse_sse_frames
from app.services.retrieval import RetrievedChunk

pytestmark = pytest.mark.asyncio

OWNER_SID = "990000049"
OTHER_SID = "990000050"
UNLINKED_SID = "990000051"
OWNER_USER = UUID("00000000-0000-0000-0000-00000000a049")
OTHER_USER = UUID("00000000-0000-0000-0000-00000000a050")
OWNER_EMAIL = "salma.fawzy@demo.smartcampus.test"
OTHER_EMAIL = "khaled.mounir@demo.smartcampus.test"
QUESTION = "How many credits are required to graduate?"
ANSWER = "Graduation requires 132 credits [1]."

MESSAGES_URL = "/api/v1/sessions/{}/messages"

# The citations the stub chunks must produce, written by hand from the chunks.
EXPECTED_CITATIONS = [
    {
        "index": 1,
        "chunk_id": "cs_bylaws.md#0001",
        "source_file": "cs_bylaws.md",
        "section": "Article 4: Graduation Requirements",
        "page_numbers": [3, 4],
        "snippet": "Students must complete 132 credit hours to graduate from CS.",
        "score": 0.9137254901960784,
        "language": "en",
    },
    {
        "index": 2,
        "chunk_id": "internship_guide.md#0002",
        "source_file": "internship_guide.md",
        "section": "شروط التدريب",
        "page_numbers": None,
        "snippet": "يتطلب التدريب الصيفي إتمام 90 ساعة معتمدة على الأقل.",
        "score": 0.84,
        "language": "ar",
    },
]


def _chunks() -> List[RetrievedChunk]:
    return [
        RetrievedChunk(
            chunk_id="cs_bylaws.md#0001",
            content="Students must complete 132 credit hours to graduate from CS.",
            source_file="cs_bylaws.md",
            section="Article 4: Graduation Requirements",
            score=0.9137254901960784,
            language="en",
            domain="advising",
            department="CS",
            academic_year="2024-2025",
            chunk_index=1,
            page_start=3,
            page_end=4,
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
    def __init__(self, chunks: Optional[Sequence[RetrievedChunk]] = None) -> None:
        self.chunks = list(chunks) if chunks is not None else _chunks()

    async def retrieve(
        self, query: str, decision: RoutingDecision, filters: RetrievalFilters
    ) -> List[RetrievedChunk]:
        return list(self.chunks)


def _in_memory_repo() -> InMemoryChatRepository:
    repo = InMemoryChatRepository()
    repo.student_users[OWNER_SID] = OWNER_USER
    repo.student_users[OTHER_SID] = OTHER_USER
    return repo


def _app(
    repo: Any,
    *,
    llm: Optional[FakeLLMClient] = None,
    retriever: Optional[StubRetriever] = None,
    dev: bool = True,
) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_chat_repository] = lambda: repo
    app.dependency_overrides[get_llm_client] = lambda: llm or FakeLLMClient(
        responses=[ANSWER]
    )
    app.dependency_overrides[get_context_retriever] = lambda: (
        retriever or StubRetriever()
    )
    mode = "dev" if dev else "none"
    test_settings = settings.model_copy(update={"AUTH_MODE": mode})
    app.dependency_overrides[get_settings] = lambda: test_settings
    return app


def _headers(student_id: Optional[str]) -> Dict[str, str]:
    return {"X-Student-Id": student_id} if student_id else {}


async def _chat(
    app: FastAPI,
    student_id: Optional[str],
    message: str = QUESTION,
    session_id: Optional[UUID] = None,
) -> tuple[Any, List[tuple[str, Any]]]:
    body: Dict[str, Any] = {"message": message, "domain": "advising"}
    if session_id is not None:
        body["session_id"] = str(session_id)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t"
    ) as client:
        res = await client.post("/api/v1/chat", json=body, headers=_headers(student_id))
    return res, parse_sse_frames(res.text) if res.status_code == 200 else []


async def _messages(
    app: FastAPI, session_id: UUID, student_id: Optional[str], **params: Any
) -> Any:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t"
    ) as client:
        return await client.get(
            MESSAGES_URL.format(session_id),
            params=params,
            headers=_headers(student_id),
        )


def _streamed_citations(frames: List[tuple[str, Any]]) -> Optional[List[Any]]:
    found = [data["citations"] for name, data in frames if name == "citations"]
    assert len(found) <= 1
    return found[0] if found else None


# --------------------------------------------------------------------------- #
# 1. Live equals reloaded (in memory and through real PostgreSQL jsonb)
# --------------------------------------------------------------------------- #
async def test_live_citations_equal_reloaded_in_memory() -> None:
    repo = _in_memory_repo()
    app = _app(repo)
    res, frames = await _chat(app, OWNER_SID)
    assert res.status_code == 200
    live = _streamed_citations(frames)
    assert live == EXPECTED_CITATIONS

    session_id = UUID(res.headers["x-session-id"])
    reload = await _messages(app, session_id, OWNER_SID)
    assert reload.status_code == 200
    body = reload.json()
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][0]["citations"] == []
    assert body["messages"][0]["content"] == QUESTION
    assert body["messages"][1]["content"] == ANSWER
    assert body["messages"][1]["citations"] == live
    assert body["next_cursor"] is None


# --------------------------------------------------------------------------- #
# 2. No retrieved context: [] streamed, [] stored, [] reloaded
# --------------------------------------------------------------------------- #
async def test_no_context_turn_stores_and_returns_empty_list() -> None:
    repo = _in_memory_repo()
    app = _app(repo, retriever=StubRetriever([]))
    res, frames = await _chat(app, OWNER_SID)
    assert _streamed_citations(frames) == []
    body = (await _messages(app, UUID(res.headers["x-session-id"]), OWNER_SID)).json()
    assert body["messages"][-1]["role"] == "assistant"
    assert body["messages"][-1]["citations"] == []


# --------------------------------------------------------------------------- #
# 3. In-stream error and cancellation: nothing stored that was never streamed
# --------------------------------------------------------------------------- #
async def test_mid_stream_error_reload_matches_what_the_client_saw() -> None:
    repo = _in_memory_repo()
    llm = FakeLLMClient(
        responses=["Alpha Beta Gamma Delta"],
        error=LLMRateLimitError(),
        error_after_tokens=2,
    )
    app = _app(repo, llm=llm)
    res, frames = await _chat(app, OWNER_SID)
    assert [n for n, _ in frames] == ["token", "token", "error"]
    assert _streamed_citations(frames) is None  # the client saw no citations

    body = (await _messages(app, UUID(res.headers["x-session-id"]), OWNER_SID)).json()
    assistant = body["messages"][-1]
    assert assistant["role"] == "assistant"
    assert assistant["content"] == "Alpha Beta "
    assert assistant["citations"] == []


async def test_cancelled_stream_before_citations_stores_none() -> None:
    repo = _in_memory_repo()
    session = await repo.create_session(domain="advising", user_id=OWNER_USER)
    user_msg = await repo.add_message(session.id, "user", QUESTION)
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=StubRetriever(),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=FakeLLMClient(responses=["One Two Three"], token_delay=0.01),
        repository=repo,
    )
    gen = orchestrator.run(
        ChatTurnInput(
            session_id=session.id,
            user_message_id=user_msg.id,
            message=QUESTION,
            hint_domain="advising",
        )
    )
    first = await anext(gen)
    assert isinstance(first, TokenEvent)
    aclose = getattr(gen, "aclose", None)
    assert callable(aclose)
    await aclose()

    stored = repo.get_messages(session.id)
    assert stored[-1].role == "assistant"
    assert stored[-1].content == "One "
    assert stored[-1].citations == []


async def test_citations_received_then_cancelled_are_stored() -> None:
    """Once the citations event was handed over, the stored list equals it."""
    repo = _in_memory_repo()
    session = await repo.create_session(domain="advising", user_id=OWNER_USER)
    user_msg = await repo.add_message(session.id, "user", QUESTION)
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=StubRetriever(),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=FakeLLMClient(responses=["Only"]),
        repository=repo,
    )
    seen: List[Any] = []
    async for event in orchestrator.run(
        ChatTurnInput(
            session_id=session.id,
            user_message_id=user_msg.id,
            message=QUESTION,
            hint_domain="advising",
        )
    ):
        if isinstance(event, CitationsEvent):
            seen = [c.model_dump(mode="json") for c in event.citations]
    assert seen == EXPECTED_CITATIONS
    assert repo.get_messages(session.id)[-1].citations == seen


# --------------------------------------------------------------------------- #
# 4. Ownership: same 404 for a foreign and a missing session
# --------------------------------------------------------------------------- #
async def test_foreign_session_gets_the_same_404_as_a_missing_one() -> None:
    repo = _in_memory_repo()
    app = _app(repo)
    res, _ = await _chat(app, OWNER_SID)
    owned = UUID(res.headers["x-session-id"])

    foreign = await _messages(app, owned, OTHER_SID)
    missing = await _messages(app, uuid4(), OTHER_SID)
    unlinked = await _messages(app, owned, UNLINKED_SID)
    assert foreign.status_code == missing.status_code == unlinked.status_code == 404
    assert foreign.json() == missing.json() == unlinked.json()
    assert foreign.json()["error"]["code"] == "session_not_found"
    assert str(owned) not in foreign.text


async def test_messages_route_requires_an_identified_student() -> None:
    repo = _in_memory_repo()
    app = _app(repo)
    res, _ = await _chat(app, OWNER_SID)
    owned = UUID(res.headers["x-session-id"])
    assert (await _messages(app, owned, None)).status_code == 401
    assert (await _messages(_app(repo, dev=False), owned, OWNER_SID)).status_code == 401


async def test_chat_cannot_continue_someone_elses_session() -> None:
    repo = _in_memory_repo()
    app = _app(repo)
    res, _ = await _chat(app, OWNER_SID)
    owned = UUID(res.headers["x-session-id"])

    other, _ = await _chat(app, OTHER_SID, session_id=owned)
    anonymous, _ = await _chat(app, None, session_id=owned)
    missing, _ = await _chat(app, OTHER_SID, session_id=uuid4())
    assert other.status_code == anonymous.status_code == missing.status_code == 404
    # same session id, so the bodies match exactly; a missing id differs
    # only by the id echoed in the message
    assert other.json() == anonymous.json()
    assert other.json()["error"]["code"] == missing.json()["error"]["code"]
    # nothing was appended to the owner's session
    assert len(repo.get_messages(owned)) == 2

    again, _ = await _chat(app, OWNER_SID, session_id=owned)
    assert again.status_code == 200
    assert len(repo.get_messages(owned)) == 4


async def test_anonymous_chat_still_works_but_cannot_be_reloaded() -> None:
    repo = _in_memory_repo()
    app = _app(repo)
    res, frames = await _chat(app, None)
    assert res.status_code == 200 and frames[-1][0] == "done"
    session_id = UUID(res.headers["x-session-id"])
    follow_up, _ = await _chat(app, None, session_id=session_id)
    assert follow_up.status_code == 200
    assert (await _messages(app, session_id, OWNER_SID)).status_code == 404


async def test_malformed_student_header_on_chat_is_401() -> None:
    res, _ = await _chat(_app(_in_memory_repo()), "12345")
    assert res.status_code == 401


# --------------------------------------------------------------------------- #
# 7. OpenAPI: one shared Citation with all eight fields
# --------------------------------------------------------------------------- #
async def test_openapi_has_the_shared_citation_schema() -> None:
    schema = create_app().openapi()
    citation = schema["components"]["schemas"]["Citation"]
    assert set(citation["properties"]) == {
        "index",
        "chunk_id",
        "source_file",
        "section",
        "page_numbers",
        "snippet",
        "score",
        "language",
    }
    assert all(
        citation["properties"][f].get("description") for f in citation["properties"]
    )
    assert citation.get("examples")
    assert citation.get("additionalProperties") is not False
    route = schema["paths"]["/api/v1/sessions/{session_id}/messages"]["get"]
    ok = route["responses"]["200"]["content"]["application/json"]["schema"]
    assert ok["$ref"].endswith("/SessionMessagesResponse")
    message = schema["components"]["schemas"]["SessionMessage"]
    assert message["properties"]["citations"]["items"]["$ref"].endswith("/Citation")
    params = {p["name"] for p in route.get("parameters", [])}
    assert params == {"session_id", "limit", "cursor"}


# --------------------------------------------------------------------------- #
# Real PostgreSQL
# --------------------------------------------------------------------------- #
_RESET = "TRUNCATE message_feedback, chat_messages, chat_sessions, users CASCADE"


@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    db_pool = await create_pool(settings.DATABASE_URL)
    await db_pool.execute(_RESET)
    await db_pool.executemany(
        "INSERT INTO students (student_id, full_name) VALUES ($1, $2) "
        "ON CONFLICT (student_id) DO NOTHING",
        [
            (990000049, "Salma Fawzy"),
            (990000050, "Khaled Mounir"),
            (990000051, "Dina Raouf"),
        ],
    )
    await db_pool.executemany(
        "INSERT INTO users (id, email, role, student_id) "
        "VALUES ($1, $2, 'student', $3)",
        [
            (OWNER_USER, OWNER_EMAIL, 990000049),
            (OTHER_USER, OTHER_EMAIL, 990000050),
        ],
    )
    try:
        yield db_pool
    finally:
        await db_pool.execute(_RESET)
        await db_pool.close()


async def _seed_session(pool: asyncpg.Pool, owner: UUID) -> UUID:
    return await pool.fetchval(
        "INSERT INTO chat_sessions (user_id, domain) "
        "VALUES ($1, 'advising') RETURNING id",
        owner,
    )


async def _seed_message(
    pool: asyncpg.Pool,
    session_id: UUID,
    role: str,
    content: str,
    at: datetime,
    citations: Any = "[]",
    message_id: Optional[UUID] = None,
) -> UUID:
    return await pool.fetchval(
        "INSERT INTO chat_messages "
        "(id, session_id, role, content, citations, created_at) "
        "VALUES ($1, $2, $3, $4, $5::jsonb, $6) RETURNING id",
        message_id or uuid4(),
        session_id,
        role,
        content,
        citations,
        at,
    )


async def test_live_citations_equal_reloaded_through_postgres(
    pool: asyncpg.Pool,
) -> None:
    app = _app(AsyncpgChatRepository(pool))
    res, frames = await _chat(app, OWNER_SID)
    assert res.status_code == 200
    live = _streamed_citations(frames)
    assert live == EXPECTED_CITATIONS

    session_id = UUID(res.headers["x-session-id"])
    owner = await pool.fetchval(
        "SELECT user_id FROM chat_sessions WHERE id = $1", session_id
    )
    assert owner == OWNER_USER

    body = (await _messages(app, session_id, OWNER_SID)).json()
    reloaded = body["messages"][1]["citations"]
    assert reloaded == live
    for got, want in zip(reloaded, live, strict=True):
        for field in want:
            assert got[field] == want[field], field
            assert type(got[field]) is type(want[field]), field


async def test_postgres_foreign_session_404_matches_missing(pool: asyncpg.Pool) -> None:
    app = _app(AsyncpgChatRepository(pool))
    owned = await _seed_session(pool, OWNER_USER)
    foreign = await _messages(app, owned, OTHER_SID)
    missing = await _messages(app, uuid4(), OTHER_SID)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


# --------------------------------------------------------------------------- #
# 5. Pagination: order, limit, cursor, last page, limits
# --------------------------------------------------------------------------- #
async def test_pagination_order_limit_cursor_and_last_page(pool: asyncpg.Pool) -> None:
    app = _app(AsyncpgChatRepository(pool))
    session_id = await _seed_session(pool, OWNER_USER)
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    contents = [f"m{i}" for i in range(1, 6)]
    for i, text in enumerate(contents):
        role = "user" if i % 2 == 0 else "assistant"
        await _seed_message(pool, session_id, role, text, t0 + timedelta(minutes=i))
    # a system message is never returned
    await _seed_message(
        pool, session_id, "system", "prompt text", t0 + timedelta(seconds=30)
    )

    seen: List[str] = []
    cursor: Optional[str] = None
    pages = 0
    while True:
        params: Dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        res = await _messages(app, session_id, OWNER_SID, **params)
        assert res.status_code == 200
        body = res.json()
        pages += 1
        seen.extend(m["content"] for m in body["messages"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == contents
    assert pages == 3
    assert "prompt text" not in seen

    # exactly one full last page: no next cursor
    res = await _messages(app, session_id, OWNER_SID, limit=5)
    assert len(res.json()["messages"]) == 5
    assert res.json()["next_cursor"] is None

    default = (await _messages(app, session_id, OWNER_SID)).json()
    assert [m["content"] for m in default["messages"]] == contents


async def test_pagination_ties_on_created_at_are_ordered_by_id(
    pool: asyncpg.Pool,
) -> None:
    app = _app(AsyncpgChatRepository(pool))
    session_id = await _seed_session(pool, OWNER_USER)
    at = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    ids = [UUID(f"00000000-0000-0000-0000-00000000000{n}") for n in (3, 1, 2)]
    for n, mid in enumerate(ids):
        await _seed_message(pool, session_id, "user", f"tie{n}", at, message_id=mid)
    got: List[str] = []
    cursor: Optional[str] = None
    while True:
        params: Dict[str, Any] = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        body = (await _messages(app, session_id, OWNER_SID, **params)).json()
        got.extend(m["id"] for m in body["messages"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert got == [str(i) for i in sorted(ids)]


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"limit": 201}, 422),
        ({"limit": 0}, 422),
        ({"limit": 200}, 200),
        ({"cursor": "not-a-cursor"}, 422),
        ({"cursor": "e30"}, 422),  # base64 of "{}"
    ],
)
async def test_limit_and_cursor_validation(
    pool: asyncpg.Pool, params: Dict[str, Any], status: int
) -> None:
    app = _app(AsyncpgChatRepository(pool))
    session_id = await _seed_session(pool, OWNER_USER)
    res = await _messages(app, session_id, OWNER_SID, **params)
    assert res.status_code == status
    if status == 422 and "cursor" in params:
        assert res.json()["error"]["code"] == "invalid_cursor"


# --------------------------------------------------------------------------- #
# 6. Old stored shapes are converted on read; unreadable rows return []
# --------------------------------------------------------------------------- #
async def test_old_shape_rows_are_converted_and_unreadable_rows_are_empty(
    pool: asyncpg.Pool,
) -> None:
    app = _app(AsyncpgChatRepository(pool))
    session_id = await _seed_session(pool, OWNER_USER)
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    legacy = [
        {
            "document": "cs_new_bylaws_25.md",
            "article": "Course Prerequisites",
            "page": 27,
            "chunk_id": "cs_new_bylaws_25.md#0012",
        }
    ]
    await _seed_message(pool, session_id, "assistant", "legacy", t0, json.dumps(legacy))
    await _seed_message(
        pool, session_id, "assistant", "object", t0 + timedelta(minutes=1), '{"x": 1}'
    )
    await _seed_message(
        pool,
        session_id,
        "assistant",
        "unknown",
        t0 + timedelta(minutes=2),
        '[{"title": "no source"}]',
    )
    res = await _messages(app, session_id, OWNER_SID)
    assert res.status_code == 200
    by_content = {m["content"]: m["citations"] for m in res.json()["messages"]}
    assert by_content["legacy"] == [
        {
            "index": 1,
            "chunk_id": "cs_new_bylaws_25.md#0012",
            "source_file": "cs_new_bylaws_25.md",
            "section": "Course Prerequisites",
            "page_numbers": [27],
            "snippet": None,
            "score": None,
            "language": None,
        }
    ]
    assert by_content["object"] == []
    assert by_content["unknown"] == []


# --------------------------------------------------------------------------- #
# 8. No email, student ID or message text in the response or the logs
# --------------------------------------------------------------------------- #
async def test_no_identity_in_response_or_debug_logs(
    pool: asyncpg.Pool, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app(AsyncpgChatRepository(pool))
    res, _ = await _chat(app, OWNER_SID)
    session_id = UUID(res.headers["x-session-id"])

    caplog.clear()
    caplog.set_level(logging.DEBUG)
    reload = await _messages(app, session_id, OWNER_SID)
    assert reload.status_code == 200
    body = reload.json()

    for secret in (OWNER_SID, OWNER_EMAIL, "Salma Fawzy", str(OWNER_USER)):
        assert secret not in reload.text
        assert secret not in caplog.text
    # the message text is returned in the body, but never logged
    assert QUESTION not in caplog.text and ANSWER not in caplog.text
    assert set(body) == {"session_id", "messages", "next_cursor"}
    for message in body["messages"]:
        assert set(message) == {"id", "role", "content", "created_at", "citations"}
