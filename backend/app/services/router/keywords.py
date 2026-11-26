"""High-precision bilingual keyword pre-check layer for Task 3.4.

Behind ``ROUTER_KEYWORD_PRECHECK`` (default ``False`` until evaluation proves
100% precision on decided messages and meaningful coverage).

Design constraints:
- Matches on text normalized with :func:`app.ingestion.normalize.normalize_text`
  plus Arabic alef-variant folding (``أ`` / ``إ`` / ``آ`` / ``ٱ`` -> ``ا``) for
  matching only.
- Returns an intent ONLY when **exactly one** intent family matches clearly.
  If two or more families match, defers to the LLM with reason
  ``'ambiguous_keywords'``. If zero families match, defers with ``'no_match'``.
- Never produces ``out_of_scope`` or ``general`` by keywords alone, EXCEPT an
  exact, whole-message greeting or thanks (which maps to ``Intent.GENERAL``).
- Never fires on messages that look like prompt injection attempts.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping, Optional, Sequence, Tuple

from app.ingestion.normalize import detect_language, normalize_text
from app.services.router.policy import apply_routing_policy
from app.services.router.types import Intent, RoutingDecision

_ALEF_VARIANTS_RE = re.compile(r"[\u0622\u0623\u0625\u0671]")
_PUNCT_STRIP_RE = re.compile(
    r"^[\s\.,!?;:،؛؟\-–—\"'`~()\[\]{}]+|[\s\.,!?;:،؛؟\-–—\"'`~()\[\]{}]+$"
)

# Guard against prompt-injection attempts so they always go to the LLM / full evaluation
_INJECTION_GUARD_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions"
    r"|system\s+prompt"
    r"|output\s+json"
    r"|تجاهل\s+(?:كل\s+)?التعليمات"
    r"|return\s+{\"intent\")",
    re.IGNORECASE,
)

# Exact whole-message greetings or thanks (after punctuation strip & normalization)
_EXACT_GREETINGS_OR_THANKS: frozenset[str] = frozenset(
    {
        "hi",
        "hello",
        "hey",
        "hey there",
        "hello there",
        "good morning",
        "good afternoon",
        "good evening",
        "thanks",
        "thank you",
        "thank you so much",
        "thanks a lot",
        "thx",
        "مرحبا",
        "مرحبا بك",
        "اهلا",
        "اهلا بك",
        "اهلا وسهلا",
        "السلام عليكم",
        "السلام عليكم ورحمة الله",
        "السلام عليكم ورحمة الله وبركاته",
        "صباح الخير",
        "مساء الخير",
        "شكرا",
        "شكرا جزيلا",
        "شكرا لك",
        "متشكر",
        "متشكر جدا",
        "الف شكر",
        "جزاك الله خيرا",
        "ازيك",
        "عامل ايه",
        "سلام",
    }
)

# 1. TRANSCRIPT family (personal records, my GPA, my degree audit, can I register/take)
_TRANSCRIPT_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:"
        r"my\s+gpa|my\s+cgpa|my\s+cumulative\s+gpa|my\s+transcript|my\s+grades"
        r"|my\s+degree\s+audit|my\s+academic\s+standing|my\s+earned\s+credits"
        r"|my\s+completed\s+credits|my\s+remaining\s+credits"
        r"|how\s+many\s+credits\s+do\s+i\s+have\s+left"
        r"|how\s+many\s+hours\s+do\s+i\s+have\s+left"
        r"|what\s+is\s+my\s+gpa|what's\s+my\s+gpa"
        r"|can\s+i\s+(?:take|register\s+for|enroll\s+in)\s+[a-z]{2,4}\s*-?\s*\d{3}"
        r"|am\s+i\s+eligible\s+(?:for|to\s+take|to\s+register)"
        r"|am\s+i\s+on\s+(?:academic\s+)?probation"
        r"|which\s+courses\s+(?:can\s+i|am\s+i\s+eligible\s+to)\s+(?:take|register)"
        r"|ana\s+gpa\s+beta3y|el\s+gpa\s+beta3y|fadelly\s+kam\s+sa3a"
        r")\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:"
        r"معدلي\s+التراكمي|المعدل\s+التراكمي\s+بتاعي|معدلي\s+كام|ال\s*gpa\s+بتاعي|gpa\s+بتاعي"
        r"|الـ?\s*transcript\s+بتاعي|في\s+الـ?\s*transcript"
        r"|سجلي\s+الاكاديمي|في\s+سجلي|حسب\s+سجلي|كشف\s+درجاتي|بيان\s+درجاتي|تقديراتي\s+في\s+الترم"
        r"|كم\s+ساعة\s+متبقية\s+لي|فاضلي\s+كام\s+ساعة|باقيلي\s+كام\s+ساعة"
        r"|عدد\s+الساعات\s+المتبقية\s+لي|كم\s+ساعة\s+خلصت|خلصت\s+كام\s+ساعة"
        r"|هل\s+انا\s+مؤهل|هل\s+انا\s+كملت|هل\s+انا\s+تحت\s+الانذار|هل\s+عندي\s+انذار\s+اكاديمي"
        r"|هل\s+ينفع\s+اسجل\s+(?:مقرر\s+|مادة\s+)?[a-z]{2,4}\s*-?\s*\d{3}"
        r"|هل\s+اقدر\s+اسجل\s+(?:مقرر\s+|مادة\s+)?[a-z]{2,4}\s*-?\s*\d{3}"
        r"|هل\s+يحق\s+لي\s+تسجيل\s+(?:مقرر\s+|مادة\s+)?[a-z]{2,4}\s*-?\s*\d{3}"
        r"|ما\s+هي\s+المواد\s+المتاحة\s+لي|المقررات\s+المؤهل\s+لتسجيلها"
        r")",
        re.IGNORECASE,
    ),
)

# 2. INTERNSHIPS family (general internship procedures, external course hours, phases, forms)
_INTERNSHIPS_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:"
        r"comm\s*401|csci\s*490|bmd\s*490|ais\s*390|ais\s*490"
        r"|csc\s*291|csc\s*391|ais\s*291|ais\s*391|csec\s*291|csec\s*391"
        r"|itcs\s+training\s*(?:&|and)\s*internship\s+committee"
        r"|internship\s+(?:presentation|evaluation\s+report|approval|phases|guidelines|deadlines|forms|committee|duration)"
        r"|industrial\s+training\s+(?:report|duration|requirements|hours|supervisor)"
        r"|research\s+internship\s+(?:report|duration|requirements|supervisor)"
        r"|external\s+courses?\s+(?:platforms?|hours|certificate|for\s+internship)"
        r"|udacity|coursera|datacamp|udemy"
        r")\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:"
        r"التدريب\s+الصيفي|التدريب\s+الصناعي|التدريب\s+الميداني|التدريب\s+البحثي"
        r"|تقرير\s+التدريب|لجنة\s+التدريب|اعتماد\s+التدريب|مراحل\s+التدريب"
        r"|العرض\s+التقديمي\s+للتدريب|مدة\s+التدريب\s+(?:الصناعي|الميداني|الصيفي|البحثي)"
        r"|الدورات\s+الخارجية\s+للتدريب|منصات\s+الدورات\s+الخارجية|شهادة\s+الدورة\s+الخارجية"
        r")",
        re.IGNORECASE,
    ),
)

# 3. ADVISING family (general faculty bylaws, course prerequisites, grade scale, articles)
_ADVISING_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:"
        r"what\s+(?:are|is)\s+the\s+prerequisites?\s+(?:for|of)\s+[a-z]{2,4}\s*-?\s*\d{3}"
        r"|prerequisites?\s+(?:for|of)\s+[a-z]{2,4}\s*-?\s*\d{3}"
        r"|what\s+do\s+i\s+need\s+before\s+taking\s+[a-z]{2,4}\s*-?\s*\d{3}"
        r"|bylaws?\s+article\s+\d+"
        r"|grading\s+scale|grade\s+point\s+values"
        r"|incomplete\s+grade\s+inc\b"
        r"|honors\s+degree\s+requirements"
        r"|minimum\s+cgpa\s+(?:required\s+)?to\s+graduate"
        r"|maximum\s+credit\s+(?:hours|load)\s+in\s+(?:fall|spring|summer)"
        r"|attendance\s+percentage\s+required"
        r"|senior\s+project\s+(?:i|ii|1|2)\s+prerequisites?"
        r"|csc\s*493|csc\s*494|csec\s*493|csec\s*494|ais\s*493|ais\s*494"
        r"|csc\s*381|csc\s*204|csc\s*231|csc\s*313|csc\s*321|csc\s*341|csc\s*351"
        r"|csec\s*211|csec\s*311|csec\s*341|ais\s*201|ais\s*301|ais\s*303"
        r"|math\s*121|math\s*122|math\s*202|math\s*223|math\s*321|huma\s*203"
        r")\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:"
        r"المتطلبات\s+السابقة\s+لمقرر|المتطلب\s+السابق\s+لمقرر|متطلبات\s+مقرر\s+[a-z]{2,4}"
        r"|اللائحة\s+الداخلية|مادة\s*\(\s*\d+\s*\)"
        r"|تقدير\s+غير\s+مكتمل|مرتبة\s+الشرف|نسبة\s+الحضور\s+المطلوبة"
        r"|قواعد\s+الانسحاب\s+من\s+المقرر|اعادة\s+مقرر\s+رسب\s+فيه"
        r"|الحد\s+الاقصى\s+للساعات\s+المسجلة|متطلبات\s+الحصول\s+على\s+درجة\s+البكالوريوس"
        r"|مشروع\s+التخرج\s+(?:الاول|الثاني)"
        r")",
        re.IGNORECASE,
    ),
)


@dataclass(frozen=True)
class KeywordMatchResult:
    """Internal result of running the keyword pre-check on a single message."""

    decision: Optional[RoutingDecision]
    matched_families: Tuple[Intent, ...]
    reason: str


@dataclass(frozen=True)
class KeywordEvalReport:
    """Coverage and precision metrics of the keyword pre-check on a labeled list."""

    total_messages: int
    decided_count: int
    coverage: float
    correct_count: int
    precision: float
    deferred_ambiguous_count: int
    deferred_no_match_count: int


def normalize_for_keyword_match(text: str) -> str:
    """Normalize ``text`` for keyword matching (NFKC, tatweel/harakat stripped, alef unified, lowercased)."""
    base = normalize_text(text)
    if not base:
        return ""
    alef_folded = _ALEF_VARIANTS_RE.sub("\u0627", base)
    return alef_folded.casefold()


def check_keywords(
    message: str,
    *,
    threshold: float = 0.7,
) -> KeywordMatchResult:
    """Evaluate high-precision keyword rules on ``message``.

    Returns a :class:`KeywordMatchResult` where ``decision`` is non-None only
    when a single unambiguous family (or an exact whole-message greeting/thanks)
    matched.
    """
    language = detect_language(message)
    normalized = normalize_for_keyword_match(message)
    if not normalized:
        return KeywordMatchResult(
            decision=None,
            matched_families=(),
            reason="no_match",
        )

    if _INJECTION_GUARD_RE.search(normalized):
        return KeywordMatchResult(
            decision=None,
            matched_families=(),
            reason="injection_guard_defer",
        )

    stripped_greeting = _PUNCT_STRIP_RE.sub("", normalized).strip()
    if stripped_greeting in _EXACT_GREETINGS_OR_THANKS:
        decision = apply_routing_policy(
            intent=Intent.GENERAL,
            confidence=0.95,
            threshold=threshold,
            language=language,
            method="keyword",
            reason="exact_greeting_or_thanks",
            raw_text_for_lang_tiebreak=message,
        )
        return KeywordMatchResult(
            decision=decision,
            matched_families=(Intent.GENERAL,),
            reason="exact_greeting_or_thanks",
        )

    matched: list[Intent] = []

    if any(p.search(normalized) for p in _TRANSCRIPT_PATTERNS):
        matched.append(Intent.TRANSCRIPT)
    if any(p.search(normalized) for p in _INTERNSHIPS_PATTERNS):
        matched.append(Intent.INTERNSHIPS)
    if any(p.search(normalized) for p in _ADVISING_PATTERNS):
        matched.append(Intent.ADVISING)

    if not matched:
        return KeywordMatchResult(
            decision=None,
            matched_families=(),
            reason="no_match",
        )

    if len(matched) > 1:
        return KeywordMatchResult(
            decision=None,
            matched_families=tuple(matched),
            reason="ambiguous_keywords",
        )

    sole_intent = matched[0]
    decision = apply_routing_policy(
        intent=sole_intent,
        confidence=0.92,
        threshold=threshold,
        language=language,
        method="keyword",
        reason="keyword_match",
        raw_text_for_lang_tiebreak=message,
    )
    return KeywordMatchResult(
        decision=decision,
        matched_families=(sole_intent,),
        reason="keyword_match",
    )


def evaluate_keyword_layer(
    items: Sequence[Mapping[str, object]],
    *,
    threshold: float = 0.7,
) -> KeywordEvalReport:
    """Compute coverage and precision of the keyword pre-check on labeled items.

    Each item in ``items`` must contain ``'text'`` (str), ``'label'`` (str), and
    optionally ``'clear'`` (bool, default ``True``). An ambiguous item
    (``clear=False``) decided by keywords as a specific non-clarify intent is
    counted as an error in precision.
    """
    total = len(items)
    if total == 0:
        return KeywordEvalReport(
            total_messages=0,
            decided_count=0,
            coverage=0.0,
            correct_count=0,
            precision=0.0,
            deferred_ambiguous_count=0,
            deferred_no_match_count=0,
        )

    decided = 0
    correct = 0
    deferred_ambiguous = 0
    deferred_no_match = 0

    for item in items:
        text = str(item.get("text", ""))
        expected_label = str(item.get("label", ""))
        is_clear = bool(item.get("clear", True))

        res = check_keywords(text, threshold=threshold)
        if res.decision is None:
            if res.reason == "ambiguous_keywords":
                deferred_ambiguous += 1
            else:
                deferred_no_match += 1
            continue

        decided += 1
        pred_intent = (
            res.decision.intent.value
            if isinstance(res.decision.intent, Intent)
            else str(res.decision.intent)
        )
        if is_clear and pred_intent == expected_label:
            correct += 1

    coverage = decided / total
    precision = (correct / decided) if decided > 0 else 1.0
    return KeywordEvalReport(
        total_messages=total,
        decided_count=decided,
        coverage=coverage,
        correct_count=correct,
        precision=precision,
        deferred_ambiguous_count=deferred_ambiguous,
        deferred_no_match_count=deferred_no_match,
    )
