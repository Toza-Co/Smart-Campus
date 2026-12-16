"""Keyword-query builders and reciprocal-rank fusion for hybrid retrieval.

This module is deliberately free of database imports: the SQL arms live in
``scripts/hnsw_tuning.py`` (spike) and, when hybrid retrieval is adopted, in
:mod:`app.services.retrieval`.  Keeping the query construction here makes it
unit-testable without PostgreSQL.

The builders target the two identifiers that dense embeddings tend to blur:
course codes (``CSC 204`` / ``CSC204`` / ``COMM401``) and Arabic bylaw article
numbers (``مادة 15``, ``المادة 15``, ``Article 15``).  ``campus_knowledge``
writes the article heading as ``مادة )15(``; ``to_tsvector`` drops the
punctuation, so the phrase ``مادة <-> 15`` matches it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_CODE_RE = re.compile(r"\b([A-Z]{2,5})\s?(\d{3,4}[A-Z]?)\b", re.IGNORECASE)
_ARTICLE_RE = re.compile(
    r"(?:article|المادة|مادة)\s*\)?\s*([0-9٠-٩]{1,3})", re.IGNORECASE
)
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_WHITESPACE_RE = re.compile(r"\s+")


def normalise_identifiers(query: str) -> str:
    """Normalise Arabic-Indic digits in ``query`` to ASCII digits.

    The bylaws mix ``١٥`` and ``15``; tsquery and the relevance regexes only see
    the ASCII form, so callers normalise before building either.
    """
    return query.translate(_ARABIC_DIGITS)


def exact_term_variants(query: str) -> list[str]:
    """Return the identifier spellings that should be matched exactly.

    Course codes are expanded to their spaced and unspaced forms
    (``CSC 204`` -> ``CSC 204``, ``CSC204``).  Article references are expanded
    to the Arabic definite/indefinite and English forms.  Duplicates are
    removed while preserving first-seen order.
    """
    normalised = normalise_identifiers(query)
    variants: list[str] = []

    def _add(value: str) -> None:
        if value not in variants:
            variants.append(value)

    for match in _CODE_RE.finditer(normalised):
        prefix = match.group(1).upper()
        number = match.group(2).upper()
        _add(f"{prefix} {number}")
        _add(f"{prefix}{number}")

    for match in _ARTICLE_RE.finditer(normalised):
        number = match.group(1)
        _add(f"مادة {number}")
        _add(f"المادة {number}")
        _add(f"Article {number}")

    return variants


def _quote_for_websearch(value: str) -> str:
    """Collapse whitespace and drop double quotes from a phrase."""
    cleaned = _WHITESPACE_RE.sub(" ", value.replace('"', " ")).strip()
    if not cleaned:
        return ""
    return f'"{cleaned}"'


def build_fts_query(query: str) -> str:
    """Build a ``websearch_to_tsquery('simple', ...)`` expression.

    The raw (identifier-normalised) query is kept so free-text terms still
    contribute, and every exact variant is appended as a quoted phrase.  A
    quoted ``"CSC 204"`` becomes the phrase ``csc <-> 204`` in tsquery.
    """
    raw = _WHITESPACE_RE.sub(" ", normalise_identifiers(query)).strip()
    parts: list[str] = []
    if raw:
        parts.append(raw)
    for variant in exact_term_variants(query):
        quoted = _quote_for_websearch(variant)
        if quoted and quoted not in parts:
            parts.append(quoted)
    return " OR ".join(parts)


def reciprocal_rank_fusion(rankings: Sequence[Sequence[str]], k: int = 60) -> list[str]:
    """Fuse ranked chunk-id lists with reciprocal-rank fusion.

    ``score(d) = sum(1 / (k + rank))`` over every ranking that contains ``d``
    (ranks start at 1).  Ties break deterministically by ascending ``chunk_id``.
    """
    if k < 1:
        raise ValueError(f"k must be >= 1, got {k}")

    scores: dict[str, float] = {}
    for ranking in rankings:
        seen: set[str] = set()
        for rank, chunk_id in enumerate(ranking, start=1):
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))


def reciprocal_rank_fusion_scores(
    rankings: Sequence[Sequence[str]], k: int = 60
) -> dict[str, float]:
    """Return the fused score per chunk id (useful for diagnostics/tests)."""
    if k < 1:
        raise ValueError(f"k must be >= 1, got {k}")

    scores: dict[str, float] = {}
    for ranking in rankings:
        seen: set[str] = set()
        for rank, chunk_id in enumerate(ranking, start=1):
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return scores
