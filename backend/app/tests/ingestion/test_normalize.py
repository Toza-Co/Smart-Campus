"""Unit tests for text normalization and language detection."""

from __future__ import annotations

from app.ingestion.normalize import detect_language, normalize_text


def test_removes_tatweel_and_harakat() -> None:
    # tatweel (U+0640), fatha (U+064E), damma (U+064F).
    text = "ب\u0640س\u064eم\u064f"
    normalized = normalize_text(text)
    assert normalized == "بسم"
    assert "\u0640" not in normalized
    assert "\u064e" not in normalized
    assert "\u064f" not in normalized


def test_nfkc_and_whitespace_collapsing() -> None:
    assert normalize_text("a   b\n\tc") == "a b c"
    # NFKC folds the fullwidth 'A' (U+FF21) to ASCII 'A'.
    assert normalize_text("\uff21bc") == "Abc"


def test_does_not_unify_teh_marbuta() -> None:
    assert normalize_text("مدرسة") != normalize_text("مدرسه")


def test_does_not_unify_alef_variants() -> None:
    assert normalize_text("أحمد") != normalize_text("احمد")


def test_normalize_does_not_change_original() -> None:
    text = "الطالـِبة"
    normalized = normalize_text(text)
    assert normalized != text
    assert "ـ" in text  # original retained
    assert text == "الطالـِبة"


def test_detect_language_english() -> None:
    assert detect_language("the quick brown fox jumps over the lazy dog") == "en"


def test_detect_language_arabic() -> None:
    assert detect_language("مرحبا بالعالم هذا نص عربي للتحقق من اللغة") == "ar"


def test_detect_language_mixed() -> None:
    assert detect_language("hello مرحبا world بالعالم test") == "mixed"


def test_detect_language_empty_defaults_to_en() -> None:
    assert detect_language("") == "en"
    assert detect_language("123 456 !!!") == "en"
