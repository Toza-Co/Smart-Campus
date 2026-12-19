"""The Teams bot's turn: typing indicator, optional quick note, one answer message."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Union

from microsoft_agents.activity import Activity, ActivityTypes
from microsoft_agents.hosting.core import MessageFactory, TurnContext

from app.services.language import ReplyLanguageCode
from app.services.teams_bot.answer import AnswerResult, AnswerService
from app.services.teams_bot.policy import (
    FixedReply,
    ack_message,
    fallback_message,
    format_answer,
)

logger = logging.getLogger("smartcampus.teams")


@dataclass(frozen=True)
class Question:
    """A question that goes to the chat orchestrator."""

    text: str
    language: ReplyLanguageCode


ReplyPlan = Union[FixedReply, Question]


def text_message(text: str) -> Activity:
    """A plain-text message; sent through the turn, so it lands in the thread."""
    message = MessageFactory.text(text)
    message.text_format = "plain"
    return message


class TeamsBot:
    """Sends the reply decided by the route for one incoming message."""

    def __init__(
        self,
        *,
        answer_service: AnswerService,
        ack_after_seconds: float,
        service_hours_text: str,
        guidelines_url: str,
    ) -> None:
        self._answers = answer_service
        self._ack_after = ack_after_seconds
        self._hours = service_hours_text
        self._guidelines = guidelines_url

    def fallback(self, language: ReplyLanguageCode) -> str:
        return fallback_message(self._hours, self._guidelines, language)

    async def respond(
        self,
        context: TurnContext,
        plan: ReplyPlan,
        *,
        request_id: str,
        received_at: float,
    ) -> None:
        """Send the reply for ``plan``; logs request id, outcome and latency only."""
        if isinstance(plan, FixedReply):
            await context.send_activity(text_message(plan.text))
            outcome = plan.outcome
        else:
            outcome = await self._answer(context, plan, received_at)
        logger.info(
            "teams reply sent: request_id=%s outcome=%s latency_ms=%d",
            request_id,
            outcome,
            int((time.monotonic() - received_at) * 1000),
        )

    async def _answer(
        self, context: TurnContext, question: Question, received_at: float
    ) -> str:
        await context.send_activity(Activity(type=ActivityTypes.typing))
        task = asyncio.create_task(self._answers.answer(question.text))
        wait = max(0.0, self._ack_after - (time.monotonic() - received_at))
        done, _ = await asyncio.wait({task}, timeout=wait)
        if not done:
            await context.send_activity(text_message(ack_message(question.language)))
        result: AnswerResult = await task
        if result.outcome == "answered":
            text = format_answer(result.text, result.citations, question.language)
            outcome = "answered" if result.citations else "answered_no_citations"
        else:
            text = self.fallback(question.language)
            outcome = f"fallback_{result.outcome}"
        await context.send_activity(text_message(text))
        return outcome
