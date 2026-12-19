"""Teams bot endpoint (Task 7.16): auth, triage, answers, fallback, privacy.

Everything is local: test RSA keys sign the Azure-style tokens (the SDK's JWKS
lookup is patched to return the test key), a fake channel client records what
would be sent to Teams, and the chat orchestrator runs with the fake LLM and a
stub retriever. No Colab, no Azure, no network. Fake secret only.
"""

from __future__ import annotations

import ast
import asyncio
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Literal, Optional

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from microsoft_agents.activity import Activity, ResourceResponse
from microsoft_agents.hosting.core import (
    ChannelServiceClientFactoryBase,
    JwtTokenValidator,
)
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, settings
from app.llm.errors import LLMError, LLMTimeoutError
from app.llm.fake import FakeLLMClient
from app.llm.health import LLMHealthStatus
from app.main import create_app
from app.services.chat.defaults import PassthroughRouter, PlaceholderPromptBuilder
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import RetrievalFilters, RoutingDecision
from app.services.embedding_client import FakeQueryEmbedder
from app.services.retrieval import RetrievedChunk
from app.services.teams_bot import runtime as runtime_module
from app.services.teams_bot.answer import (
    AnswerService,
    InternshipsOnlyRouter,
    NullChatRepository,
)
from app.services.teams_bot.limits import ActivityDedup, SlidingWindowLimiter
from app.services.teams_bot.policy import format_answer, mask_ids, question_text
from app.services.teams_bot.runtime import TeamsBotRuntime
from app.schemas.chat import Citation
from app.teams_main import create_teams_app

pytestmark = pytest.mark.asyncio

ROUTE = "/api/v1/teams/messages"
APP_ID = "00000000-0000-4000-8000-00000000a11d"
TENANT_ID = "00000000-0000-4000-8000-0000000007e5"
FAKE_SECRET = "test-fake-secret-9f3a"
BOT_ID = f"28:{APP_ID}"
BOT_NAME = "Campus Bot"
USER_ID = "29:fake-user-1"
SERVICE_URL = "https://smba.trafficmanager.net/emea/"
GUIDELINES_URL = "https://guidelines.example.edu/internships"
HOURS_TEXT = "The assistant is available during testing hours only."
CHANNEL_CONV = "19:fake-channel@thread.tacv2;messageid=1700000000001"
PERSONAL_CONV = "a:fake-personal-chat"
QUESTION = "How many hours is the summer internship?"
ANSWER = "The summer internship is 240 hours [1]."
SNIPPET = "Each student must complete 240 training hours during the summer."
# Text the fake LLM raises; must never reach Teams or the logs.
RAW_ERROR = "raw-llm-detail-7c1e https://colab-9f3a.invalid/v1"


# --------------------------------------------------------------------------- #
# Keys and tokens
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def rsa_keys() -> Dict[str, Any]:
    good = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return {"good": good, "other": other}


@pytest.fixture(autouse=True)
def _patch_jwks(monkeypatch: pytest.MonkeyPatch, rsa_keys: Dict[str, Any]) -> None:
    """The SDK would fetch signing keys over the network; serve the test key."""

    async def _signing_key(jwks_uri: str, header: Dict[str, Any]) -> Any:
        return rsa_keys["good"].public_key()

    monkeypatch.setattr(
        JwtTokenValidator._jwk_client_manager, "get_signing_key", _signing_key
    )


def make_token(rsa_keys: Dict[str, Any], *, key: str = "good", **overrides: Any) -> str:
    now = int(time.time())
    claims: Dict[str, Any] = {
        "aud": APP_ID,
        "iss": "https://api.botframework.com",
        "iat": now,
        "nbf": now,
        "exp": now + 3600,
        "serviceurl": SERVICE_URL,
    }
    claims.update(overrides)
    return jwt.encode(
        claims, rsa_keys[key], algorithm="RS256", headers={"kid": "test-kid"}
    )


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #
@dataclass
class Sent:
    method: str
    conversation_id: str
    reply_to_id: Optional[str]
    activity: Activity


class _Conversations:
    def __init__(self, log: List[Sent]) -> None:
        self._log = log

    async def reply_to_activity(
        self, conversation_id: str, activity_id: str, body: Activity, **_: Any
    ) -> ResourceResponse:
        self._log.append(Sent("reply", conversation_id, activity_id, body))
        return ResourceResponse(id=f"sent-{len(self._log)}")

    async def send_to_conversation(
        self, conversation_id: str, body: Activity, **_: Any
    ) -> ResourceResponse:
        self._log.append(Sent("send", conversation_id, None, body))
        return ResourceResponse(id=f"sent-{len(self._log)}")


class _Closable:
    def __init__(self, log: Optional[List[Sent]] = None) -> None:
        if log is not None:
            self.conversations = _Conversations(log)

    async def close(self) -> None:
        return None


class FakeChannelFactory(ChannelServiceClientFactoryBase):
    """Records outgoing activities instead of calling the Teams connector."""

    def __init__(self) -> None:
        self.sent: List[Sent] = []

    async def create_connector_client(self, *args: Any, **kwargs: Any) -> Any:
        return _Closable(self.sent)

    async def create_user_token_client(self, *args: Any, **kwargs: Any) -> Any:
        return _Closable()

    def messages(self) -> List[Sent]:
        return [s for s in self.sent if s.activity.type == "message"]


class StubRetriever:
    """One internship chunk, so the orchestrator goes on to call the LLM.

    The query still goes through the real (fake-backend) query embedder, so
    its logging is part of what the log test checks.
    """

    def __init__(self) -> None:
        self.decisions: List[RoutingDecision] = []
        self._embedder = FakeQueryEmbedder()

    async def retrieve(
        self, query: str, decision: RoutingDecision, filters: RetrievalFilters
    ) -> List[RetrievedChunk]:
        self.decisions.append(decision)
        await self._embedder.embed_query(query)
        return [
            RetrievedChunk(
                chunk_id="internship_guidelines.md#0003",
                content=SNIPPET,
                source_file="internship_guidelines.md",
                section="Section 3: Training hours",
                score=0.91,
                language="en",
                domain="internships",
                department="CS",
                academic_year="2024-2025",
                chunk_index=3,
            )
        ]


@dataclass
class Harness:
    app: FastAPI
    runtime: TeamsBotRuntime
    channel: FakeChannelFactory
    llm: FakeLLMClient
    retriever: StubRetriever
    factory_calls: List[int] = field(default_factory=list)
    health: Dict[str, Any] = field(default_factory=dict)

    async def post(
        self, body: Dict[str, Any], token: Optional[str] = None, **headers: str
    ) -> Response:
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        async with AsyncClient(
            transport=ASGITransport(app=self.app), base_url="http://bot"
        ) as client:
            response = await client.post(ROUTE, json=body, headers=headers)
        await self.runtime.drain(timeout=10)
        return response

    def replies(self) -> List[str]:
        return [s.activity.text or "" for s in self.channel.messages()]


@pytest.fixture
def bot_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    values = {
        "TEAMS_BOT_ENABLED": True,
        "BOT_APP_ID": APP_ID,
        "BOT_APP_SECRET": SecretStr(FAKE_SECRET),
        "BOT_TENANT_ID": TENANT_ID,
        "BOT_AUTH_DISABLED": False,
        "TEAMS_SERVICE_HOURS_TEXT": HOURS_TEXT,
        "TEAMS_GUIDELINES_URL": GUIDELINES_URL,
        "TEAMS_MAX_QUESTION_CHARS": 1000,
        "TEAMS_USER_RATE_LIMIT": 5,
        "TEAMS_GLOBAL_RATE_LIMIT": 20,
        "TEAMS_RATE_WINDOW_SECONDS": 60.0,
        "TEAMS_ACK_AFTER_SECONDS": 10.0,
        "TEAMS_ANSWER_TIMEOUT_SECONDS": 10.0,
        "TEAMS_HEALTH_WAIT_SECONDS": 1.0,
    }
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value)
    yield settings


def build_harness(
    app_settings: Settings,
    *,
    llm: Optional[FakeLLMClient] = None,
    health_status: LLMHealthStatus = "ok",
    health_delay: float = 0.0,
) -> Harness:
    app = create_teams_app()
    channel = FakeChannelFactory()
    llm = llm or FakeLLMClient(responses=[ANSWER])
    retriever = StubRetriever()
    harness_state: Dict[str, Any] = {"status": health_status, "calls": 0}
    factory_calls: List[int] = []

    def orchestrator_factory() -> DefaultChatOrchestrator:
        factory_calls.append(1)
        return DefaultChatOrchestrator(
            router=InternshipsOnlyRouter(PassthroughRouter()),
            retriever=retriever,
            prompt_builder=PlaceholderPromptBuilder(),
            llm_client=llm,
            repository=NullChatRepository(),
        )

    async def health() -> LLMHealthStatus:
        harness_state["calls"] += 1
        if health_delay:
            await asyncio.sleep(health_delay)
        status: LLMHealthStatus = harness_state["status"]
        return status

    answers = AnswerService(
        orchestrator_factory=orchestrator_factory,
        health_check=health,
        answer_timeout_seconds=app_settings.TEAMS_ANSWER_TIMEOUT_SECONDS,
        health_wait_seconds=app_settings.TEAMS_HEALTH_WAIT_SECONDS,
    )
    runtime = TeamsBotRuntime.build(
        app_settings, answer_service=answers, channel_client_factory=channel
    )
    app.state.teams_bot_runtime = runtime
    return Harness(
        app=app,
        runtime=runtime,
        channel=channel,
        llm=llm,
        retriever=retriever,
        factory_calls=factory_calls,
        health=harness_state,
    )


def activity(
    text: Optional[str] = QUESTION,
    *,
    kind: str = "message",
    activity_id: str = "act-1",
    conversation: str = "channel",
    mention: bool = False,
    from_id: str = USER_ID,
    from_role: Optional[str] = "user",
    aad: str = "fake-aad-1",
    attachments: Optional[List[Dict[str, Any]]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "type": kind,
        "id": activity_id,
        "channelId": "msteams",
        "serviceUrl": SERVICE_URL,
        "from": {"id": from_id, "name": "Test Student", "aadObjectId": aad},
        "recipient": {"id": BOT_ID, "name": BOT_NAME},
        "timestamp": "2026-12-19T10:00:00Z",
    }
    if from_role:
        body["from"]["role"] = from_role
    if conversation == "channel":
        body["conversation"] = {
            "id": CHANNEL_CONV,
            "conversationType": "channel",
            "isGroup": True,
            "tenantId": TENANT_ID,
        }
        body["channelData"] = {
            "teamsChannelId": "19:fake-channel@thread.tacv2",
            "teamsTeamId": "19:fake-team@thread.tacv2",
            "tenant": {"id": TENANT_ID},
        }
    else:
        body["conversation"] = {
            "id": PERSONAL_CONV,
            "conversationType": "personal",
            "tenantId": TENANT_ID,
        }
        body["channelData"] = {"tenant": {"id": TENANT_ID}}
    if text is not None:
        body["text"] = f"<at>{BOT_NAME}</at> {text}" if mention else text
    if mention:
        body["entities"] = [
            {
                "type": "mention",
                "text": f"<at>{BOT_NAME}</at>",
                "mentioned": {"id": BOT_ID, "name": BOT_NAME},
            }
        ]
    if attachments is not None:
        body["attachments"] = attachments
    if extra:
        body.update(extra)
    return body


def user_messages(llm: FakeLLMClient) -> List[str]:
    return [
        m.content for messages, _, _ in llm.calls for m in messages if m.role == "user"
    ]


# --------------------------------------------------------------------------- #
# 1. Authentication
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "not_bearer",
        "garbage",
        "wrong_key",
        "expired",
        "wrong_audience",
        "unknown_issuer",
        "other_tenant_issuer",
    ],
)
async def test_invalid_tokens_get_401_and_no_work(
    bot_settings: Settings, rsa_keys: Dict[str, Any], case: str
) -> None:
    h = build_harness(bot_settings)
    headers: Dict[str, str] = {}
    token: Optional[str] = None
    if case == "not_bearer":
        headers["Authorization"] = "Basic dXNlcjpwYXNz"
    elif case == "garbage":
        token = "not-a-jwt"
    elif case == "wrong_key":
        token = make_token(rsa_keys, key="other")
    elif case == "expired":
        # Older than the SDK's 300 s clock-skew leeway.
        past = int(time.time()) - 3600
        token = make_token(rsa_keys, iat=past - 60, nbf=past - 60, exp=past)
    elif case == "wrong_audience":
        token = make_token(rsa_keys, aud="00000000-0000-4000-8000-0000000000bb")
    elif case == "unknown_issuer":
        token = make_token(rsa_keys, iss="https://issuer.invalid/")
    elif case == "other_tenant_issuer":
        token = make_token(
            rsa_keys,
            iss="https://login.microsoftonline.com/00000000-0000-4000-8000-0000000000cc/v2.0",
            tid="00000000-0000-4000-8000-0000000000cc",
        )

    response = await h.post(activity(), token, **headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert h.channel.sent == []
    assert h.factory_calls == []
    assert h.llm.calls == []
    assert h.health["calls"] == 0


async def test_service_url_not_matching_the_token_is_rejected(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    body = activity(extra={"serviceUrl": "https://attacker.invalid/"})
    response = await h.post(body, make_token(rsa_keys))
    assert response.status_code == 401
    assert h.channel.sent == [] and h.llm.calls == []


# --------------------------------------------------------------------------- #
# 2 + 7. Answers, threads, mentions, personal chat
# --------------------------------------------------------------------------- #
async def test_channel_question_gets_one_reply_with_citations_in_thread(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    response = await h.post(activity(), make_token(rsa_keys))

    assert response.status_code == 202
    kinds = [s.activity.type for s in h.channel.sent]
    assert kinds == ["typing", "message"]
    [reply] = h.channel.messages()
    assert reply.method == "reply"
    assert reply.conversation_id == CHANNEL_CONV  # same thread
    assert reply.reply_to_id == "act-1"
    assert reply.activity.text_format == "plain"
    text = reply.activity.text or ""
    assert text.startswith(ANSWER)
    assert text.endswith(
        "Sources:\n- internship_guidelines.md, Section 3: Training hours"
    )
    assert SNIPPET not in text
    # Retrieval was pinned to the internships domain.
    assert [d.domain for d in h.retriever.decisions] == ["internships"]


async def test_channel_message_without_mention_is_answered(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    await h.post(activity(mention=False), make_token(rsa_keys))
    assert len(h.channel.messages()) == 1
    assert QUESTION in user_messages(h.llm)[-1]


async def test_bot_mention_is_stripped_before_the_chat_service(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    await h.post(activity(mention=True), make_token(rsa_keys))
    assert len(h.channel.messages()) == 1
    sent_to_llm = user_messages(h.llm)[-1]
    assert QUESTION in sent_to_llm
    assert "<at>" not in sent_to_llm and BOT_NAME not in sent_to_llm


async def test_personal_chat_gets_a_reply(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    await h.post(activity(conversation="personal"), make_token(rsa_keys))
    [reply] = h.channel.messages()
    assert reply.conversation_id == PERSONAL_CONV
    assert (reply.activity.text or "").startswith(ANSWER)


async def test_slow_answer_sends_a_quick_note_then_one_answer(
    bot_settings: Settings, rsa_keys: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TEAMS_ACK_AFTER_SECONDS", 0.05)
    h = build_harness(bot_settings, llm=FakeLLMClient([ANSWER], token_delay=0.05))
    await h.post(activity(), make_token(rsa_keys))
    texts = h.replies()
    assert len(texts) == 2
    assert texts[0].startswith("Looking that up")
    assert texts[1].startswith(ANSWER)


async def test_arabic_question_gets_arabic_fixed_text(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    await h.post(activity("كم عدد ساعات التدريب الصيفي؟"), make_token(rsa_keys))
    [reply] = h.replies()
    assert "المصادر:" in reply


# --------------------------------------------------------------------------- #
# 3 + 4. Empty, attachment-only, too long
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "body",
    [
        activity(""),
        activity(
            None,
            attachments=[
                {"contentType": "image/png", "contentUrl": "https://x.invalid/a.png"}
            ],
        ),
        activity("", mention=True),
        activity("   "),
    ],
    ids=["empty", "attachment_only", "mention_only", "whitespace"],
)
async def test_empty_messages_get_help_and_no_llm_call(
    bot_settings: Settings, rsa_keys: Dict[str, Any], body: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    response = await h.post(body, make_token(rsa_keys))
    assert response.status_code == 202
    [reply] = h.replies()
    assert reply.startswith("Hi! Ask me a question about internships")
    assert h.llm.calls == [] and h.factory_calls == [] and h.health["calls"] == 0


async def test_over_1000_chars_gets_shorten_reply_and_no_llm_call(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    await h.post(activity("a" * 1001), make_token(rsa_keys))
    [reply] = h.replies()
    assert "too long" in reply and "1,000" in reply
    assert h.llm.calls == [] and h.factory_calls == []


async def test_exactly_1000_chars_is_answered(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    await h.post(activity("a" * 1000), make_token(rsa_keys))
    assert len(h.llm.calls) == 1


# --------------------------------------------------------------------------- #
# 5 + 6. Fallback
# --------------------------------------------------------------------------- #
def assert_fallback(text: str) -> None:
    assert text.startswith("Sorry, the assistant cannot answer right now.")
    assert HOURS_TEXT in text
    assert GUIDELINES_URL in text
    assert "colab" not in text.lower() and RAW_ERROR not in text
    assert "Exception" not in text and "Error" not in text
    # The guidelines link is the only URL.
    assert text.count("http") == 1


@pytest.mark.parametrize(
    "llm",
    [
        FakeLLMClient([ANSWER], error=LLMTimeoutError(RAW_ERROR)),
        FakeLLMClient([ANSWER], error=LLMError(RAW_ERROR)),
        FakeLLMClient([ANSWER], error=LLMError(RAW_ERROR), error_after_tokens=2),
    ],
    ids=["llm_timeout", "llm_error", "error_mid_stream"],
)
async def test_llm_timeout_or_error_sends_fallback(
    bot_settings: Settings, rsa_keys: Dict[str, Any], llm: FakeLLMClient
) -> None:
    h = build_harness(bot_settings, llm=llm)
    await h.post(activity(), make_token(rsa_keys))
    [reply] = h.replies()
    assert_fallback(reply)


async def test_answer_slower_than_timeout_sends_fallback(
    bot_settings: Settings, rsa_keys: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TEAMS_ANSWER_TIMEOUT_SECONDS", 0.2)
    h = build_harness(bot_settings, llm=FakeLLMClient([ANSWER], token_delay=1.0))
    await h.post(activity(), make_token(rsa_keys))
    [reply] = h.replies()
    assert_fallback(reply)


@pytest.mark.parametrize("status", ["down", "unauthorized"])
async def test_llm_health_not_ok_sends_fallback_without_llm_call(
    bot_settings: Settings, rsa_keys: Dict[str, Any], status: LLMHealthStatus
) -> None:
    h = build_harness(bot_settings, health_status=status)
    await h.post(activity(), make_token(rsa_keys))
    [reply] = h.replies()
    assert_fallback(reply)
    assert h.llm.calls == [] and h.factory_calls == []


async def test_slow_health_check_does_not_block_the_answer(
    bot_settings: Settings, rsa_keys: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TEAMS_HEALTH_WAIT_SECONDS", 0.05)
    h = build_harness(bot_settings, health_status="down", health_delay=1.0)
    await h.post(activity(), make_token(rsa_keys))
    [reply] = h.replies()
    assert reply.startswith(ANSWER)


async def test_fallback_without_guidelines_url_has_no_link(
    bot_settings: Settings, rsa_keys: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TEAMS_GUIDELINES_URL", "")
    h = build_harness(bot_settings, health_status="down")
    await h.post(activity(), make_token(rsa_keys))
    [reply] = h.replies()
    assert HOURS_TEXT in reply and "http" not in reply


async def test_sdk_turn_error_never_reaches_the_user(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(RAW_ERROR)

    h.runtime.bot.respond = boom  # type: ignore[method-assign]
    response = await h.post(activity(), make_token(rsa_keys))
    assert response.status_code == 202
    assert h.channel.messages() == []  # SDK default would send the text


# --------------------------------------------------------------------------- #
# 8. Ignored activities
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "body",
    [
        activity(from_id=BOT_ID, from_role="bot"),
        activity(from_id=BOT_ID, from_role=None),
        activity(from_id="28:00000000-0000-4000-8000-0000000000dd", from_role="bot"),
        activity(from_id="28:00000000-0000-4000-8000-0000000000dd", from_role=None),
        activity(
            kind="messageUpdate", extra={"channelData": {"eventType": "editMessage"}}
        ),
        activity(
            kind="messageUpdate",
            extra={"channelData": {"eventType": "undeleteMessage"}},
        ),
        activity(
            kind="messageDelete",
            extra={"channelData": {"eventType": "softDeleteMessage"}},
        ),
        activity(
            None, kind="messageReaction", extra={"reactionsAdded": [{"type": "like"}]}
        ),
        activity(
            None, kind="conversationUpdate", extra={"membersAdded": [{"id": BOT_ID}]}
        ),
        activity(None, kind="installationUpdate", extra={"action": "add"}),
        activity(
            None, kind="event", extra={"name": "application/vnd.microsoft.meetingStart"}
        ),
        activity(None, kind="invoke", extra={"name": "adaptiveCard/action"}),
        activity(None, kind="typing"),
    ],
    ids=[
        "self",
        "self_no_role",
        "other_bot",
        "other_bot_no_role",
        "edit",
        "undelete",
        "delete",
        "reaction",
        "conversation_update",
        "installation_update",
        "event",
        "invoke",
        "typing",
    ],
)
async def test_ignored_activities_get_no_reply(
    bot_settings: Settings, rsa_keys: Dict[str, Any], body: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    response = await h.post(body, make_token(rsa_keys))
    assert response.status_code == 202
    assert h.channel.sent == []
    assert h.llm.calls == [] and h.factory_calls == []


# --------------------------------------------------------------------------- #
# 9 + 10. Rate limits and duplicates
# --------------------------------------------------------------------------- #
async def test_per_user_rate_limit(
    bot_settings: Settings, rsa_keys: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TEAMS_USER_RATE_LIMIT", 2)
    h = build_harness(bot_settings)
    token = make_token(rsa_keys)
    for n in range(3):
        await h.post(activity(activity_id=f"act-{n}"), token)
    texts = h.replies()
    assert len(texts) == 3
    assert texts[2] == "Please wait a moment before asking another question."
    assert len(h.llm.calls) == 2
    # Another user is not affected.
    await h.post(
        activity(activity_id="act-x", from_id="29:fake-user-2", aad="fake-aad-2"), token
    )
    assert len(h.llm.calls) == 3


async def test_global_rate_limit(
    bot_settings: Settings, rsa_keys: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TEAMS_GLOBAL_RATE_LIMIT", 2)
    h = build_harness(bot_settings)
    token = make_token(rsa_keys)
    for n in range(3):
        await h.post(
            activity(activity_id=f"act-{n}", from_id=f"29:user-{n}", aad=f"aad-{n}"),
            token,
        )
    texts = h.replies()
    assert texts[2] == "Please wait a moment before asking another question."
    assert len(h.llm.calls) == 2


async def test_duplicate_activity_is_answered_once(
    bot_settings: Settings, rsa_keys: Dict[str, Any]
) -> None:
    h = build_harness(bot_settings)
    token = make_token(rsa_keys)
    first = await h.post(activity(activity_id="act-dup"), token)
    second = await h.post(activity(activity_id="act-dup"), token)
    assert first.status_code == second.status_code == 202
    assert len(h.channel.messages()) == 1
    assert len(h.llm.calls) == 1


# --------------------------------------------------------------------------- #
# 11. Off switch
# --------------------------------------------------------------------------- #
async def test_disabled_bot_returns_fixed_response_and_does_nothing(
    bot_settings: Settings, rsa_keys: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TEAMS_BOT_ENABLED", False)
    # No runtime is built while disabled...
    app = create_teams_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://bot"
    ) as c:
        response = await c.post(ROUTE, json=activity())
    assert response.status_code == 200
    assert response.json() == {"status": "disabled"}
    assert getattr(app.state, "teams_bot_runtime", None) is None
    # ...and an existing one is not used.
    h = build_harness(bot_settings)
    response = await h.post(activity(), make_token(rsa_keys))
    assert response.json() == {"status": "disabled"}
    assert h.channel.sent == [] and h.llm.calls == [] and h.health["calls"] == 0


# --------------------------------------------------------------------------- #
# 12. Startup guards
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_bot_auth_disabled_rejected_outside_development(
    environment: Literal["staging", "production"],
) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Settings(ENVIRONMENT=environment, BOT_AUTH_DISABLED=True)  # type: ignore[call-arg]
    assert "BOT_AUTH_DISABLED=true is forbidden" in str(excinfo.value)


async def test_bot_auth_disabled_allowed_in_development() -> None:
    s = Settings(ENVIRONMENT="development", BOT_AUTH_DISABLED=True, TEAMS_BOT_ENABLED=True)  # type: ignore[call-arg]
    assert s.BOT_AUTH_DISABLED is True


async def test_runtime_refuses_auth_disabled_outside_development(
    bot_settings: Settings,
) -> None:
    unsafe = bot_settings.model_copy(
        update={"ENVIRONMENT": "staging", "BOT_AUTH_DISABLED": True}
    )
    with pytest.raises(RuntimeError):
        TeamsBotRuntime.build(unsafe, answer_service=None)  # type: ignore[arg-type]


def _start_bot_app(extra_env: Dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("BOT_", "TEAMS_BOT"))
    }
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", "import app.teams_main"],
        cwd=str(Path(__file__).resolve().parents[3]),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_bot_app_startup_fails_with_auth_disabled(environment: str) -> None:
    result = _start_bot_app(
        {"ENVIRONMENT": environment, "BOT_AUTH_DISABLED": "true", "DEBUG": "False"}
    )
    assert result.returncode != 0
    assert "BOT_AUTH_DISABLED=true is forbidden" in result.stderr


async def test_bot_app_startup_fails_without_credentials_and_hides_values() -> None:
    result = _start_bot_app(
        {
            "TEAMS_BOT_ENABLED": "true",
            "BOT_APP_ID": APP_ID,
            "ENVIRONMENT": "development",
        }
    )
    assert result.returncode != 0
    assert "TEAMS_BOT_ENABLED=true needs BOT_APP_SECRET, BOT_TENANT_ID" in result.stderr
    assert APP_ID not in result.stderr + result.stdout


async def test_missing_secret_message_hides_values() -> None:
    with pytest.raises(ValidationError) as excinfo:
        Settings(TEAMS_BOT_ENABLED=True, BOT_APP_ID=APP_ID, BOT_TENANT_ID=TENANT_ID)  # type: ignore[call-arg]
    message = str(excinfo.value)
    assert "needs BOT_APP_SECRET" in message
    assert APP_ID not in message and TENANT_ID not in message


# --------------------------------------------------------------------------- #
# 13. Public surface
# --------------------------------------------------------------------------- #
def _route_paths(app: FastAPI) -> set[str]:
    # FastAPI 0.165 keeps included routers nested; the schema lists them all.
    return set(app.openapi()["paths"])


async def test_bot_app_exposes_only_the_teams_route() -> None:
    bot_app = create_teams_app()
    assert _route_paths(bot_app) == {ROUTE}
    main_paths = _route_paths(create_app()) | {"/docs", "/openapi.json", "/redoc"}
    student_paths = [p for p in main_paths if p != ROUTE]
    assert any("transcript" in p for p in student_paths)
    assert any("degree-audit" in p for p in student_paths)
    assert any("dashboard" in p for p in student_paths)
    assert any("advising" in p for p in student_paths)
    async with AsyncClient(
        transport=ASGITransport(app=bot_app), base_url="http://bot"
    ) as c:
        for path in sorted(student_paths):
            concrete = path.replace("{", "").replace("}", "")
            for method in ("GET", "POST"):
                response = await c.request(method, concrete)
                assert response.status_code == 404, (method, path)


_STUDENT_MODULE_WORDS = (
    "transcript",
    "dashboard",
    "degree_audit",
    "advising",
    "student",
    "eligible",
    "auth",
)


async def test_bot_code_never_imports_student_data_modules() -> None:
    backend = Path(__file__).resolve().parents[3]
    files = list((backend / "app/services/teams_bot").glob("*.py")) + [
        backend / "app/api/v1/teams.py",
        backend / "app/teams_main.py",
    ]
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: List[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if not name.startswith("app."):
                    continue
                assert not any(w in name for w in _STUDENT_MODULE_WORDS), (
                    path.name,
                    name,
                )


# --------------------------------------------------------------------------- #
# 14. Logs
# --------------------------------------------------------------------------- #
async def test_debug_logs_hold_no_text_ids_tokens_or_secrets(
    bot_settings: Settings, rsa_keys: Dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    secret_question = (
        "Is student 990000051 allowed a 300 hour internship at Zebra Corp?"
    )
    token = make_token(rsa_keys)
    h = build_harness(bot_settings)
    await h.post(activity(secret_question, activity_id="log-1"), token)
    h_fail = build_harness(
        bot_settings, llm=FakeLLMClient([ANSWER], error=LLMError(RAW_ERROR))
    )
    await h_fail.post(
        activity(secret_question, activity_id="log-2", mention=True), token
    )
    await h.post(activity(secret_question, activity_id="log-3"), "x" + token)
    await h.post(activity("b" * 1500, activity_id="log-4"), token)

    assert len(h.replies()) == 2 and len(h_fail.replies()) == 1
    logged = caplog.text
    assert "teams reply sent" in logged  # the bot does log, just not content
    for leaked in (
        secret_question,
        "990000051",
        "Zebra Corp",
        token,
        token.split(".")[2],
        FAKE_SECRET,
        RAW_ERROR,
        "b" * 50,
        USER_ID,
        "fake-aad-1",
    ):
        assert leaked not in logged, leaked


# --------------------------------------------------------------------------- #
# 15. Nothing stored
# --------------------------------------------------------------------------- #
@pytest.fixture
async def pool() -> Any:
    """Migrated test database; chat tables are only counted, never cleared."""
    from app.ingestion.store import create_pool, migrate_database

    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    p = await create_pool(settings.DATABASE_URL)
    try:
        yield p
    finally:
        await p.close()


async def test_nothing_written_to_chat_tables(
    bot_settings: Settings,
    rsa_keys: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    pool: Any,
) -> None:
    """Production wiring (``TeamsBotRuntime.for_app``) against the real database."""
    monkeypatch.setattr(settings, "ROUTER_MODE", "passthrough")
    retriever = StubRetriever()
    monkeypatch.setattr(
        runtime_module, "get_context_retriever", lambda request, reranker: retriever
    )

    async def counts() -> tuple[int, int]:
        sessions = await pool.fetchval("SELECT count(*) FROM chat_sessions")
        messages = await pool.fetchval("SELECT count(*) FROM chat_messages")
        return int(sessions), int(messages)

    class _SpyPool:
        """Real pool that records every call the bot makes on it."""

        def __init__(self, inner: Any) -> None:
            self.calls: List[str] = []
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            self.calls.append(name)
            return getattr(self._inner, name)

    spy = _SpyPool(pool)
    app = create_teams_app()
    app.state.db_pool = spy
    app.state.llm_client = FakeLLMClient([ANSWER])
    channel = FakeChannelFactory()
    real = TeamsBotRuntime.for_app(app, settings)
    runtime = TeamsBotRuntime.build(
        settings, answer_service=real.bot._answers, channel_client_factory=channel
    )
    app.state.teams_bot_runtime = runtime

    before = await counts()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://bot"
    ) as c:
        response = await c.post(
            ROUTE,
            json=activity(),
            headers={"Authorization": f"Bearer {make_token(rsa_keys)}"},
        )
    await runtime.drain(timeout=10)

    assert response.status_code == 202
    [reply] = [s.activity.text or "" for s in channel.messages()]
    assert reply.startswith(ANSWER)
    assert await counts() == before
    # Not even an attempt: a failed insert would be logged and swallowed.
    assert spy.calls == []


# --------------------------------------------------------------------------- #
# Unit checks for the building blocks
# --------------------------------------------------------------------------- #
async def test_null_repository_keeps_nothing() -> None:
    repo = NullChatRepository()
    session = await repo.create_session(domain="internships")
    record = await repo.add_message(
        session.id, "assistant", "secret text", citations=[{"x": 1}]
    )
    assert record.content == "" and record.citations == []
    assert await repo.get_session(session.id) is None
    assert await repo.load_history(session.id) == []


async def test_sliding_window_limiter() -> None:
    now = [0.0]
    limiter = SlidingWindowLimiter(
        per_user=2, global_limit=3, window_seconds=60, clock=lambda: now[0]
    )
    assert [limiter.check("a") for _ in range(3)] == ["ok", "ok", "user_limited"]
    assert limiter.check("b") == "ok"
    assert limiter.check("c") == "global_limited"
    now[0] = 61.0
    assert limiter.check("a") == "ok"


async def test_dedup_forgets_after_ttl() -> None:
    now = [0.0]
    dedup = ActivityDedup(ttl_seconds=10, clock=lambda: now[0])
    assert dedup.first_time("x") is True
    assert dedup.first_time("x") is False
    now[0] = 11.0
    assert dedup.first_time("x") is True


async def test_mask_ids_and_format_answer() -> None:
    assert mask_ids("id 990000051 and 1234567890") == "id ******051 and 1234567890"
    cite = Citation(
        index=1,
        chunk_id="c",
        source_file="guide.md",
        section="Rules",
        page_numbers=None,
        snippet="long snippet",
        score=0.9,
        language="en",
    )
    assert (
        format_answer("Answer.", [cite, cite])
        == "Answer.\n\nSources:\n- guide.md, Rules"
    )
    assert format_answer("Not found in the official documents.", []) == (
        "Not found in the official documents."
    )


async def test_question_text_keeps_other_mentions() -> None:
    body = activity("ask <at>Dr Sara</at> too", mention=True)
    body["entities"].append(
        {
            "type": "mention",
            "text": "<at>Dr Sara</at>",
            "mentioned": {"id": "29:sara", "name": "Dr Sara"},
        }
    )
    incoming = Activity.model_validate(body)
    assert question_text(incoming) == "ask Dr Sara too"
    assert incoming.text == f"<at>{BOT_NAME}</at> ask <at>Dr Sara</at> too"  # unchanged
