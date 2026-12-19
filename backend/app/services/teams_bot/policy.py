"""Pure message rules for the Teams bot: what to ignore, what to say.

Nothing here talks to Teams, the database or the LLM, so every rule can be
tested on plain :class:`~microsoft_agents.activity.Activity` objects.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Optional, Sequence

from microsoft_agents.activity import Activity, ActivityTypes, RoleTypes

from app.schemas.chat import Citation
from app.services.language import ReplyLanguageCode, resolve_reply_language

# Teams gives bot accounts ids starting with "28:" (users are "29:").
_TEAMS_BOT_ID_PREFIX = "28:"
_AT_TAG_RE = re.compile(r"<at>(?P<name>.*?)</at>", re.IGNORECASE | re.DOTALL)
_SPACE_RE = re.compile(r"\s+")
_STUDENT_ID_RE = re.compile(r"(?<!\d)\d{6}(\d{3})(?!\d)")

IgnoreReason = Literal[
    "not_message",
    "no_sender",
    "from_self",
    "from_bot",
    "no_conversation",
]


def ignore_reason(activity: Activity) -> Optional[IgnoreReason]:
    """Return why the bot must stay silent for ``activity``, or ``None``.

    Only plain ``message`` activities are answered. Edits (``messageUpdate``),
    deletions (``messageDelete``), reactions (``messageReaction``) and system
    or event activities (``conversationUpdate``, ``installationUpdate``,
    ``event``, ``invoke``, ``typing``, ...) are ignored, as is anything written
    by this bot or any other bot, to avoid reply loops.
    """
    if activity.type != ActivityTypes.message:
        return "not_message"
    sender = activity.from_property
    if sender is None or not sender.id:
        return "no_sender"
    recipient = activity.recipient
    if recipient is not None and recipient.id and sender.id == recipient.id:
        return "from_self"
    if (sender.role or "").lower() == RoleTypes.agent.value or sender.id.startswith(
        _TEAMS_BOT_ID_PREFIX
    ):
        return "from_bot"
    if activity.conversation is None or not activity.conversation.id:
        return "no_conversation"
    return None


def question_text(activity: Activity) -> str:
    """Return the user's question with the bot's own @mention removed.

    Works on a copy so the incoming activity is left as Teams sent it. Other
    people's mentions are kept as their plain names. Attachments (Teams adds a
    ``text/html`` copy of every channel message) are never read.
    """
    work = activity.model_copy(deep=True)
    text = work.remove_recipient_mention() if work.recipient else (work.text or "")
    bot_name = (work.recipient.name or "").strip() if work.recipient else ""

    def _drop_bot_tag(match: "re.Match[str]") -> str:
        name = match.group("name").strip()
        return "" if bot_name and name.lower() == bot_name.lower() else name

    text = _AT_TAG_RE.sub(_drop_bot_tag, text)
    return _SPACE_RE.sub(" ", text).strip()


def mask_ids(text: str) -> str:
    """Mask every 9-digit id, keeping only its last three digits."""
    return _STUDENT_ID_RE.sub(lambda m: "******" + m.group(1), text)


def reply_language(text: str) -> ReplyLanguageCode:
    """Reply language from the Task 3.9 rules (English when there is no text)."""
    return resolve_reply_language(text).language


# --------------------------------------------------------------------------- #
# Fixed replies (no LLM call)
# --------------------------------------------------------------------------- #
_HELP = {
    "en": (
        "Hi! Ask me a question about internships or the internship "
        'regulations, for example: "How many hours is the summer internship?"'
    ),
    "ar": (
        "مرحبًا! اسألني عن التدريب الميداني أو لوائح التدريب، مثلًا: "
        '"كم عدد ساعات التدريب الصيفي؟"'
    ),
}
_TOO_LONG = {
    "en": (
        "Your question is too long. Please shorten it to under {limit:,} "
        "characters and send it again."
    ),
    "ar": "سؤالك طويل جدًا. يرجى اختصاره إلى أقل من {limit:,} حرف وإرساله مرة أخرى.",
}
_RATE_LIMITED = {
    "en": "Please wait a moment before asking another question.",
    "ar": "يرجى الانتظار لحظة قبل طرح سؤال آخر.",
}
_ACK = {
    "en": "Looking that up in the official documents, one moment...",
    "ar": "جارٍ البحث في الوثائق الرسمية، لحظة من فضلك...",
}
_FALLBACK = {
    "en": "Sorry, the assistant cannot answer right now. {hours}",
    "ar": "عذرًا، لا يستطيع المساعد الإجابة الآن. {hours}",
}
_GUIDELINES = {
    "en": "Official guidelines: {url}",
    "ar": "الإرشادات الرسمية: {url}",
}
_SOURCES = {"en": "Sources:", "ar": "المصادر:"}


def help_message(language: ReplyLanguageCode = "en") -> str:
    return _HELP[language]


def too_long_message(limit: int, language: ReplyLanguageCode = "en") -> str:
    return _TOO_LONG[language].format(limit=limit)


def rate_limited_message(language: ReplyLanguageCode = "en") -> str:
    return _RATE_LIMITED[language]


def ack_message(language: ReplyLanguageCode = "en") -> str:
    return _ACK[language]


def fallback_message(
    hours_text: str, guidelines_url: str, language: ReplyLanguageCode = "en"
) -> str:
    """Fixed reply when the LLM is unavailable, slow or failing.

    Built only from the two settings: never a server URL, a key or
    exception text.
    """
    text = _FALLBACK[language].format(hours=hours_text.strip()).strip()
    url = guidelines_url.strip()
    if url:
        text += "\n" + _GUIDELINES[language].format(url=url)
    return text


# --------------------------------------------------------------------------- #
# Answer formatting
# --------------------------------------------------------------------------- #
def source_lines(citations: Sequence[Citation]) -> list[str]:
    """Short ``- file, section`` lines in citation order, duplicates removed."""
    lines: list[str] = []
    for citation in citations:
        label = citation.source_file.strip()
        section = (citation.section or "").strip()
        if section:
            label = f"{label}, {section}"
        line = f"- {label}"
        if label and line not in lines:
            lines.append(line)
    return lines


def format_answer(
    text: str, citations: Sequence[Citation], language: ReplyLanguageCode = "en"
) -> str:
    """Plain-text answer followed by its sources (no snippets).

    With no citations the orchestrator's own text is sent unchanged: for a
    question the documents do not cover it already says the answer is not in
    the official documents.
    """
    body = text.strip()
    lines = source_lines(citations)
    if not lines:
        return body
    return body + "\n\n" + _SOURCES[language] + "\n" + "\n".join(lines)


@dataclass(frozen=True)
class FixedReply:
    """A reply decided without the LLM."""

    outcome: str
    text: str
