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
    fallback_not_found_message,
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
    ContextRetrievalOutcome,
    ContextRetriever,
    IntentRouter,
    PromptBuilder,
    PromptBundle,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.language import resolve_reply_language
from app.services.embedding_client import EmbedderNotReadyError, get_embedder
from app.services.reranker import (
    NoOpReranker,
    Reranker,
    RerankerError,
    RerankerNotReadyError,
    RerankResult,
    build_reranker,
    get_reranker,
)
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
    """Default :class:`ContextRetriever` composing :class:`RetrievalService` and :class:`Reranker`.

    Flow (Task 3.8):
    Re-ranking is off by default (``RERANKER_ENABLED=false``): on CPU it cost
    40-55 s per question (see ``docs/reranker_evaluation.md``). Whether
    re-ranking runs follows the re-ranker actually in use: :class:`NoOpReranker`
    means the dense path, any other re-ranker means the re-ranked path.

    1. When re-ranking is active, retrieve up to
       ``RETRIEVAL_TOP_K`` (~20) candidate chunks from :class:`RetrievalService`
       with all domain/department/academic_year filters preserved.
    2. Re-rank the candidates with the configured :class:`Reranker` (default
       :class:`BGEReranker` using ``BAAI/bge-reranker-v2-m3``), select the top
       ``RERANKER_TOP_K`` (5) chunks, and apply ``RERANKER_THRESHOLD``.
    3. If no candidates meet the threshold (or retrieval is empty), record an
       explicit ``status="not_found"`` :class:`ContextRetrievalOutcome` and
       return ``[]`` so the orchestrator emits the explicit not-found response
       without calling the generation LLM.
    4. When re-ranking is off (:class:`NoOpReranker`), use the dense path:
       retrieve ``CHAT_CONTEXT_CHUNKS`` chunks in vector order, filtered by the
       dense cosine floor ``RETRIEVAL_DENSE_MIN_SCORE`` (default ``None``: no
       floor). ``RERANKER_THRESHOLD`` (a cross-encoder logit) is never applied
       to dense scores. Zero chunks still yields an explicit ``not_found``.
    5. Model loading or inference errors (:class:`RerankerError`) raise
       :class:`RetrievalError` (503 ``retrieval_error``) and are never silently
       treated as ``not_found``.
    """

    def __init__(
        self,
        service: RetrievalService,
        app_settings: Settings = settings,
        *,
        reranker: Optional[Reranker] = None,
    ) -> None:
        self._service = service
        self._settings = app_settings
        self._reranker: Optional[Reranker] = reranker
        self._last_outcome: Optional[ContextRetrievalOutcome] = None
        self._last_rerank_result: Optional[RerankResult] = None

    @property
    def last_outcome(self) -> Optional[ContextRetrievalOutcome]:
        """Most recent :class:`ContextRetrievalOutcome` from :meth:`retrieve`."""
        return self._last_outcome

    @property
    def last_rerank_result(self) -> Optional[RerankResult]:
        """Most recent :class:`RerankResult` produced during :meth:`retrieve`."""
        return self._last_rerank_result

    def _resolve_reranker(self) -> Reranker:
        if self._reranker is not None:
            return self._reranker
        if not self._settings.RERANKER_ENABLED:
            return NoOpReranker(app_settings=self._settings)
        if self._settings is settings:
            return get_reranker()
        return build_reranker(app_settings=self._settings)

    async def retrieve_with_outcome(
        self,
        query: str,
        decision: RoutingDecision,
        filters: RetrievalFilters,
    ) -> ContextRetrievalOutcome:
        """Retrieve, re-rank, apply threshold, and return a :class:`ContextRetrievalOutcome`."""
        max_query_chars = self._settings.RETRIEVAL_MAX_QUERY_CHARS
        bounded_query = query.strip()[:max_query_chars]

        active_reranker = self._resolve_reranker()
        reranking_active = not isinstance(active_reranker, NoOpReranker)

        if reranking_active:
            candidate_top_k = min(
                self._settings.RERANKER_CANDIDATE_TOP_K,
                self._settings.RETRIEVAL_MAX_TOP_K,
            )
            final_top_k = min(
                self._settings.RERANKER_TOP_K,
                candidate_top_k,
            )
            threshold: Optional[float] = self._settings.RERANKER_THRESHOLD
            dense_min_score: Optional[float] = None
        else:
            candidate_top_k = min(
                self._settings.CHAT_CONTEXT_CHUNKS,
                self._settings.RETRIEVAL_MAX_TOP_K,
            )
            final_top_k = candidate_top_k
            threshold = None
            dense_min_score = self._settings.RETRIEVAL_DENSE_MIN_SCORE

        # Past internship Q&A (Task 2.16): requested on internships turns only;
        # every other turn calls the search exactly as before.
        teams_qa_kwargs: dict[str, Any] = {}
        if decision.domain == "internships":
            teams_qa_kwargs = {
                "teams_qa_top_k": self._settings.TEAMS_QA_TOP_K,
                "teams_qa_min_score": self._settings.TEAMS_QA_MIN_SCORE,
            }
        try:
            search_res = await self._service.search_with_timings(
                bounded_query,
                domain=decision.domain,
                department=filters.department,
                academic_year=filters.academic_year,
                top_k=candidate_top_k,
                min_score=dense_min_score,
                **teams_qa_kwargs,
            )
            rerank_res = await active_reranker.rerank(
                bounded_query,
                search_res.chunks,
                top_k=final_top_k,
                threshold=threshold,
            )
        except AppError:
            raise
        except (RerankerError, RetrievalValidationError, RuntimeError, ValueError) as exc:
            logger.exception("Retrieval or re-ranking failed during chat turn")
            raise RetrievalError() from exc
        except DB_UNAVAILABLE_ERRORS as exc:
            logger.exception("Database unavailable during chat retrieval")
            raise RetrievalError() from exc

        self._last_rerank_result = rerank_res
        # Past Q&A pairs are reference text: added after the document chunks,
        # never re-ranked against them and never replacing them.
        qa_sources = list(getattr(search_res, "teams_qa_chunks", None) or [])
        doc_sources = (
            [] if rerank_res.status == "not_found" else list(rerank_res.chunks)
        )
        if not doc_sources and not qa_sources:
            fallback_answer = fallback_not_found_message(bounded_query)
            outcome = ContextRetrievalOutcome(
                status="not_found",
                answer=fallback_answer,
                sources=[],
                candidate_count=rerank_res.candidate_count,
                max_score=rerank_res.max_score,
                threshold=rerank_res.threshold_applied,
                retrieve_ms=search_res.total_ms,
                rerank_ms=rerank_res.rerank_ms,
            )
        else:
            outcome = ContextRetrievalOutcome(
                status="ok",
                answer=None,
                sources=doc_sources + qa_sources,
                candidate_count=rerank_res.candidate_count,
                max_score=rerank_res.max_score,
                threshold=rerank_res.threshold_applied,
                retrieve_ms=search_res.total_ms,
                rerank_ms=rerank_res.rerank_ms,
            )

        logger.info(
            "context retrieval stage timings: status=%s reranking=%s candidates=%d "
            "kept=%d embed_ms=%.2f db_ms=%.2f retrieve_ms=%.2f rerank_ms=%.2f total_ms=%.2f",
            outcome.status,
            reranking_active,
            outcome.candidate_count,
            len(outcome.sources),
            search_res.embed_ms,
            search_res.db_ms,
            search_res.total_ms,
            rerank_res.rerank_ms,
            search_res.total_ms + rerank_res.rerank_ms,
        )
        self._last_outcome = outcome
        return outcome

    async def retrieve(
        self,
        query: str,
        decision: RoutingDecision,
        filters: RetrievalFilters,
    ) -> List[RetrievedChunk]:
        """Retrieve and re-rank knowledge chunks; returns ``[]`` on ``not_found``."""
        outcome = await self.retrieve_with_outcome(query, decision, filters)
        return list(outcome.sources)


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

        system_prompt = build_placeholder_system_prompt(
            chunks, resolve_reply_language(message)
        )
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


def get_context_retriever(
    request: Request,
    reranker: Reranker = Depends(get_reranker),
) -> ContextRetriever:
    """FastAPI dependency returning the active :class:`ContextRetriever`.

    Raises :class:`EmbedderNotReadyError` (503, shared error envelope) while
    the embedding model is still warming up, before the chat route persists
    anything or opens the SSE stream. It never starts a model load.
    """
    embedder = getattr(request.app.state, "embedder", None) or get_embedder()
    if embedder.status != "ready":
        raise EmbedderNotReadyError()
    # An enabled re-ranker is loaded only by the startup warm-up; a request
    # never loads or downloads it, so until then the request gets a 503.
    if getattr(reranker, "status", "ready") not in ("ready", "disabled"):
        raise RerankerNotReadyError()
    pool = _VectorReadyPool(get_pool(request))
    service = build_retrieval_service(pool, embedder=embedder)
    return DefaultContextRetriever(
        service=service,
        app_settings=settings,
        reranker=reranker,
    )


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
