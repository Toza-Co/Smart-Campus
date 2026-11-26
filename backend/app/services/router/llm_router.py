"""LLM-backed ``IntentRouter`` with Pydantic validation, 1-retry JSON parsing, and safe fallback (Task 3.4)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from typing import Optional, Sequence

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from app.core.config import Settings, settings
from app.ingestion.normalize import detect_language
from app.llm.base import ChatMessage, LLMClient
from app.llm.errors import LLMError
from app.prompts.router_v1 import (
    ROUTER_HISTORY_CHARS_CAP,
    ROUTER_PROMPT_VERSION,
    ROUTER_SYSTEM_PROMPT,
    build_router_user_prompt,
)
from app.schemas.chat import ChatDomain
from app.services.router.keywords import check_keywords
from app.services.router.policy import apply_routing_policy
from app.services.router.types import Intent, RoutingDecision

logger = logging.getLogger("smartcampus.router")

_CLAMP_TOLERANCE = 0.05


class _RawLLMRouterOutput(BaseModel):
    """Strict Pydantic validator for raw JSON returned by the router LLM call."""

    model_config = ConfigDict(extra="ignore")

    intent: Intent
    confidence: float

    @field_validator("intent", mode="before")
    @classmethod
    def _validate_intent(cls, value: object) -> Intent:
        if isinstance(value, Intent):
            return value
        if isinstance(value, str):
            return Intent(value.strip().lower())
        raise ValueError("intent must be a valid Intent string")

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_and_clamp_confidence(cls, value: object) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("confidence must be a finite number")
        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError("confidence must be a finite number")
        if 0.0 <= fval <= 1.0:
            return fval
        if -_CLAMP_TOLERANCE <= fval < 0.0:
            return 0.0
        if 1.0 < fval <= 1.0 + _CLAMP_TOLERANCE:
            return 1.0
        raise ValueError(f"confidence {fval} is outside allowed [0.0, 1.0] bounds")


def parse_llm_router_json(raw_text: str) -> _RawLLMRouterOutput:
    """Parse and validate a raw JSON string into :class:`_RawLLMRouterOutput`.

    Rejects markdown code fences or non-JSON prose so malformed outputs trigger
    the single retry and then fall back cleanly.
    """
    if not isinstance(raw_text, str):
        raise ValueError("LLM output must be a string")
    stripped = raw_text.strip()
    if not stripped.startswith("{") or not stripped.endswith("}"):
        raise ValueError("LLM output is not a bare JSON object")
    parsed = json.loads(stripped)
    if not isinstance(parsed, dict):
        raise ValueError("LLM JSON root must be an object")
    return _RawLLMRouterOutput.model_validate(parsed)


class LLMIntentRouter:
    """Production :class:`IntentRouter` combining optional keyword pre-check and JSON-mode LLM classification.

    Note on ``complete()`` parameters (Phase 0 inspection):
        ``LLMClient.complete(messages, system=..., json_mode=True)`` in
        :mod:`app.llm.base` does not accept per-call ``temperature`` or
        ``max_tokens`` keyword arguments (they are configured on the client
        instance). This router therefore invokes ``complete(..., json_mode=True)``
        under ``asyncio.wait_for(..., timeout=ROUTER_TIMEOUT_SECONDS)``.
    """

    def __init__(
        self,
        llm_client: LLMClient,
        *,
        app_settings: Settings = settings,
        prompt_version: str = ROUTER_PROMPT_VERSION,
        confidence_threshold: Optional[float] = None,
        timeout_seconds: Optional[float] = None,
        history_turns: Optional[int] = None,
        max_message_chars: Optional[int] = None,
        keyword_precheck: Optional[bool] = None,
    ) -> None:
        self._llm = llm_client
        self._settings = app_settings
        self.prompt_version = prompt_version
        self._threshold = (
            float(confidence_threshold)
            if confidence_threshold is not None
            else float(getattr(app_settings, "ROUTER_CONFIDENCE_THRESHOLD", 0.7))
        )
        self._timeout = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else float(getattr(app_settings, "ROUTER_TIMEOUT_SECONDS", 8.0))
        )
        self._history_turns = (
            int(history_turns)
            if history_turns is not None
            else int(getattr(app_settings, "ROUTER_HISTORY_TURNS", 4))
        )
        self._max_message_chars = (
            int(max_message_chars)
            if max_message_chars is not None
            else int(getattr(app_settings, "ROUTER_MAX_MESSAGE_CHARS", 1000))
        )
        self._keyword_precheck = (
            bool(keyword_precheck)
            if keyword_precheck is not None
            else bool(getattr(app_settings, "ROUTER_KEYWORD_PRECHECK", False))
        )

    def _log_decision(self, decision: RoutingDecision, latency_ms: float) -> None:
        """Log routing telemetry at INFO without EVER logging message or history text."""
        intent_label = (
            decision.intent.value
            if isinstance(decision.intent, Intent)
            else decision.intent
        )
        logger.info(
            "router decision: intent=%s domain=%s action=%s confidence=%.3f "
            "language=%s method=%s reason=%s latency_ms=%.2f prompt_version=%s",
            intent_label,
            decision.domain,
            decision.action.value,
            decision.confidence,
            decision.language,
            decision.method,
            decision.reason,
            latency_ms,
            self.prompt_version,
        )

    async def route(
        self,
        message: str,
        hint_domain: Optional[ChatDomain] = None,
        history: Sequence[ChatMessage] = (),
    ) -> RoutingDecision:
        """Classify ``message`` and return a :class:`RoutingDecision` without ever raising."""
        start = time.perf_counter()
        bounded_message = (message or "").strip()[: self._max_message_chars]
        language = detect_language(bounded_message)

        # 1. Optional high-precision keyword pre-check
        keyword_defer_reason: Optional[str] = None
        if self._keyword_precheck and bounded_message:
            kw_result = check_keywords(bounded_message, threshold=self._threshold)
            if kw_result.decision is not None:
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._log_decision(kw_result.decision, latency_ms)
                return kw_result.decision
            if kw_result.reason == "ambiguous_keywords":
                keyword_defer_reason = "ambiguous_keywords"

        # 2. Build delimited prompt for LLM classification
        user_prompt = build_router_user_prompt(
            bounded_message,
            hint_domain=hint_domain,
            history=history,
            max_turns=self._history_turns,
            max_message_chars=self._max_message_chars,
            max_history_chars=ROUTER_HISTORY_CHARS_CAP,
        )
        llm_messages = [ChatMessage(role="user", content=user_prompt)]

        # 3. Call LLM in JSON mode with at most 1 retry on invalid/non-JSON output
        parsed_output: Optional[_RawLLMRouterOutput] = None
        failure_reason = "invalid_llm_output"

        for attempt in range(2):
            try:
                raw_reply = await asyncio.wait_for(
                    self._llm.complete(
                        llm_messages,
                        system=ROUTER_SYSTEM_PROMPT,
                        json_mode=True,
                    ),
                    timeout=self._timeout,
                )
            except (asyncio.TimeoutError, TimeoutError, LLMError) as exc:
                failure_reason = "llm_unavailable"
                logger.warning(
                    "router LLM call failed (attempt=%d error_type=%s prompt_version=%s)",
                    attempt + 1,
                    type(exc).__name__,
                    self.prompt_version,
                )
                break
            except Exception as exc:  # noqa: BLE001
                failure_reason = "llm_unavailable"
                logger.warning(
                    "router unexpected LLM error (attempt=%d error_type=%s prompt_version=%s)",
                    attempt + 1,
                    type(exc).__name__,
                    self.prompt_version,
                )
                break

            try:
                parsed_output = parse_llm_router_json(raw_reply)
                break
            except (ValueError, ValidationError) as exc:
                failure_reason = "invalid_llm_output"
                logger.warning(
                    "router LLM returned invalid JSON output (attempt=%d/2 error_type=%s prompt_version=%s)",
                    attempt + 1,
                    type(exc).__name__,
                    self.prompt_version,
                )
                continue

        # 4. Fallback clarify decision if LLM was unavailable or output invalid after retry
        if parsed_output is None:
            fallback_decision = apply_routing_policy(
                intent=None,
                confidence=0.0,
                threshold=self._threshold,
                language=language,
                method="fallback",
                reason=failure_reason,
                raw_text_for_lang_tiebreak=bounded_message,
                hint_domain=None,
            )
            latency_ms = (time.perf_counter() - start) * 1000.0
            self._log_decision(fallback_decision, latency_ms)
            return fallback_decision

        # 5. Apply confidence threshold, hint rule, and action policy
        base_reason = keyword_defer_reason or "ok"
        decision = apply_routing_policy(
            intent=parsed_output.intent,
            confidence=parsed_output.confidence,
            threshold=self._threshold,
            language=language,
            method="llm",
            reason=base_reason,
            raw_text_for_lang_tiebreak=bounded_message,
            hint_domain=hint_domain,
        )
        latency_ms = (time.perf_counter() - start) * 1000.0
        self._log_decision(decision, latency_ms)
        return decision
