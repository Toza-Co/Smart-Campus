"""``GET /api/v1/health/llm``: LLM reachability for the Teams bot (Task 1.10).

Uses the real ``OpenAICompatibleClient`` over ``httpx.MockTransport`` and a
distinctive fake key. Never a real key or URL.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.llm.fake import FakeLLMClient
from app.llm.health import LLM_HEALTH_TIMEOUT_SECONDS, LLMHealthCache
from app.llm.openai_compatible import OpenAICompatibleClient
from app.llm.retry import RetryPolicy
from app.main import create_app

pytestmark = pytest.mark.asyncio

FAKE_KEY = "test-fake-key-9f3a"
FAKE_HOST = "colab-tunnel-9f3a.invalid"
FAKE_BASE_URL = f"https://{FAKE_HOST}/v1"
MODEL = "qwen2.5:7b-instruct"
# Raw upstream / exception text that must never reach the body or the logs.
RAW_TEXT = "raw-upstream-detail-7c1e"

LLM = "/api/v1/health/llm"


class _ReadyEmbedder:
    status = "ready"


class _Conn:
    async def fetchval(self, query: str, *args: Any, timeout: Any = None) -> int:
        return 1


class _Pool:
    async def acquire(self) -> _Conn:
        return _Conn()

    async def release(self, conn: _Conn) -> None:
        return None


Handler = Callable[[httpx.Request], httpx.Response]


def _models_ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200, json={"object": "list", "data": [{"id": MODEL, "object": "model"}]}
    )


def _connect_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"{RAW_TEXT} {request.url} {FAKE_KEY}", request=request)


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout(f"{RAW_TEXT} {FAKE_KEY}", request=request)


def _status(code: int) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(code, text=f"{RAW_TEXT} key={FAKE_KEY}")

    return handler


def _model_missing(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"data": [{"id": "some-other-model"}]})


def _not_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text=f"<html>{RAW_TEXT}</html>")


class _Counter:
    """Wraps a handler, counting and recording upstream requests."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def _llm_client(handler: Handler) -> OpenAICompatibleClient:
    async def _no_sleep(_: float) -> None:
        return None

    return OpenAICompatibleClient(
        base_url=FAKE_BASE_URL,
        api_key=SecretStr(FAKE_KEY),
        model=MODEL,
        timeout=60.0,
        retry=RetryPolicy(
            max_retries=1, base_delay=1.0, max_delay=5.0, sleep=_no_sleep
        ),
        transport=httpx.MockTransport(handler),
    )


def _app(llm: Any, cache: LLMHealthCache | None = None) -> FastAPI:
    app = create_app()
    # What the lifespan would set up (ASGITransport does not run it).
    app.state.llm_client = llm
    app.state.embedder = _ReadyEmbedder()
    app.state.db_pool = _Pool()
    if cache is not None:
        app.state.llm_health_cache = cache
    return app


async def _get(app: FastAPI, *paths: str) -> list[httpx.Response]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return [await c.get(path) for path in paths]


async def _check(handler: Handler) -> tuple[httpx.Response, _Counter]:
    counter = _Counter(handler)
    llm = _llm_client(counter)
    try:
        (res,) = await _get(_app(llm), LLM)
    finally:
        await llm.aclose()
    return res, counter


# 1. Reachable and key accepted
async def test_reachable_with_accepted_key_is_ok() -> None:
    res, counter = await _check(_models_ok)
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
    assert res.headers["cache-control"] == "no-store"
    (request,) = counter.requests
    assert request.method == "GET"
    assert request.url.path == "/v1/models"  # no generation on the GPU
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"


# 2. Connection error, timeout and other failures
@pytest.mark.parametrize(
    "handler",
    [_connect_error, _timeout, _status(404), _status(502), _model_missing, _not_json],
    ids=["connect-error", "timeout", "404", "502", "model-missing", "not-json"],
)
async def test_unreachable_or_broken_endpoint_is_down(handler: Handler) -> None:
    res, counter = await _check(handler)
    assert res.status_code == 503
    assert res.json() == {"status": "down"}
    assert len(counter.requests) == 1  # no retries


# 3. Key rejected
@pytest.mark.parametrize("code", [401, 403])
async def test_rejected_key_is_unauthorized(code: int) -> None:
    res, _ = await _check(_status(code))
    assert res.status_code == 503
    assert res.json() == {"status": "unauthorized"}


# 4. Fake provider
async def test_fake_provider_reports_fake_without_any_request() -> None:
    (res,) = await _get(_app(FakeLLMClient(model=MODEL)), LLM)
    assert res.status_code == 200
    assert res.json() == {"status": "fake"}


# 5. Nothing secret or raw in the body or the logs
@pytest.mark.parametrize(
    "handler",
    [_models_ok, _connect_error, _timeout, _status(401), _status(500), _not_json],
)
async def test_body_and_logs_never_show_key_url_or_error_text(
    handler: Handler, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    res, _ = await _check(handler)
    texts = [res.text, caplog.text, *(r.getMessage() for r in caplog.records)]
    for text in texts:
        for secret in (FAKE_KEY, FAKE_HOST, FAKE_BASE_URL, RAW_TEXT):
            assert secret not in text
    assert set(res.json()) == {"status"}


# 6. Caching
async def test_two_calls_inside_the_cache_window_make_one_upstream_request() -> None:
    counter = _Counter(_models_ok)
    llm = _llm_client(counter)
    try:
        first, second = await _get(_app(llm), LLM, LLM)
    finally:
        await llm.aclose()
    assert first.json() == second.json() == {"status": "ok"}
    assert len(counter.requests) == 1


async def test_a_new_check_runs_after_the_cache_window() -> None:
    now = [100.0]
    cache = LLMHealthCache(ttl=10.0, clock=lambda: now[0])
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("off", request=request)
        return _models_ok(request)

    llm = _llm_client(flaky)
    app = _app(llm, cache)
    try:
        (down,) = await _get(app, LLM)
        now[0] += 9.9
        (still_cached,) = await _get(app, LLM)
        now[0] += 0.2
        (recovered,) = await _get(app, LLM)
    finally:
        await llm.aclose()
    assert down.json()["status"] == "down"
    assert still_cached.json()["status"] == "down"
    assert recovered.json()["status"] == "ok"
    assert calls["n"] == 2


async def test_concurrent_calls_share_one_upstream_request() -> None:
    import asyncio

    counter = _Counter(_models_ok)
    llm = _llm_client(counter)
    app = _app(llm)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t"
        ) as client:
            results = await asyncio.gather(*(client.get(LLM) for _ in range(5)))
    finally:
        await llm.aclose()
    assert all(r.json() == {"status": "ok"} for r in results)
    assert len(counter.requests) == 1


async def test_check_is_capped_by_the_short_timeout() -> None:
    assert LLM_HEALTH_TIMEOUT_SECONDS <= 5
    counter = _Counter(_models_ok)
    llm = _llm_client(counter)
    try:
        await llm.check_health(LLM_HEALTH_TIMEOUT_SECONDS)
    finally:
        await llm.aclose()
    timeout = counter.requests[0].extensions["timeout"]
    assert set(timeout.values()) == {LLM_HEALTH_TIMEOUT_SECONDS}


# 7. Probes are unaffected when the LLM is down
@pytest.mark.parametrize("handler", [_connect_error, _status(401)])
async def test_live_and_ready_stay_200_when_the_llm_is_down(handler: Handler) -> None:
    llm = _llm_client(handler)
    try:
        llm_res, live, ready, legacy = await _get(
            _app(llm),
            LLM,
            "/api/v1/health/live",
            "/api/v1/health/ready",
            "/api/v1/health",
        )
    finally:
        await llm.aclose()
    assert llm_res.status_code == 503
    assert live.status_code == 200
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"
    assert "llm" not in ready.json()["checks"]
    assert legacy.status_code == 200
