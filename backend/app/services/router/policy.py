"""Intent-to-action routing policy table and decision factory (Task 3.4)."""

from __future__ import annotations

from typing import Dict, Optional

from app.ingestion.normalize import Language
from app.schemas.chat import ChatDomain
from app.services.router.messages import get_fixed_message
from app.services.router.types import (
    Intent,
    RouteAction,
    RouterMethod,
    RoutingDecision,
    domain_for_intent,
)

# --------------------------------------------------------------------------- #
# Single authoritative intent -> action policy table (Task 3.4)
#
# NOTE (Task 7.5 integration):
# When Task 7.5 (student transcript / degree-audit tool integration) lands,
# change the ``Intent.TRANSCRIPT`` mapping below from
# ``RouteAction.UNSUPPORTED_YET`` to the tool/retrieval action in this one line.
# --------------------------------------------------------------------------- #
INTENT_ACTION_POLICY: Dict[Intent, RouteAction] = {
    Intent.ADVISING: RouteAction.RETRIEVE,
    Intent.INTERNSHIPS: RouteAction.RETRIEVE,
    Intent.TRANSCRIPT: RouteAction.UNSUPPORTED_YET,  # Flip in Task 7.5 (1-line change)
    Intent.GENERAL: RouteAction.GENERAL_REPLY,
    Intent.OUT_OF_SCOPE: RouteAction.REFUSE_OUT_OF_SCOPE,
}


def apply_routing_policy(
    *,
    intent: Optional[Intent],
    confidence: float,
    threshold: float,
    language: Language,
    method: RouterMethod,
    reason: str = "ok",
    raw_text_for_lang_tiebreak: str = "",
    hint_domain: Optional[ChatDomain] = None,
) -> RoutingDecision:
    """Apply the confidence threshold, hint rule, and policy table to produce a ``RoutingDecision``.

    Rules:
    1. If ``intent is None``, return a ``CLARIFY`` decision.
    2. If ``confidence < threshold``:
       - If ``hint_domain`` is provided (``'advising'`` or ``'internships'``) and
         ``intent != Intent.OUT_OF_SCOPE``, override with the hint's intent,
         ``method='hint'``, and ``reason='low_confidence_used_hint'``.
       - Otherwise override with ``RouteAction.CLARIFY`` and ``reason='low_confidence'``
         (preserving a more specific failure reason when ``method == 'fallback'``).
    3. Otherwise map ``intent`` through :data:`INTENT_ACTION_POLICY`.
    4. Populate ``domain`` only when ``action == RouteAction.RETRIEVE`` (derived
       from the resolved intent), and ``response_text`` only when ``action != RouteAction.RETRIEVE``.
    """
    if intent is None:
        effective_reason = reason if reason != "ok" else "low_confidence"
        return RoutingDecision(
            intent=None,
            domain=None,
            confidence=confidence,
            language=language,
            action=RouteAction.CLARIFY,
            response_text=get_fixed_message(
                RouteAction.CLARIFY, language, raw_text_for_lang_tiebreak
            ),
            method=method,
            reason=effective_reason,
        )

    if confidence < threshold:
        if (
            hint_domain in ("advising", "internships")
            and intent != Intent.OUT_OF_SCOPE
            and method != "fallback"
        ):
            hint_intent = (
                Intent.ADVISING if hint_domain == "advising" else Intent.INTERNSHIPS
            )
            return RoutingDecision(
                intent=hint_intent,
                domain=hint_domain,
                confidence=confidence,
                language=language,
                action=RouteAction.RETRIEVE,
                response_text=None,
                method="hint",
                reason="low_confidence_used_hint",
            )

        clarify_reason = (
            reason if (method == "fallback" and reason != "ok") else "low_confidence"
        )
        return RoutingDecision(
            intent=intent,
            domain=None,
            confidence=confidence,
            language=language,
            action=RouteAction.CLARIFY,
            response_text=get_fixed_message(
                RouteAction.CLARIFY, language, raw_text_for_lang_tiebreak
            ),
            method=method,
            reason=clarify_reason,
        )

    action = INTENT_ACTION_POLICY[intent]
    domain = domain_for_intent(intent) if action == RouteAction.RETRIEVE else None
    response_text = (
        None
        if action == RouteAction.RETRIEVE
        else get_fixed_message(action, language, raw_text_for_lang_tiebreak)
    )
    return RoutingDecision(
        intent=intent,
        domain=domain,
        confidence=confidence,
        language=language,
        action=action,
        response_text=response_text,
        method=method,
        reason=reason,
    )
