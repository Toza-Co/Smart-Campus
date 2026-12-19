"""Run one Teams question through the existing chat orchestrator, storing nothing.

The bot reuses :class:`~app.services.chat.orchestrator.DefaultChatOrchestrator`
as is: the same router, retrieval, prompts (and so the Task 3.9 language
rules) and LLM client as ``POST /api/v1/chat``. Two small adapters make it fit:

* :class:`InternshipsOnlyRouter` pins every retrieval to the ``internships``
  domain, while the router's fixed replies (clarify, out of scope, greeting,
  not supported yet) pass through unchanged.
* :class:`NullChatRepository` satisfies the repository protocol without
  writing anything, so no session, message text or history is stored.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    List,
    Literal,
    Optional,
    Sequence,
    Union,
)
from uuid import UUID, uuid4

from app.llm.base import ChatMessage
from app.llm.health import LLMHealthStatus
from app.schemas.chat import ChatDomain, Citation
from app.services.chat.events import (
    ChatEvent,
    CitationsEvent,
    DoneEvent,
    ErrorEvent,
    TokenEvent,
)
from app.services.chat.protocols import (
    ChatOrchestrator,
    ChatTurnInput,
    IntentRouter,
    MessageRecord,
    MessageRole,
    SessionRecord,
)
from app.services.router.types import RouteAction, RoutingDecision

logger = logging.getLogger("smartcampus.teams.answer")

BOT_DOMAIN: ChatDomain = "internships"


class InternshipsOnlyRouter:
    """Wraps the configured router and forces retrieval to ``internships``."""

    def __init__(self, inner: IntentRouter) -> None:
        self._inner = inner

    async def route(
        self,
        message: str,
        hint_domain: Optional[ChatDomain],
        history: Sequence[ChatMessage],
    ) -> RoutingDecision:
        _ = hint_domain
        decision = await self._inner.route(message, BOT_DOMAIN, history)
        if decision.action == RouteAction.RETRIEVE and decision.domain != BOT_DOMAIN:
            return decision.model_copy(update={"domain": BOT_DOMAIN})
        return decision


class NullChatRepository:
    """A :class:`ChatRepository` that keeps nothing (Teams bot privacy rule).

    Records are built in memory so the orchestrator can finish its turn; they
    are dropped as soon as the turn ends.
    """

    async def create_session(
        self,
        domain: Optional[ChatDomain] = None,
        user_id: Optional[UUID] = None,
    ) -> SessionRecord:
        now = datetime.now(timezone.utc)
        return SessionRecord(
            id=uuid4(),
            user_id=user_id or uuid4(),
            domain=domain or BOT_DOMAIN,
            created_at=now,
            last_message_at=now,
        )

    async def get_session(self, session_id: UUID) -> Optional[SessionRecord]:
        _ = session_id
        return None

    async def add_message(
        self,
        session_id: UUID,
        role: MessageRole,
        content: str,
        *,
        citations: Optional[Sequence[Union[Citation, Dict[str, Any]]]] = None,
        prompt_version: Optional[str] = None,
        token_count: Optional[int] = None,
        latency_ms: Optional[int] = None,
    ) -> MessageRecord:
        _ = (content, citations)
        return MessageRecord(
            id=uuid4(),
            session_id=session_id,
            role=role,
            content="",
            citations=[],
            prompt_version=prompt_version,
            token_count=token_count,
            latency_ms=latency_ms,
            created_at=datetime.now(timezone.utc),
        )

    async def load_history(
        self,
        session_id: UUID,
        *,
        max_turns: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> List[ChatMessage]:
        _ = (session_id, max_turns, max_chars)
        return []

    async def touch_session(self, session_id: UUID) -> None:
        _ = session_id


AnswerOutcome = Literal[
    "answered", "llm_down", "llm_error", "timeout", "not_ready", "error"
]


@dataclass(frozen=True)
class AnswerResult:
    """What one question produced. ``text`` is empty unless ``answered``."""

    outcome: AnswerOutcome
    text: str = ""
    citations: List[Citation] = field(default_factory=list)
    error_code: Optional[str] = None


OrchestratorFactory = Callable[[], ChatOrchestrator]
HealthCheck = Callable[[], Awaitable[LLMHealthStatus]]


async def _collect(events: AsyncIterator[ChatEvent]) -> AnswerResult:
    parts: List[str] = []
    citations: List[Citation] = []
    async for event in events:
        if isinstance(event, TokenEvent):
            parts.append(event.text)
        elif isinstance(event, CitationsEvent):
            citations = list(event.citations)
        elif isinstance(event, ErrorEvent):
            # Partial text is dropped: the user gets the fixed fallback instead.
            return AnswerResult(outcome="llm_error", error_code=event.code)
        elif isinstance(event, DoneEvent):
            break
    text = "".join(parts).strip()
    if not text:
        return AnswerResult(outcome="llm_error", error_code="empty_answer")
    return AnswerResult(outcome="answered", text=text, citations=citations)


class AnswerService:
    """Health check, then one orchestrator turn under a hard timeout."""

    def __init__(
        self,
        *,
        orchestrator_factory: OrchestratorFactory,
        health_check: HealthCheck,
        answer_timeout_seconds: float,
        health_wait_seconds: float,
    ) -> None:
        self._orchestrator_factory = orchestrator_factory
        self._health_check = health_check
        self._timeout = answer_timeout_seconds
        self._health_wait = health_wait_seconds

    async def _llm_is_down(self) -> bool:
        """Down or rejecting the key: answer with the fallback at once.

        A check slower than ``health_wait_seconds`` (or one that fails) is
        treated as unknown and the question goes ahead under its own timeout.
        """
        try:
            status = await asyncio.wait_for(self._health_check(), self._health_wait)
        except asyncio.TimeoutError:
            return False
        except Exception as exc:  # noqa: BLE001 - only the type is logged
            logger.warning("teams llm health check failed: %s", type(exc).__name__)
            return False
        return status in ("down", "unauthorized")

    async def answer(self, question: str) -> AnswerResult:
        """Answer ``question``; never raises, never returns exception text."""
        if await self._llm_is_down():
            return AnswerResult(outcome="llm_down")
        try:
            orchestrator = self._orchestrator_factory()
        except Exception as exc:  # noqa: BLE001 - e.g. embedder still warming up
            code = getattr(exc, "code", None) or type(exc).__name__
            return AnswerResult(outcome="not_ready", error_code=str(code))

        turn = ChatTurnInput(
            session_id=uuid4(),
            user_message_id=uuid4(),
            message=question,
            hint_domain=BOT_DOMAIN,
        )
        events = orchestrator.run(turn)
        started = time.perf_counter()
        try:
            return await asyncio.wait_for(_collect(events), self._timeout)
        except asyncio.TimeoutError:
            return AnswerResult(outcome="timeout", error_code="answer_timeout")
        except Exception as exc:  # noqa: BLE001 - only the type is logged
            return AnswerResult(outcome="error", error_code=type(exc).__name__)
        finally:
            aclose = getattr(events, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except Exception:  # noqa: BLE001
                    pass
            logger.debug(
                "teams answer finished in %d ms",
                int((time.perf_counter() - started) * 1000),
            )
