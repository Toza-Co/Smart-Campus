"""Intent classification and query router package (Task 3.4)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.services.router.keywords import (
    KeywordEvalReport,
    KeywordMatchResult,
    check_keywords,
    evaluate_keyword_layer,
    normalize_for_keyword_match,
)
from app.services.router.messages import (
    CLARIFY_MESSAGE_AR,
    CLARIFY_MESSAGE_EN,
    GENERAL_REPLY_MESSAGE_AR,
    GENERAL_REPLY_MESSAGE_EN,
    OUT_OF_SCOPE_MESSAGE_AR,
    OUT_OF_SCOPE_MESSAGE_EN,
    ROUTER_FIXED_PROMPT_VERSION,
    UNSUPPORTED_TRANSCRIPT_MESSAGE_AR,
    UNSUPPORTED_TRANSCRIPT_MESSAGE_EN,
    get_fixed_message,
    select_reply_language,
)
from app.services.router.policy import INTENT_ACTION_POLICY, apply_routing_policy
from app.services.router.types import (
    Intent,
    RouteAction,
    RouterMethod,
    RoutingDecision,
    domain_for_intent,
)

if TYPE_CHECKING:
    from app.services.router.llm_router import LLMIntentRouter, parse_llm_router_json


def __getattr__(name: str) -> Any:
    if name in ("LLMIntentRouter", "parse_llm_router_json"):
        from app.services.router import llm_router

        return getattr(llm_router, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "CLARIFY_MESSAGE_AR",
    "CLARIFY_MESSAGE_EN",
    "GENERAL_REPLY_MESSAGE_AR",
    "GENERAL_REPLY_MESSAGE_EN",
    "INTENT_ACTION_POLICY",
    "Intent",
    "KeywordEvalReport",
    "KeywordMatchResult",
    "LLMIntentRouter",
    "OUT_OF_SCOPE_MESSAGE_AR",
    "OUT_OF_SCOPE_MESSAGE_EN",
    "ROUTER_FIXED_PROMPT_VERSION",
    "RouteAction",
    "RouterMethod",
    "RoutingDecision",
    "UNSUPPORTED_TRANSCRIPT_MESSAGE_AR",
    "UNSUPPORTED_TRANSCRIPT_MESSAGE_EN",
    "apply_routing_policy",
    "check_keywords",
    "domain_for_intent",
    "evaluate_keyword_layer",
    "get_fixed_message",
    "normalize_for_keyword_match",
    "parse_llm_router_json",
    "select_reply_language",
]
