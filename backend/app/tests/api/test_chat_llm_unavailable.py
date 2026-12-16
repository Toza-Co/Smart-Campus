"""Chat when the LLM endpoint (Colab tunnel) is down, slow or rejects the key.

Drives ``POST /api/v1/chat`` with the real ``OpenAICompatibleClient`` over a
mocked transport. Only chat is affected: the stream ends with one short
"temporarily unavailable" error event, and the health probes and other routes
keep answering 200. Uses a distinctive fake key only (Task 1.8).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, List

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.db.chat_repository import InMemoryChatRepository
from app.llm.factory import get_llm_client
from app.llm.openai_compatible import OpenAICompatibleClient
from app.llm.retry import RetryPolicy
from app.main import create_app
from app.schemas.chat import ErrorEventPayload
from app.services.chat.defaults import (
    PassthroughRouter,
    get_chat_repository,
    get_context_retriever,
    get_intent_router,
)
from app.services.chat.orchestrator import LLM_UNAVAILABLE_MESSAGE
from app.services.chat.protocols import RetrievalFilters, RoutingDecision
from app.services.chat.sse import parse_sse_frames
from app.services.retrieval import RetrievedChunk

pytestmark = pytest.mark.asyncio

FAKE_KEY = "test-fake-key-9f3a"
FAKE_BASE_URL = "https://colab-tunnel-9f3a.invalid/v1"
FAKE_HOST = "colab-tunnel-9f3a.invalid"
# Exception text the transport raises; must never reach the user or the logs.
RAW_ERROR_TEXT = "raw-transport-detail-7c1e"


class _OneChunkRetriever:
    """Always returns one chunk, so the orchestrator goes on to call the LLM."""

    async def retrieve(
        self, query: str, decision: RoutingDecision, filters: RetrievalFilters
    ) -> List[RetrievedChunk]:
        return [
            RetrievedChunk(
                chunk_id="cs_bylaws.md#0001",
                content="Students must complete 132 credit hours to graduate.",
                source_file="cs_bylaws.md",
                section="Article 4",
                score=0.9,
                language="en",
                domain="advising",
                department="CS",
                academic_year="2024-2025",
                chunk_index=1,
            )
        ]


class _ReadyEmbedder:
    status = "ready"


class _Conn:
    async def fetchval(
        self, query: str, *args: Any, timeout: float | None = None
    ) -> int:
        return 1


class _Pool:
    async def acquire(self) -> _Conn:
        return _Conn()

    async def release(self, conn: _Conn) -> None:
        return None


def _connect_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(
        f"{RAW_ERROR_TEXT} connecting to {request.url} with {FAKE_KEY}",
        request=request,
    )


def _read_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout(f"{RAW_ERROR_TEXT} {FAKE_KEY}", request=request)


def _unauthorized(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        401, json={"error": {"message": f"{RAW_ERROR_TEXT} bad key {FAKE_KEY}"}}
    )


def _build_app(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[FastAPI, OpenAICompatibleClient, InMemoryChatRepository]:
    async def _no_sleep(_: float) -> None:
        return None

    llm = OpenAICompatibleClient(
        base_url=FAKE_BASE_URL,
        api_key=SecretStr(FAKE_KEY),
        model="qwen2.5:7b-instruct",
        timeout=60.0,
        retry=RetryPolicy(
            max_retries=1, base_delay=1.0, max_delay=5.0, sleep=_no_sleep
        ),
        transport=httpx.MockTransport(handler),
    )
    repo = InMemoryChatRepository()
    app = create_app()
    app.dependency_overrides[get_chat_repository] = lambda: repo
    app.dependency_overrides[get_llm_client] = lambda: llm
    app.dependency_overrides[get_context_retriever] = lambda: _OneChunkRetriever()
    app.dependency_overrides[get_intent_router] = lambda: PassthroughRouter()
    # What the lifespan would set up; the LLM is deliberately not involved.
    app.state.embedder = _ReadyEmbedder()
    app.state.db_pool = _Pool()
    return app, llm, repo


@pytest.mark.parametrize(
    ("handler", "expected_code"),
    [
        (_connect_error, "llm_provider_error"),
        (_read_timeout, "llm_timeout"),
        (_unauthorized, "llm_auth_error"),
    ],
    ids=["unreachable", "timeout", "401"],
)
async def test_chat_reports_unavailable_and_other_routes_keep_working(
    handler: Callable[[httpx.Request], httpx.Response],
    expected_code: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    app, llm, repo = _build_app(handler)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            chat = await client.post(
                "/api/v1/chat",
                json={"message": "How many credits to graduate?", "domain": "advising"},
            )
            live = await client.get("/api/v1/health/live")
            ready = await client.get("/api/v1/health/ready")
            legacy = await client.get("/api/v1/health")
    finally:
        await llm.aclose()

    # Chat ends cleanly with one short, detail-free error event.
    assert chat.status_code == 200
    frames = parse_sse_frames(chat.text)
    assert [name for name, _ in frames] == ["error"]
    error = ErrorEventPayload.model_validate(frames[0][1]).error
    assert error.code == expected_code
    assert error.message == LLM_UNAVAILABLE_MESSAGE
    for leaked in (FAKE_KEY, FAKE_BASE_URL, FAKE_HOST, RAW_ERROR_TEXT, "httpx"):
        assert leaked not in chat.text

    # The question itself is still saved.
    session_id = next(iter(repo.sessions))
    assert [m.role for m in repo.get_messages(session_id)] == ["user"]

    # Probes and a non-chat route are unaffected; pods would stay ready.
    assert live.status_code == 200
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"
    assert legacy.status_code == 200

    # Nothing secret or raw in the logs either.
    for record in caplog.records:
        message = record.getMessage()
        for leaked in (FAKE_KEY, RAW_ERROR_TEXT):
            assert leaked not in message
    assert FAKE_KEY not in caplog.text
    assert RAW_ERROR_TEXT not in caplog.text
