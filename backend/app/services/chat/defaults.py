"""Default implementations and FastAPI dependency factories for chat components.

* ``PassthroughRouter`` -> Replaced by Task 3.4 (intent & domain router).
* ``DefaultContextRetriever`` -> Wraps :class:`RetrievalService` (Task 3.7).
* ``PlaceholderPromptBuilder`` -> Dispatches ``advising`` (Task 3.2) and
  ``internships`` (Task 3.3) turns to their dedicated prompt builders, falling
  back to the general placeholder prompt for unrouted turns.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from typing import Any, AsyncIterator, List, Optional, Sequence
from weakref import WeakSet

from fastapi import Depends, Request
from pgvector.asyncpg import register_vector

from app.core.config import Settings, settings
from app.core.errors import AppError
from app.db.chat_repository import AsyncpgChatRepository
from app.db.session import DB_UNAVAILABLE_ERRORS, get_pool
from app.llm.base import ChatMessage, LLMClient
from app.llm.factory import get_llm_client
from app.prompts.advising import (
    ADVISING_PROMPT_VERSION,
    AdvisingPromptBuilder,
)
from app.prompts.chat_placeholder import (
    PLACEHOLDER_PROMPT_VERSION,
    build_placeholder_system_prompt,
)
from app.prompts.internships import (
    INTERNSHIPS_PROMPT_VERSION,
    InternshipsPromptBuilder,
)
from app.schemas.chat import ChatDomain
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import (
    ChatOrchestrator,
    ChatRepository,
    ContextRetriever,
    IntentRouter,
    PromptBuilder,
    PromptBundle,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.embedding_client import EmbedderNotReadyError, get_embedder
from app.services.retrieval import (
    RetrievedChunk,
    RetrievalService,
    RetrievalValidationError,
    build_retrieval_service,
)
from app.services.router.llm_router import LLMIntentRouter
from app.services.router.types import RouteAction

logger = logging.getLogger("smartcampus.chat")


class RetrievalError(AppError):
    """Raised when context retrieval or query embedding fails during a chat turn."""

    status_code = 503
    code = "retrieval_error"
    message = "Failed to retrieve knowledge context."


class SessionNotFoundError(AppError):
    """Raised when a client supplies a ``session_id`` that does not exist."""

    status_code = 404
    code = "session_not_found"
    message = "The requested chat session was not found."


class PassthroughRouter:
    """Default router that trusts ``hint_domain`` and never guesses intent.

    Active when ``ROUTER_MODE == 'passthrough'``.
    """

    async def route(
        self,
        message: str,
        hint_domain: Optional[ChatDomain],
        history: Sequence[ChatMessage],
    ) -> RoutingDecision:
        """Pass ``hint_domain`` through with intent ``'unrouted'`` and action ``retrieve``."""
        _ = (message, history)
        return RoutingDecision(
            domain=hint_domain,
            intent="unrouted",
            confidence=1.0 if hint_domain is not None else 0.0,
            action=RouteAction.RETRIEVE,
            method="hint" if hint_domain is not None else "fallback",
            reason="passthrough",
        )


class DefaultContextRetriever:
    """Default :class:`ContextRetriever` adapter around :class:`RetrievalService`."""

    def __init__(
        self,
        service: RetrievalService,
        app_settings: Settings = settings,
    ) -> None:
        self._service = service
        self._settings = app_settings

    async def retrieve(
        self,
        query: str,
        decision: RoutingDecision,
        filters: RetrievalFilters,
    ) -> List[RetrievedChunk]:
        """Search ``campus_knowledge`` with ``CHAT_CONTEXT_CHUNKS`` top-k."""
        max_query_chars = self._settings.RETRIEVAL_MAX_QUERY_CHARS
        bounded_query = query.strip()[:max_query_chars]
        top_k = min(
            self._settings.CHAT_CONTEXT_CHUNKS,
            self._settings.RETRIEVAL_MAX_TOP_K,
        )
        try:
            return await self._service.search(
                bounded_query,
                domain=decision.domain,
                department=filters.department,
                academic_year=filters.academic_year,
                top_k=top_k,
            )
        except AppError:
            raise
        except (RetrievalValidationError, RuntimeError, ValueError) as exc:
            logger.exception("Retrieval failed during chat turn")
            raise RetrievalError() from exc
        except DB_UNAVAILABLE_ERRORS as exc:
            logger.exception("Database unavailable during chat retrieval")
            raise RetrievalError() from exc


class PlaceholderPromptBuilder:
    """Default :class:`PromptBuilder` dispatching advising and internships turns.

    Routes ``decision.domain == 'advising'`` to :class:`AdvisingPromptBuilder`
    (Task 3.2), ``decision.domain == 'internships'`` to
    :class:`InternshipsPromptBuilder` (Task 3.3), and unrouted/general turns to
    the placeholder system prompt.
    """

    def __init__(self, prompt_version: Optional[str] = None) -> None:
        self._version_override = prompt_version
        self.prompt_version = prompt_version or PLACEHOLDER_PROMPT_VERSION
        self._advising_builder = AdvisingPromptBuilder(
            prompt_version=prompt_version or ADVISING_PROMPT_VERSION
        )
        self._internships_builder = InternshipsPromptBuilder(
            prompt_version=prompt_version or INTERNSHIPS_PROMPT_VERSION
        )

    def build(
        self,
        decision: RoutingDecision,
        history: Sequence[ChatMessage],
        chunks: Sequence[RetrievedChunk],
        message: str,
    ) -> PromptBundle:
        """Build a ``PromptBundle`` using the domain-specific prompt builder."""
        if decision.domain == "advising":
            return self._advising_builder.build(decision, history, chunks, message)
        if decision.domain == "internships":
            return self._internships_builder.build(decision, history, chunks, message)

        system_prompt = build_placeholder_system_prompt(chunks)
        messages: List[ChatMessage] = [
            ChatMessage(role=turn.role, content=turn.content)
            for turn in history
            if turn.role in ("user", "assistant") and turn.content.strip()
        ]
        messages.append(ChatMessage(role="user", content=message))
        return PromptBundle(
            system=system_prompt,
            messages=messages,
            prompt_version=self._version_override or PLACEHOLDER_PROMPT_VERSION,
        )


def get_chat_repository(request: Request) -> ChatRepository:
    """FastAPI dependency returning an :class:`AsyncpgChatRepository`."""
    return AsyncpgChatRepository(get_pool(request))


def get_intent_router(request: Request = None) -> IntentRouter:  # type: ignore[assignment]
    """FastAPI dependency returning :class:`LLMIntentRouter` or :class:`PassthroughRouter` by ``ROUTER_MODE``."""
    if settings.ROUTER_MODE == "llm" and request is not None:
        llm_client = get_llm_client(request)
        return LLMIntentRouter(llm_client=llm_client, app_settings=settings)
    return PassthroughRouter()


class _VectorReadyPool:
    """Adapter ensuring ``register_vector`` is applied on connections from ``db_pool``."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._registered: WeakSet[Any] = WeakSet()

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[Any]:
        async with self._pool.acquire() as conn:
            if conn not in self._registered:
                await register_vector(conn)
                try:
                    self._registered.add(conn)
                except TypeError:
                    pass
            yield conn


def get_context_retriever(request: Request) -> ContextRetriever:
    """FastAPI dependency returning the active :class:`ContextRetriever`.

    Raises :class:`EmbedderNotReadyError` (503, shared error envelope) while
    the embedding model is still warming up, before the chat route persists
    anything or opens the SSE stream. It never starts a model load.
    """
    embedder = getattr(request.app.state, "embedder", None) or get_embedder()
    if embedder.status != "ready":
        raise EmbedderNotReadyError()
    pool = _VectorReadyPool(get_pool(request))
    service = build_retrieval_service(pool, embedder=embedder)
    return DefaultContextRetriever(service=service, app_settings=settings)


def get_prompt_builder() -> PromptBuilder:
    """FastAPI dependency returning the active :class:`PromptBuilder`."""
    return PlaceholderPromptBuilder()


def get_chat_orchestrator(
    router: IntentRouter = Depends(get_intent_router),
    retriever: ContextRetriever = Depends(get_context_retriever),
    prompt_builder: PromptBuilder = Depends(get_prompt_builder),
    llm_client: LLMClient = Depends(get_llm_client),
    repository: ChatRepository = Depends(get_chat_repository),
) -> ChatOrchestrator:
    """FastAPI dependency assembling the :class:`DefaultChatOrchestrator`."""
    return DefaultChatOrchestrator(
        router=router,
        retriever=retriever,
        prompt_builder=prompt_builder,
        llm_client=llm_client,
        repository=repository,
    )
