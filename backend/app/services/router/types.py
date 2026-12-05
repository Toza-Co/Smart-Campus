"""Typed intent enums and frozen ``RoutingDecision`` model for Task 3.4."""

from __future__ import annotations

from enum import Enum
import math
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.ingestion.normalize import Language
from app.schemas.chat import ChatDomain


class Intent(str, Enum):
    """Classified user intent across Smart Campus assistant capabilities.

    Note: Parking is deferred and is not an intent.
    """

    ADVISING = "advising"
    INTERNSHIPS = "internships"
    TRANSCRIPT = "transcript"
    GENERAL = "general"
    OUT_OF_SCOPE = "out_of_scope"


class RouteAction(str, Enum):
    """Downstream action taken by the chat orchestrator for a routing decision."""

    RETRIEVE = "retrieve"
    CLARIFY = "clarify"
    REFUSE_OUT_OF_SCOPE = "refuse_out_of_scope"
    GENERAL_REPLY = "general_reply"
    UNSUPPORTED_YET = "unsupported_yet"


RouterMethod = Literal["keyword", "llm", "hint", "fallback"]

_FIXED_RESPONSE_ACTIONS: frozenset[RouteAction] = frozenset(
    {
        RouteAction.CLARIFY,
        RouteAction.REFUSE_OUT_OF_SCOPE,
        RouteAction.GENERAL_REPLY,
        RouteAction.UNSUPPORTED_YET,
    }
)


def domain_for_intent(intent: Optional[Intent | str]) -> Optional[ChatDomain]:
    """Derive the RAG retrieval domain (``'advising'`` | ``'internships'`` | ``None``) from ``intent``."""
    if intent in (Intent.ADVISING, "advising"):
        return "advising"
    if intent in (Intent.INTERNSHIPS, "internships"):
        return "internships"
    return None


class RoutingDecision(BaseModel):
    """Immutable routing output produced by :class:`IntentRouter` (Task 3.4).

    Never stores the raw user message or conversation history text.
    Remains drop-in compatible with Task 7.2 callers that construct
    ``RoutingDecision(domain=..., intent=..., confidence=...)``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: Optional[Intent | str] = Field(
        default=None,
        description="Classified intent enum value, or None when unknown.",
    )
    domain: Optional[ChatDomain] = Field(
        default=None,
        description="RAG domain ('advising' | 'internships' | None), derived from intent.",
    )
    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Classifier confidence score in [0.0, 1.0].",
    )
    language: Language = Field(
        default="en",
        description="Detected message language ('ar', 'en', or 'mixed') from detect_language.",
    )
    action: RouteAction = Field(
        default=RouteAction.RETRIEVE,
        description="Orchestrator action to execute for this turn.",
    )
    response_text: Optional[str] = Field(
        default=None,
        description=(
            "Fixed reply text for clarify, refuse_out_of_scope, general_reply, "
            "or unsupported_yet; always None for retrieve."
        ),
    )
    method: RouterMethod = Field(
        default="llm",
        description="Layer that produced the decision: keyword | llm | hint | fallback.",
    )
    reason: str = Field(
        default="ok",
        min_length=1,
        description="Short machine-readable reason code (e.g., low_confidence, llm_unavailable).",
    )

    @field_validator("intent", mode="before")
    @classmethod
    def _coerce_known_intent(cls, value: object) -> object:
        if value is None or isinstance(value, Intent):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            try:
                return Intent(stripped)
            except ValueError:
                return stripped
        return value

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_finite_confidence(cls, value: object) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("confidence must be a finite number")
        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError("confidence must be a finite number")
        return fval
