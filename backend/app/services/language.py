"""Single reply-language resolver for chat answers and fixed messages (Task 3.9).

Every place that decides which language a reply is written in (the advising,
internships and general system prompts, the not-found fallbacks, and the
router's fixed messages) calls :func:`resolve_reply_language`.

Resolution order:

1. **Explicit request** in the message wins ("answer in English",
   "reply in Arabic", "جاوب بالعربي", "جاوبني بالانجليزي", ...). A request for
   both languages, a negated request ("don't answer in English") or requests
   that disagree are ignored, and resolution continues.
2. **Letter count.** URLs, course codes (``CSC 381``, ``MATH202``), grade
   symbols (``A+``, ``CGPA``, ``INC``) and numbers are removed first, then
   Arabic-script letters are compared with Latin letters.
3. **The majority wins; ties and no letters go to English.** Latin-script
   Arabic (Arabizi, e.g. "ezay a2adem") counts as Latin, so it gets English.

:func:`app.ingestion.normalize.detect_language` is unrelated and unchanged: it
labels chunks and the router's ``language`` field.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import List, Literal, Optional, Set

ReplyLanguageCode = Literal["ar", "en"]
ReplyLanguageReason = Literal["explicit", "majority", "tie_english", "no_letters"]

LANGUAGE_NAMES: dict[str, str] = {"ar": "Arabic", "en": "English"}


@dataclass(frozen=True)
class ReplyLanguage:
    """Resolved reply language and the rule that decided it."""

    language: ReplyLanguageCode
    reason: ReplyLanguageReason

    @property
    def name(self) -> str:
        """English name of the language (``'Arabic'`` or ``'English'``)."""
        return LANGUAGE_NAMES[self.language]


# --------------------------------------------------------------------------- #
# Explicit requests
# --------------------------------------------------------------------------- #
_AR_DIACRITICS_RE = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")

_EN_VERBS = r"(?:answer|reply|respond|write|explain|speak|talk)"
_EN_NEG = r"(?P<neg>\b(?:don'?t|do\s+not|not|never)\s+)?"
_EN_LANG = r"(?P<lang>english|arabic)\b"
_EN_REQUEST_RES = (
    # "answer in English", "reply to me in Arabic", "please explain using English"
    re.compile(
        _EN_NEG + r"\b" + _EN_VERBS + r"(?:\s+(?:me|to\s+me))?\s+(?:in|using)\s+(?:the\s+)?" + _EN_LANG,
        re.IGNORECASE,
    ),
    # "use English"
    re.compile(_EN_NEG + r"\buse\s+(?:the\s+)?" + _EN_LANG, re.IGNORECASE),
    # "... in English please"
    re.compile(_EN_NEG + r"\bin\s+" + _EN_LANG + r"\s*,?\s*please\b", re.IGNORECASE),
)

# Arabic patterns run on text normalized by _normalize_arabic (no diacritics,
# alef/hamza variants -> ا, ى -> ي, ة -> ه).
_AR_B = r"(?<![ء-ي])"  # Arabic-letter word boundary (start)
_AR_E = r"(?![ء-ي])"  # Arabic-letter word boundary (end)
_AR_VERBS = (
    r"(?:جاوبني|جاوبنى|جاوب|اجبني|اجب|ردي|رد|اكتبلي|اكتب|اشرحلي|اشرح|كلمني|تكلم)"
)
_AR_ARABIC = r"(?:بالعربي|بالعربيه|باللغه العربيه|عربي)"
_AR_ENGLISH = r"(?:بالانجليزي|بالانجليزيه|بالانكليزي|بالانكليزيه|باللغه الانجليزيه|انجليزي)"
_AR_LANG = r"(?P<lang>" + _AR_ARABIC + r"|" + _AR_ENGLISH + r")"
_AR_NEG = r"(?P<neg>" + _AR_B + r"(?:لا|مش|ما)\s+)?"
_AR_REQUEST_RES = (
    # "جاوب بالعربي", "رد علي بالانجليزي", "اشرحلي من فضلك بالانجليزي"
    re.compile(
        _AR_NEG
        + _AR_B
        + _AR_VERBS
        + r"(?:\s+علي(?:ا|ه)?)?(?:\s+(?:من فضلك|لو سمحت))?\s+"
        + _AR_LANG
        + _AR_E
    ),
    # "باللغة العربية من فضلك"
    re.compile(
        _AR_NEG
        + _AR_B
        + r"(?P<lang>باللغه العربيه|باللغه الانجليزيه)\s+(?:من فضلك|لو سمحت)"
        + _AR_E
    ),
)

# A request for both languages ("in Arabic and English", "بالعربي والانجليزي").
_BOTH_RES = (
    re.compile(
        r"\b(?:english|arabic)\s*(?:and|or|&|/|,)\s*(?:in\s+)?(?:english|arabic)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:عربي|العربيه|انجليزي|الانجليزيه|انكليزي)\s*(?:و|او|/|،|,)\s*"
        r"(?:بال|ال)?(?:عربي|عربيه|انجليزي|انجليزيه|انكليزي)"
    ),
    re.compile(r"\bboth\s+languages\b", re.IGNORECASE),
    re.compile(r"(?:باللغتين|بلغتين)"),
)


def _normalize_arabic(text: str) -> str:
    text = _AR_DIACRITICS_RE.sub("", text)
    text = re.sub(r"[إأآٱ]", "ا", text)
    return text.replace("ى", "ي").replace("ة", "ه")


def _lang_from_token(token: str) -> ReplyLanguageCode:
    lowered = token.lower()
    if lowered == "english" or "انجليزي" in token or "انكليزي" in token:
        return "en"
    return "ar"


def detect_explicit_request(text: str) -> Optional[ReplyLanguageCode]:
    """Return the language explicitly requested in ``text``, or ``None``.

    ``None`` when there is no request, the request is negated, both languages
    are requested, or two requests disagree.
    """
    if not text:
        return None
    normalized = _normalize_arabic(text)
    if any(pattern.search(normalized) for pattern in _BOTH_RES):
        return None

    requested: Set[ReplyLanguageCode] = set()
    negated = False
    for pattern in (*_EN_REQUEST_RES, *_AR_REQUEST_RES):
        for match in pattern.finditer(normalized):
            if match.group("neg"):
                negated = True
                continue
            requested.add(_lang_from_token(match.group("lang")))
    if len(requested) != 1 or negated:
        return None
    return next(iter(requested))


# --------------------------------------------------------------------------- #
# Letter counting
# --------------------------------------------------------------------------- #
_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
# Course codes: 2-5 letters, optional space or hyphen, 3 digits (CSC 381, MATH202, CSEC-341).
_COURSE_CODE_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]{2,5}[\s-]?\d{3}[A-Za-z]?(?![0-9])")
# Grade and GPA symbols. Single letters are matched upper-case only.
_GRADE_WORD_RE = re.compile(r"(?<![A-Za-z])(?:CGPA|GPA|INC)(?![A-Za-z])", re.IGNORECASE)
_GRADE_LETTER_RE = re.compile(r"(?<![A-Za-z])(?:[A-D][+-]?|F|W|P)(?![A-Za-z+-])")
_NUMBER_RE = re.compile(r"[0-9٠-٩۰-۹]+(?:[.,][0-9٠-٩۰-۹]+)*")

# Arabic-script letters only (no digits, punctuation or diacritics).
_ARABIC_LETTER_RE = re.compile(
    r"[ؠ-ؿف-يٮٯٱ-ۓەۮۯ"
    r"ۺ-ۼۿݐ-ݿࢠ-ࣉﭐ-﷿ﹰ-ﻼ]"
)
_LATIN_LETTER_RE = re.compile(r"[A-Za-zÀ-ɏ]")


def strip_non_language_tokens(text: str) -> str:
    """Remove URLs, course codes, grade symbols and numbers before counting letters."""
    text = _URL_RE.sub(" ", text)
    text = _COURSE_CODE_RE.sub(" ", text)
    text = _GRADE_WORD_RE.sub(" ", text)
    text = _GRADE_LETTER_RE.sub(" ", text)
    return _NUMBER_RE.sub(" ", text)


def count_letters(text: str) -> tuple[int, int]:
    """Return ``(arabic_letters, latin_letters)`` after stripping non-language tokens."""
    cleaned = strip_non_language_tokens(text)
    return len(_ARABIC_LETTER_RE.findall(cleaned)), len(_LATIN_LETTER_RE.findall(cleaned))


def resolve_reply_language(text: str) -> ReplyLanguage:
    """Resolve the reply language for a user message (see module docstring)."""
    explicit = detect_explicit_request(text or "")
    if explicit is not None:
        return ReplyLanguage(language=explicit, reason="explicit")

    arabic, latin = count_letters(text or "")
    if arabic == 0 and latin == 0:
        return ReplyLanguage(language="en", reason="no_letters")
    if arabic > latin:
        return ReplyLanguage(language="ar", reason="majority")
    if latin > arabic:
        return ReplyLanguage(language="en", reason="majority")
    return ReplyLanguage(language="en", reason="tie_english")


def explicit_request_phrases() -> List[str]:
    """Human-readable list of the supported explicit-request forms (for docs)."""
    return [
        "<answer|reply|respond|write|explain|speak|talk> [me|to me] <in|using> <English|Arabic>",
        "use <English|Arabic>",
        "in <English|Arabic> please",
        "<جاوب|جاوبني|اجب|اجبني|رد|ردي|اكتب|اكتبلي|اشرح|اشرحلي|كلمني|تكلم> [علي] [من فضلك] "
        "<بالعربي|بالعربية|باللغة العربية|عربي|بالانجليزي|بالانجليزية|بالانكليزي|باللغة الانجليزية|انجليزي>",
        "<باللغة العربية|باللغة الانجليزية> <من فضلك|لو سمحت>",
    ]
