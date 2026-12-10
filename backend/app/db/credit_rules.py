"""Shared SQL rules for student credit figures.

One rule, used by every endpoint that reports in-progress credits (dashboard
and transcript), so the two can never disagree:

* a row is **credit-bearing** when ``credits > 0`` (no ``sub_type`` filter: a
  zero-credit LAB/TUT carries no weight, a LAB that does carry credits counts);
* a row is **in progress** when it has no grade yet (``grade IS NULL``).

GPA, earned credits, repeat replacement and transfer handling are NOT here:
they live in the views ``v_transcript`` / ``v_term_gpa``
(``scripts/repeatable/R002_views.sql``).
"""

from __future__ import annotations


def in_progress_credit_sql(alias: str) -> str:
    """SQL predicate for an ungraded, credit-bearing row of ``alias``.

    ``alias`` is a table alias of ``enrollments`` or ``v_transcript`` (both
    expose ``grade`` and ``credits``), e.g. ``in_progress_credit_sql("e")``.
    """
    if not alias.isidentifier():
        raise ValueError(f"invalid SQL alias: {alias!r}")
    return f"({alias}.grade IS NULL AND {alias}.credits > 0)"
