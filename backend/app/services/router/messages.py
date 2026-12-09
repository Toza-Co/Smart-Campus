"""Fixed bilingual user-facing messages for non-retrieval routing actions (Task 3.4).

All strings in this module are deterministic constants—never LLM output.
The reply language comes from the shared resolver
:func:`app.services.language.resolve_reply_language` (Task 3.9): an explicit
request wins, otherwise the majority of letters after course codes, grade
symbols, URLs and numbers are removed; ties and no letters go to English.
"""

from __future__ import annotations

from typing import Dict, Literal, Optional

from app.ingestion.normalize import Language, detect_language
from app.services.language import resolve_reply_language
from app.services.router.types import RouteAction

ROUTER_FIXED_PROMPT_VERSION = "router-fixed-v1"

CLARIFY_MESSAGE_AR = (
    "هل يمكنك توضيح سؤالك أكثر؟ يمكنني مساعدتك في:\n"
    "1. لوائح الكلية والمقررات والمتطلبات السابقة (الإرشاد الأكاديمي).\n"
    "2. قواعد وإجراءات التدريب الصيفي والدورات الخارجية (التدريب الميداني).\n"
    "3. سجلك الأكاديمي ومعدلك التراكمي وخطة تخرجك."
)

CLARIFY_MESSAGE_EN = (
    "Could you please clarify your question? I can help you with:\n"
    "1. Course and faculty bylaw rules (academic advising).\n"
    "2. Internship rules, procedures, and external courses.\n"
    "3. Your own transcript, GPA, and degree progress."
)

OUT_OF_SCOPE_MESSAGE_AR = (
    "عذراً، هذا السؤال خارج نطاق اختصاصي. أنا المساعد الأكاديمي لجامعة النيل، "
    "ويمكنني مساعدتك فقط في لوائح الكلية والمقررات، وقواعد التدريب الميداني، "
    "والاستفسارات المتعلقة بسجلك الأكاديمي."
)

OUT_OF_SCOPE_MESSAGE_EN = (
    "Sorry, that question is outside my scope. I am the Nile University "
    "academic assistant and can only help with course and faculty bylaws, "
    "internship rules, and your academic transcript or degree progress."
)

GENERAL_REPLY_MESSAGE_AR = (
    "أهلاً بك في المساعد الأكاديمي الذكي لجامعة النيل! يمكنني الإجابة عن أسئلتك "
    "حول لوائح الكلية والمقررات والمتطلبات السابقة، وشروط وإجراءات التدريب "
    "الميداني، ومتابعة خطتك الدراسية. كيف يمكنني مساعدتك اليوم؟"
)

GENERAL_REPLY_MESSAGE_EN = (
    "Welcome to the Nile University Smart Campus Assistant! I can answer "
    "questions about faculty bylaws, courses, and prerequisites, internship "
    "rules and procedures, and your academic progress. How can I help you today?"
)

UNSUPPORTED_TRANSCRIPT_MESSAGE_AR = (
    "خدمة الاطلاع المباشر على سجلك الأكاديمي الشخصي ومعدلك التراكمي وتدقيق "
    "درجتك العلمية عبر المحادثة ستتوفر قريباً. في الوقت الحالي، يمكنني شرح "
    "القواعد العامة للوائح الكلية والمقررات والتدريب الميداني، أو يمكنك مراجعة "
    "صفحة لوحة المتابعة الأكاديمية."
)

UNSUPPORTED_TRANSCRIPT_MESSAGE_EN = (
    "Personal student records, live GPA lookup, and interactive degree-audit "
    "checks in chat are coming soon. For now, I can explain general course "
    "bylaws, prerequisites, and internship rules, or you can check the "
    "Academic Dashboard page."
)

_MESSAGES_BY_ACTION: Dict[RouteAction, Dict[Literal["ar", "en"], str]] = {
    RouteAction.CLARIFY: {
        "ar": CLARIFY_MESSAGE_AR,
        "en": CLARIFY_MESSAGE_EN,
    },
    RouteAction.REFUSE_OUT_OF_SCOPE: {
        "ar": OUT_OF_SCOPE_MESSAGE_AR,
        "en": OUT_OF_SCOPE_MESSAGE_EN,
    },
    RouteAction.GENERAL_REPLY: {
        "ar": GENERAL_REPLY_MESSAGE_AR,
        "en": GENERAL_REPLY_MESSAGE_EN,
    },
    RouteAction.UNSUPPORTED_YET: {
        "ar": UNSUPPORTED_TRANSCRIPT_MESSAGE_AR,
        "en": UNSUPPORTED_TRANSCRIPT_MESSAGE_EN,
    },
}


def select_reply_language(
    language: Language,
    text: str = "",
) -> Literal["ar", "en"]:
    """Resolve ``'ar'`` or ``'en'`` for fixed messages.

    When ``text`` is given, delegates to
    :func:`app.services.language.resolve_reply_language` and ``language`` is
    ignored. Without text, ``'ar'`` and ``'en'`` are used as given and
    ``'mixed'`` goes to English (the resolver's tie rule).
    """
    if text and text.strip():
        return resolve_reply_language(text).language
    return "ar" if language == "ar" else "en"


def detect_and_select_reply_language(text: str) -> tuple[Language, Literal["ar", "en"]]:
    """Detect ``('ar'|'en'|'mixed')`` and resolve the concrete reply language ``('ar'|'en')``."""
    detected = detect_language(text)
    return detected, select_reply_language(detected, text)


def get_fixed_message(
    action: RouteAction,
    language: Language,
    text: str = "",
) -> Optional[str]:
    """Return the fixed user-facing message for ``action``, or ``None`` for ``retrieve``."""
    table = _MESSAGES_BY_ACTION.get(action)
    if table is None:
        return None
    reply_lang = select_reply_language(language, text)
    return table[reply_lang]
