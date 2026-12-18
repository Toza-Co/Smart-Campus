"""Default ``ChatOrchestrator`` coordinating route -> retrieve -> stream -> persist."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import AsyncIterator, List, Optional, Sequence

from app.core.errors import AppError
from app.ingestion.normalize import detect_language
from app.llm.base import LLMClient
from app.llm.errors import LLMError
from app.prompts.chat_placeholder import (
    PLACEHOLDER_PROMPT_VERSION,
    fallback_not_found_message,
)
from app.schemas.chat import Citation
from app.services.chat.events import (
    ChatEvent,
    CitationsEvent,
    DoneEvent,
    ErrorEvent,
    TokenEvent,
)
from app.services.chat.protocols import (
    ChatRepository,
    ChatTurnInput,
    ContextRetriever,
    IntentRouter,
    MessageRecord,
    PromptBuilder,
    RetrievalFilters,
)
from app.services.router.messages import ROUTER_FIXED_PROMPT_VERSION, get_fixed_message
from app.services.router.types import RouteAction

logger = logging.getLogger("smartcampus.chat")

# Shown to the user when the LLM endpoint fails; deliberately free of detail.
LLM_UNAVAILABLE_MESSAGE = (
    "The assistant is temporarily unavailable, please try again later."
)


class DefaultChatOrchestrator:
    """Default :class:`ChatOrchestrator` composing router, retriever, prompt, and LLM."""

    def __init__(
        self,
        *,
        router: IntentRouter,
        retriever: ContextRetriever,
        prompt_builder: PromptBuilder,
        llm_client: LLMClient,
        repository: ChatRepository,
    ) -> None:
        self._router = router
        self._retriever = retriever
        self._prompt_builder = prompt_builder
        self._llm = llm_client
        self._repository = repository

    async def _persist_turn_output(
        self,
        *,
        turn: ChatTurnInput,
        content: str,
        citations: Sequence[Citation],
        prompt_version: Optional[str],
        token_count: int,
        latency_ms: int,
    ) -> Optional[MessageRecord]:
        """Persist the assistant message and touch the session inside ``asyncio.shield``.

        Survives client disconnects (generator cancellation) and logs—never
        raises—if persistence itself fails.
        """

        async def _write() -> MessageRecord:
            record = await self._repository.add_message(
                turn.session_id,
                "assistant",
                content,
                citations=citations,
                prompt_version=prompt_version,
                token_count=token_count,
                latency_ms=latency_ms,
            )
            await self._repository.touch_session(turn.session_id)
            return record

        task = asyncio.create_task(_write())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                return await task
            except Exception:
                logger.exception(
                    "Failed to persist assistant message after cancellation "
                    "(session_id=%s user_message_id=%s)",
                    turn.session_id,
                    turn.user_message_id,
                )
                return None
        except Exception:
            logger.exception(
                "Failed to persist assistant message "
                "(session_id=%s user_message_id=%s)",
                turn.session_id,
                turn.user_message_id,
            )
            return None

    async def run(self, turn: ChatTurnInput) -> AsyncIterator[ChatEvent]:
        """Execute a full chat turn, streaming events and guaranteeing persistence."""
        turn_start = time.perf_counter()
        accumulated_parts: List[str] = []
        citations: List[Citation] = []
        # Task 7.8: the stored list must equal what the client was sent. Set
        # only after the ``citations`` event is handed to the consumer, so a
        # turn that fails or is cancelled mid-stream stores [] (the client
        # never saw that list).
        streamed_citations: List[Citation] = []
        prompt_version: Optional[str] = getattr(
            self._prompt_builder, "prompt_version", PLACEHOLDER_PROMPT_VERSION
        )
        token_count = 0
        persisted = False

        route_ms = 0.0
        retrieve_ms = 0.0
        first_token_ms: Optional[float] = None

        try:
            # 1. Route intent
            t_route = time.perf_counter()
            decision = await self._router.route(
                turn.message, turn.hint_domain, turn.history
            )
            route_ms = (time.perf_counter() - t_route) * 1000.0

            # 1b. Non-retrieval router actions (Task 3.4: clarify, refuse_out_of_scope,
            #     general_reply, unsupported_yet) bypass retrieval and the LLM.
            decision_action = getattr(decision, "action", RouteAction.RETRIEVE)
            if decision_action in (
                RouteAction.CLARIFY,
                RouteAction.REFUSE_OUT_OF_SCOPE,
                RouteAction.GENERAL_REPLY,
                RouteAction.UNSUPPORTED_YET,
            ):
                fixed_text = getattr(
                    decision, "response_text", None
                ) or get_fixed_message(
                    decision_action,
                    getattr(decision, "language", detect_language(turn.message)),
                    turn.message,
                )
                assert fixed_text is not None
                prompt_version = ROUTER_FIXED_PROMPT_VERSION
                accumulated_parts.append(fixed_text)
                token_count = 1
                first_token_ms = (time.perf_counter() - turn_start) * 1000.0

                yield TokenEvent(text=fixed_text)
                yield CitationsEvent(citations=[])

                latency_ms = max(0, int((time.perf_counter() - turn_start) * 1000.0))
                record = await self._persist_turn_output(
                    turn=turn,
                    content=fixed_text,
                    citations=[],
                    prompt_version=prompt_version,
                    token_count=token_count,
                    latency_ms=latency_ms,
                )
                persisted = True
                logger.info(
                    "chat turn completed (router_fixed): session_id=%s "
                    "user_message_id=%s message_id=%s msg_chars=%d domain=%s "
                    "intent=%s action=%s route_ms=%.2f total_ms=%d",
                    turn.session_id,
                    turn.user_message_id,
                    record.id if record else None,
                    len(turn.message),
                    decision.domain,
                    decision.intent,
                    decision_action.value,
                    route_ms,
                    latency_ms,
                )
                if record is not None:
                    yield DoneEvent(
                        session_id=turn.session_id,
                        user_message_id=turn.user_message_id,
                        message_id=record.id,
                        latency_ms=latency_ms,
                    )
                return

            # 2. Retrieve relevant context chunks
            t_retrieve = time.perf_counter()
            filters = RetrievalFilters(
                department=turn.department,
                academic_year=turn.academic_year,
            )
            try:
                chunks = await self._retriever.retrieve(turn.message, decision, filters)
            except AppError:
                raise
            except Exception as exc:
                logger.exception(
                    "Unhandled retrieval error (session_id=%s user_message_id=%s)",
                    turn.session_id,
                    turn.user_message_id,
                )
                raise AppError(
                    "Failed to retrieve knowledge context.",
                    code="retrieval_error",
                    status_code=503,
                ) from exc
            retrieve_ms = (time.perf_counter() - t_retrieve) * 1000.0

            # 3. Not-found / empty retrieval shortcut: do NOT call the LLM
            if not chunks:
                last_outcome = getattr(self._retriever, "last_outcome", None)
                fallback_text = getattr(
                    last_outcome, "answer", None
                ) or fallback_not_found_message(turn.message)
                accumulated_parts.append(fallback_text)
                token_count = 1
                first_token_ms = (time.perf_counter() - turn_start) * 1000.0

                yield TokenEvent(text=fallback_text)
                yield CitationsEvent(citations=[])

                latency_ms = max(0, int((time.perf_counter() - turn_start) * 1000.0))
                record = await self._persist_turn_output(
                    turn=turn,
                    content=fallback_text,
                    citations=[],
                    prompt_version=prompt_version,
                    token_count=token_count,
                    latency_ms=latency_ms,
                )
                persisted = True
                logger.info(
                    "chat turn completed (not_found): session_id=%s "
                    "user_message_id=%s message_id=%s msg_chars=%d domain=%s "
                    "intent=%s status=not_found candidates=%s max_score=%s "
                    "threshold=%s chunks=0 route_ms=%.2f retrieve_ms=%.2f "
                    "first_token_ms=%.2f total_ms=%d",
                    turn.session_id,
                    turn.user_message_id,
                    record.id if record else None,
                    len(turn.message),
                    decision.domain,
                    decision.intent,
                    getattr(last_outcome, "candidate_count", 0),
                    getattr(last_outcome, "max_score", None),
                    getattr(last_outcome, "threshold", None),
                    route_ms,
                    retrieve_ms,
                    first_token_ms,
                    latency_ms,
                )
                if record is not None:
                    yield DoneEvent(
                        session_id=turn.session_id,
                        user_message_id=turn.user_message_id,
                        message_id=record.id,
                        latency_ms=latency_ms,
                    )
                return

            # 4. Build citations and prompt bundle
            citations = [
                Citation.from_chunk(idx, chunk)
                for idx, chunk in enumerate(chunks, start=1)
            ]
            bundle = self._prompt_builder.build(
                decision, turn.history, chunks, turn.message
            )
            prompt_version = bundle.prompt_version

            # 5. Stream tokens from LLM
            async for fragment in self._llm.stream(
                bundle.messages, system=bundle.system
            ):
                if not fragment:
                    continue
                if first_token_ms is None:
                    first_token_ms = (time.perf_counter() - turn_start) * 1000.0
                accumulated_parts.append(fragment)
                token_count += 1
                yield TokenEvent(text=fragment)

            full_text = "".join(accumulated_parts)
            yield CitationsEvent(citations=citations)
            streamed_citations = citations

            latency_ms = max(0, int((time.perf_counter() - turn_start) * 1000.0))
            record = None
            if full_text:
                record = await self._persist_turn_output(
                    turn=turn,
                    content=full_text,
                    citations=streamed_citations,
                    prompt_version=prompt_version,
                    token_count=token_count,
                    latency_ms=latency_ms,
                )
                persisted = True

            logger.info(
                "chat turn completed: session_id=%s user_message_id=%s "
                "message_id=%s msg_chars=%d reply_chars=%d tokens=%d domain=%s "
                "intent=%s chunks=%d route_ms=%.2f retrieve_ms=%.2f "
                "first_token_ms=%.2f total_ms=%d",
                turn.session_id,
                turn.user_message_id,
                record.id if record else None,
                len(turn.message),
                len(full_text),
                token_count,
                decision.domain,
                decision.intent,
                len(chunks),
                route_ms,
                retrieve_ms,
                first_token_ms if first_token_ms is not None else -1.0,
                latency_ms,
            )
            if record is not None:
                yield DoneEvent(
                    session_id=turn.session_id,
                    user_message_id=turn.user_message_id,
                    message_id=record.id,
                    latency_ms=latency_ms,
                )

        except LLMError as exc:
            # The model endpoint (e.g. the Colab tunnel) is down, slow or
            # rejecting the key. Only chat is affected; tell the user plainly and
            # keep the URL, key and exception text out of the event and the log.
            logger.warning(
                "chat turn failed, LLM unavailable: session_id=%s "
                "user_message_id=%s code=%s tokens_emitted=%d",
                turn.session_id,
                turn.user_message_id,
                exc.code,
                token_count,
            )
            yield ErrorEvent(code=exc.code, message=LLM_UNAVAILABLE_MESSAGE)

        except AppError as exc:
            logger.warning(
                "chat turn failed with AppError: session_id=%s user_message_id=%s "
                "code=%s tokens_emitted=%d",
                turn.session_id,
                turn.user_message_id,
                exc.code,
                token_count,
            )
            yield ErrorEvent(code=exc.code, message=exc.message)

        except Exception:
            logger.exception(
                "Unhandled exception during chat stream "
                "(session_id=%s user_message_id=%s)",
                turn.session_id,
                turn.user_message_id,
            )
            yield ErrorEvent(
                code="internal_error",
                message="An unexpected error occurred.",
            )

        finally:
            if not persisted:
                partial_text = "".join(accumulated_parts)
                if partial_text:
                    elapsed_ms = max(
                        0, int((time.perf_counter() - turn_start) * 1000.0)
                    )
                    # Note: chat_messages (0006_chat_persistence.sql) has no
                    # status or finish_reason column; partial text is stored as-is.
                    await self._persist_turn_output(
                        turn=turn,
                        content=partial_text,
                        citations=streamed_citations,
                        prompt_version=prompt_version,
                        token_count=token_count,
                        latency_ms=elapsed_ms,
                    )
                    logger.info(
                        "persisted partial assistant message in finally: "
                        "session_id=%s user_message_id=%s partial_chars=%d "
                        "tokens=%d latency_ms=%d",
                        turn.session_id,
                        turn.user_message_id,
                        len(partial_text),
                        token_count,
                        elapsed_ms,
                    )
