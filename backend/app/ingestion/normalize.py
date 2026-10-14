"""Text normalization and language detection for the ingestion pipeline.

The functions in this module are applied to the text that gets *embedded*
only. The ``content`` column stored in ``campus_knowledge`` always keeps the
original, unmodified text; see :mod:`app.ingestion.chunker` and
:mod:`app.ingestion.run`.

Normalization is explicitly Unicode-safe and preserves Arabic meaning:

* ``unicodedata.normalize("NFKC", ...)`` folds compatibility characters.
* The Arabic tatweel (``\u0640``, ``ـ``) is removed.
* Arabic *harakat* diacritics (``\u064b``-``\u065f`` and friends) are removed.

We deliberately do **not** unify alef / yeh / teh-marbuta variants, because
doing so can change meaning (e.g. ``مقابلة`` vs ``مقابله``).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

Language = Literal["ar", "en", "mixed"]

# Arabic script blocks: Arabic, Arabic Supplement, Arabic Extended-A, Arabic
# Presentation Forms-A/B. Same coverage used elsewhere in the codebase.
_ARABIC_RE = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)
# Arabic tatweel / kashida (connects letters, purely decorative).
_TATWEEL_RE = re.compile(r"\u0640")
# Arabic diacritics (harakat) plus Qur'anic annotation marks and the superscript
# alef. Deliberately excludes alef/yeh/teh-marbuta variants.
_DIACRITICS_RE = re.compile(
    "[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06dc"
    "\u06df-\u06e4\u06e7\u06e8\u06ea-\u06ed]"
)
# Collapse any run of whitespace (spaces, tabs, newlines) to a single space.
_WHITESPACE_RE = re.compile(r"\s+")
# Latin letters used for language detection.
_LATIN_RE = re.compile(r"[a-zA-Z]")


def normalize_text(text: str) -> str:
    """Return the normalized form of ``text`` used for embedding.

    The original text is never mutated by this function; it returns a new
    string that is safe to pass to the embedding model (Arabic + English).
    """
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = _TATWEEL_RE.sub("", normalized)
    normalized = _DIACRITICS_RE.sub("", normalized)
    normalized = _WHITESPACE_RE.sub(" ", normalized)
    return normalized.strip()


def detect_language(text: str) -> Language:
    """Classify ``text`` as ``'ar'``, ``'en'`` or ``'mixed'``.

    Classification is based on the ratio of Arabic-script characters to Latin
    characters, which is robust for Arabic, English and mixed bilingual text.
    """
    arabic_count = len(_ARABIC_RE.findall(text))
    latin_count = len(_LATIN_RE.findall(text))
    total = arabic_count + latin_count
    if total == 0:
        return "en"
    arabic_ratio = arabic_count / total
    if arabic_ratio >= 0.8:
        return "ar"
    if arabic_ratio <= 0.2:
        return "en"
    return "mixed"
