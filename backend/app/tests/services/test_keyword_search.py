"""Unit tests for keyword-query builders and reciprocal-rank fusion (no DB)."""

from __future__ import annotations

import pytest

from app.services.keyword_search import (
    build_fts_query,
    exact_term_variants,
    normalise_identifiers,
    reciprocal_rank_fusion,
    reciprocal_rank_fusion_scores,
)


def test_normalise_arabic_indic_digits() -> None:
    assert normalise_identifiers("مادة ١٥") == "مادة 15"
    assert normalise_identifiers("٢٠٢٤-٢٠٢٥") == "2024-2025"
    assert normalise_identifiers("CSC 204") == "CSC 204"


def test_course_code_expands_to_spaced_and_unspaced_variants() -> None:
    assert exact_term_variants("CSC 204") == ["CSC 204", "CSC204"]
    assert exact_term_variants("What are the prerequisites for CSC 204?") == [
        "CSC 204",
        "CSC204",
    ]
    assert exact_term_variants("COMM401") == ["COMM 401", "COMM401"]
    assert exact_term_variants("csc204") == ["CSC 204", "CSC204"]


def test_article_variants_include_arabic_and_english_forms() -> None:
    assert exact_term_variants("مادة 15") == [
        "مادة 15",
        "المادة 15",
        "Article 15",
    ]
    # Arabic-Indic digits are normalised before building the variants.
    assert exact_term_variants("مادة ١٥") == [
        "مادة 15",
        "المادة 15",
        "Article 15",
    ]
    assert exact_term_variants("What does Article 15 say?") == [
        "مادة 15",
        "المادة 15",
        "Article 15",
    ]


def test_exact_term_variants_deduplicate_and_keep_order() -> None:
    variants = exact_term_variants("CSC 204 and CSC204")
    assert variants == ["CSC 204", "CSC204"]


def test_build_fts_query_keeps_raw_query_and_quotes_variants() -> None:
    query = build_fts_query("What are the prerequisites for CSC 204?")
    assert query.startswith("What are the prerequisites for CSC 204?")
    assert ' OR "CSC 204"' in query
    assert ' OR "CSC204"' in query

    arabic = build_fts_query("ماذا تقول المادة ١٥؟")
    assert "ماذا تقول المادة 15؟" in arabic
    assert '"مادة 15"' in arabic
    assert '"المادة 15"' in arabic
    assert '"Article 15"' in arabic


def test_reciprocal_rank_fusion_orders_by_score_then_chunk_id() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["b", "a", "d"]], k=60)
    assert fused == ["a", "b", "c", "d"]

    scores = reciprocal_rank_fusion_scores([["a", "b", "c"], ["b", "a", "d"]], k=60)
    assert scores["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["c"] == pytest.approx(1 / 63)


def test_reciprocal_rank_fusion_deduplicates_within_one_ranking() -> None:
    scores = reciprocal_rank_fusion_scores([["a", "a", "b"]], k=60)
    assert scores["a"] == pytest.approx(1 / 61)
    assert scores["b"] == pytest.approx(1 / 63)


def test_reciprocal_rank_fusion_k_changes_scores_not_order() -> None:
    rankings = [["a", "b"], ["b", "a"]]
    assert reciprocal_rank_fusion(rankings, k=1) == ["a", "b"]
    assert reciprocal_rank_fusion(rankings, k=1000) == ["a", "b"]
    assert reciprocal_rank_fusion_scores(rankings, k=1)["a"] > (
        reciprocal_rank_fusion_scores(rankings, k=1000)["a"]
    )


def test_reciprocal_rank_fusion_rejects_invalid_k() -> None:
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([["a"]], k=0)


def test_build_fts_query_handles_empty_and_quote_characters() -> None:
    assert build_fts_query("") == ""
    # A quote inside a generated variant is removed rather than emitted raw.
    query = build_fts_query('CSC "204"')
    assert '""' not in query
