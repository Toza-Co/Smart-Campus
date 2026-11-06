"""Parse one PREREQUISITE table cell into AND-of-OR groups (CNF).

OVERVIEW
--------
The bylaws tables have a free-text "Prerequisite" column, for example
"CSC 204 Data Structures and Algorithms, MATH 202 Probability and Statistics".
This module turns one such cell into structured data:

    * groups of course edges (AND of OR groups) -> stored as
      ``prerequisite_groups`` / ``course_prerequisites``
    * conditions that are not course edges (class standing, credit-hour minimum,
      non-course alternatives) -> stored as ``course_prerequisite_conditions``

It is pure (no I/O, no database). ``app.ingestion.load_academic`` calls
``parse_prerequisites`` for every course row, and ``app.services.eligibility``
evaluates the resulting groups.

OUTPUT MODEL
------------
    A and B          -> two groups:  [A], [B]          (every group must pass)
    A or B           -> one group:   [A, B]            (any edge in a group passes)
    A and (B or C)   -> two groups:  [A], [B, C]

Cells are read left to right with no parentheses, so a mix such as
"A and B or C" is treated as (A and B) OR C and distributed into CNF:
[A, C], [B, C]. These cells are flagged ``mixed-and-or`` for human review.

HOW PARSING WORKS (``parse_prerequisites``)
-------------------------------------------
1. Normalise the text (NFKC, collapse whitespace). Empty cells and
   "None", "N/A", "-", "nil" return an empty result.
2. Read class standing ("Junior Standing") and credit minimums
   ("87 Credit Hours") anywhere in the cell.
3. Find every course code with ``_CODE_RE`` (``CSC 103`` or ``CSC103``).
   If there are none, the cell is non-course text: it is kept whole in
   ``non_course_text`` (unless it is only a standing or credit condition).
4. Look only at the TAIL of the text after each code, up to the next code, to
   decide how it joins the next code. Words inside course titles
   ("Data Structures and Algorithms") are never mistaken for connectors.

   Connector at the end of a code's text:
       ","  ";"  "and"  "&"   -> AND
       "or"                   -> OR
       nothing                -> implicit AND (two codes, no delimiter)

5. "or concurrent" after a code marks that edge as ``corequisite`` (completed OR
   taken in the same term). The phrase is removed before the connector is read,
   so it is not mistaken for an OR between courses.
6. On the last code, a trailing "or High School certificate / equivalent /
   instructor permission / consent / approval" is split off into
   ``non_course_alternative``.
7. Build OR-of-AND terms, convert to CNF with ``_to_cnf``, and drop duplicate
   and redundant groups (a group that is a superset of another adds nothing).

NOTES (``ParsedPrereq.notes``)
------------------------------
    implicit-and             two codes with no delimiter between them
    mixed-and-or             "and" and "or" mixed, distributed into CNF
    or-concurrent            at least one corequisite edge
    non-course-alternative   trailing "or High School ... / equivalent"
    placeholder              cell holds a slot such as "CSC 3xx"

``load_academic`` raises a review issue for every note except ``or-concurrent``.

DATA TYPES
----------
    PrereqRef      one edge: course code and type ('prerequisite' | 'corequisite')
    ParsedPrereq   result: raw text, groups, min_standing, min_credits,
                   non_course_alternative, non_course_text, notes, and
                   ``group_codes()`` which returns the groups as plain code lists

FUNCTION GUIDE
--------------
Public
    parse_prerequisites  cell text -> ParsedPrereq
    normalize_code       'CSC103' or 'CSC  103' -> 'CSC 103'
    is_placeholder_code  True for slots such as 'CSC 3xx', 'CSC/AIS 4xx'

Private
    _tail_connector      read "and" / "or" / "implicit" from the end of a segment
    _to_cnf              OR of AND-terms -> AND of OR groups, deduplicated

LIMITS
------
* No parentheses support, so "A and (B or C)" is not recognised as written.
  Cells like that are read left to right.
* Course codes are 2-5 capital letters plus 3-4 digits and an optional single
  suffix letter (``MATH211I``). Other formats are treated as plain text. Codes
  keep the spelling found in the source; ``app.services.course_codes`` groups
  spelling variants into one course later. A slashed cell ("HUMA001/101") is only
  recognised by ``normalize_code``, not inside prerequisite text.
* "or concurrent" applies to the code whose text contains it.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from dataclasses import dataclass

from app.services.course_codes import canonical_code, parse_course_code

_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9/])([A-Z]{2,5})\s*(\d{3,4})([A-Z])?(?![A-Za-z0-9])"
)
_PLACEHOLDER_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2,5}(?:/[A-Z]{2,5})*\s?\d[xX]{2}(?![A-Za-z0-9])"
)
_EMPTY_RE = re.compile(r"(?:none|n/?a|nil|-+|[–—]+)\.?", re.IGNORECASE)
_STANDING_RE = re.compile(
    r"\b(freshman|sophomore|junior|senior)\s+(?:standing|level|status)\b", re.IGNORECASE
)
_CREDITS_RE = re.compile(r"\b(\d{1,3})\s+credit\s+hours?\b", re.IGNORECASE)
_CONCURRENT_RE = re.compile(
    r"\(?\s*\bor\s+concurrent(?:ly)?(?:\s+(?:registration|enrol+ment))?\s*\)?",
    re.IGNORECASE,
)
_ALT_RE = re.compile(
    r"\bor\s+(?P<alt>(?:high\s+school|equivalent|instructor|permission|consent|approval)\b.*)$",
    re.IGNORECASE,
)
_WORD_CONNECTOR_RE = re.compile(r"\b(and|or)$", re.IGNORECASE)


@dataclass(frozen=True)
class PrereqRef:
    code: str
    type: str = "prerequisite"  # 'corequisite' means completed or concurrent


@dataclass(frozen=True)
class ParsedPrereq:
    raw: str = ""
    groups: tuple[tuple[PrereqRef, ...], ...] = ()  # AND of OR groups
    min_standing: str | None = None  # Freshman | Sophomore | Junior | Senior
    min_credits: int | None = None
    non_course_alternative: str | None = (
        None  # e.g. "High School certificate or equivalent"
    )
    non_course_text: str | None = None  # whole cell when it holds no course code
    notes: tuple[
        str, ...
    ] = ()  # implicit-and, mixed-and-or, or-concurrent, placeholder

    def group_codes(self) -> list[list[str]]:
        return [[r.code for r in g] for g in self.groups]


def normalize_code(code: str) -> str:
    """'CSC103', 'CSC  103' or 'MATH211I' -> the canonical code spelling.

    Delegates to ``app.services.course_codes`` first, so slashed cells
    ("HUMA001/101" -> "HUMA 001") are reduced to their first code. Spelling is
    preserved: ``CSCI 205`` stays ``CSCI 205`` and is linked to ``CSC 205`` by
    course identity later. A cell that holds a code followed by a title
    ("CSC 103 Fundamentals") still yields the code.
    """
    parsed = parse_course_code(code)
    if parsed:
        return parsed.code
    m = _CODE_RE.search(code.strip())
    return (
        canonical_code(m.group(1), m.group(2), m.group(3) or "")
        if m
        else code.strip()
    )


def is_placeholder_code(code: str) -> bool:
    """True for plan-table slots such as 'CSC 3xx', 'HUMA 2xx', 'CSC/AIS 4xx'."""
    return bool(_PLACEHOLDER_RE.fullmatch(code.strip()))


def _tail_connector(segment: str) -> str:
    tail = segment.rstrip()
    if tail.endswith((",", ";", "&")):
        return "and"
    m = _WORD_CONNECTOR_RE.search(tail)
    return m.group(1).lower() if m else "implicit"


def _to_cnf(terms: list[list[PrereqRef]]) -> tuple[tuple[PrereqRef, ...], ...]:
    """OR of AND-terms -> AND of OR-groups, dropping duplicate and redundant groups."""
    groups: list[tuple[PrereqRef, ...]] = []
    for combo in itertools.product(*terms):
        merged: dict[str, PrereqRef] = {}
        for ref in combo:
            if ref.code not in merged or ref.type == "corequisite":
                merged[ref.code] = ref
        groups.append(tuple(merged.values()))
    sets = [frozenset(r.code for r in g) for g in groups]
    kept = []
    for i, g in enumerate(groups):
        redundant = any(
            sets[j] < sets[i] or (sets[j] == sets[i] and j < i)
            for j in range(len(groups))
        )
        if not redundant:
            kept.append(g)
    return tuple(kept)


def parse_prerequisites(text: str | None) -> ParsedPrereq:
    raw = text or ""
    s = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", raw)).strip()
    if not s or _EMPTY_RE.fullmatch(s):
        return ParsedPrereq(raw=raw)

    standing_m = _STANDING_RE.search(s)
    credits_m = _CREDITS_RE.search(s)
    standing = standing_m.group(1).capitalize() if standing_m else None
    credits = int(credits_m.group(1)) if credits_m else None
    notes: list[str] = []

    matches = list(_CODE_RE.finditer(s))
    if not matches:
        if _PLACEHOLDER_RE.search(s):
            notes.append("placeholder")
        non_course = s if standing is None and credits is None else None
        return ParsedPrereq(
            raw=raw,
            min_standing=standing,
            min_credits=credits,
            non_course_text=non_course,
            notes=tuple(notes),
        )

    refs: list[PrereqRef] = []
    connectors: list[str] = []
    alternative: str | None = None
    for i, m in enumerate(matches):
        is_last = i == len(matches) - 1
        segment = s[m.end() : matches[i + 1].start() if not is_last else len(s)]
        ref_type = "prerequisite"
        concurrent = _CONCURRENT_RE.search(segment)
        if concurrent:
            ref_type = "corequisite"
            segment = segment[: concurrent.start()] + " " + segment[concurrent.end() :]
            notes.append("or-concurrent")
        if is_last:
            alt = _ALT_RE.search(segment)
            if alt:
                alternative = alt.group("alt").strip(" .;")
                segment = segment[: alt.start()]
                notes.append("non-course-alternative")
        refs.append(
            PrereqRef(
                canonical_code(m.group(1), m.group(2), m.group(3) or ""), ref_type
            )
        )
        if not is_last:
            connectors.append(_tail_connector(segment))

    terms: list[list[PrereqRef]] = [[refs[0]]]
    for ref, connector in zip(refs[1:], connectors):
        if connector == "or":
            terms.append([ref])
        else:
            terms[-1].append(ref)
    if "implicit" in connectors:
        notes.append("implicit-and")
    if "or" in connectors and any(c != "or" for c in connectors):
        notes.append("mixed-and-or")

    return ParsedPrereq(
        raw=raw,
        groups=_to_cnf(terms),
        min_standing=standing,
        min_credits=credits,
        non_course_alternative=alternative,
        notes=tuple(dict.fromkeys(notes)),
    )