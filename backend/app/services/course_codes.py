"""Parse and normalize course codes (pure, no database).

OVERVIEW
--------
A course is not the same thing as a course code.  One course can be offered under
several codes: a catalog code, a registrar spelling, a cross-listed code from
another department, or a code reserved for one program.  This module defines the
single text format used for a *code* everywhere else in the backend::

    PREFIX NNN[SUFFIX]

    PREFIX   2-5 ASCII letters, upper case
    NNN      3 or 4 digits
    SUFFIX   optional single letter directly after the number

Examples::

    CSC 103          catalog code
    CSCI 205         registrar spelling / alias of CSC 205
    HUMA 001         another code of the same course as HUMA 101
    CSCI 207/ECEN204 cross-listed codes for one course (the slash is input only)
    MATH 211I        AI-program variant of MATH 211

IMPORTANT: A CODE IS NOT A COURSE
--------------------------------
``normalize_course_code`` keeps the spelling it was given (apart from case,
spacing and separators).  It does **not** rename ``CSCI 205`` to ``CSC 205``.
Two different codes belong to the same course through ``course_identity`` and the
alias data in ``data/course_aliases.csv``.  The database represents that with the
``course_codes`` table: many rows can point at the same ``courses.course_id``.

COURSE IDENTITY
---------------
``course_identity`` returns the stable key used to decide whether two codes are
the same course without explicit alias data:

* a program suffix is removed: ``MATH 211I`` -> ``MATH 211``
* a known prefix spelling is mapped to its catalog prefix:
  ``CSCI 205`` -> ``CSC 205``
* other suffixes stay: ``ECEN 101C`` -> ``ECEN 101C``

Explicit aliases (``HUMA 001`` -> ``HUMA 101``) cannot be inferred from spelling,
so they live in ``data/course_aliases.csv`` and are applied by the ingestion
layer (``app.services.course_registry``).

MULTIPLE CODES IN ONE CELL
--------------------------
The registrar export writes equivalents with a slash::

    HUMA001/101        -> HUMA 001 and HUMA 101 (same prefix)
    CSCI207/ECEN204    -> CSCI 207 and ECEN 204 (cross-listed)

``parse_course_codes`` returns every code in that cell.  ``normalize_course_code``
returns the first one, because that is the code the enrollment row is stored
under.  Placeholders such as ``CSC 3xx`` and free text never parse as codes and
are returned trimmed, unchanged.

FUNCTION GUIDE
--------------
    CourseCode              parsed code: prefix, number, suffix, program, identity
    parse_course_code       one code -> CourseCode or None
    parse_course_codes      one cell with slash-separated codes -> list[CourseCode]
    canonical_code          (prefix, number, suffix) -> "PREFIX NNN[SUFFIX]"
    normalize_course_code   text -> the first code in canonical format, else trimmed
    course_identity         text -> string that groups spelling variants of one course
    program_for_code        text -> program code such as "AI", or None
    build_alias_map         (primary, alias) pairs -> {alias: primary}
    resolve_course_code     normalize, then follow an explicit alias (one hop)
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

# Registrar prefix -> catalog prefix.  This is used for course *identity* only:
# the stored code keeps the spelling that appeared in the source.
PREFIX_ALIASES: dict[str, str] = {
    "CSCI": "CSC",
}

# A code suffix that marks a program-specific variant.  MATH 211I is the AI
# program's code for the same course as MATH 211.
PROGRAM_SUFFIXES: dict[str, str] = {
    "I": "AI",
}

_CODE_RE = re.compile(
    r"^([A-Z]{2,5})[\s._-]*(\d{3,4})[\s._-]*([A-Z])?$"
)
_NUMBER_ONLY_RE = re.compile(r"^(\d{3,4})([A-Z])?$")


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "")).strip()


@dataclass(frozen=True)
class CourseCode:
    """One parsed course code.

    ``code`` is the spelling as written (normalized spacing/case).
    ``identity`` groups spelling variants of the same course:

        CourseCode("CSCI", "205").code      == "CSCI 205"
        CourseCode("CSCI", "205").identity  == "CSC 205"
        CourseCode("MATH", "211", "I").code == "MATH 211I"
        CourseCode("MATH", "211", "I").identity == "MATH 211"
    """

    prefix: str
    number: str
    suffix: str = ""

    @property
    def code(self) -> str:
        return canonical_code(self.prefix, self.number, self.suffix)

    @property
    def identity(self) -> str:
        prefix = PREFIX_ALIASES.get(self.prefix, self.prefix)
        suffix = "" if self.suffix in PROGRAM_SUFFIXES else self.suffix
        return f"{prefix} {self.number}{suffix}"

    @property
    def program(self) -> str | None:
        """Program code implied by the suffix, for example ``AI`` for ``I``."""
        return PROGRAM_SUFFIXES.get(self.suffix)

    @property
    def is_program_variant(self) -> bool:
        return self.program is not None

    def __str__(self) -> str:  # convenience in logs/tests
        return self.code


def canonical_code(prefix: str, number: str, suffix: str = "") -> str:
    """Join a prefix, number and optional suffix as ``PREFIX NNN[SUFFIX]``.

    The prefix is upper-cased but never replaced by a prefix alias.  Use
    :func:`course_identity` when you need the key that groups variants.
    """
    return f"{prefix.upper()} {number}{suffix.upper()}"


def _parse_part(part: str, previous_prefix: str | None) -> CourseCode | None:
    part = part.strip()
    if not part:
        return None

    match = _CODE_RE.fullmatch(part)
    if match:
        prefix, number, suffix = match.groups()
        return CourseCode(prefix, number, suffix or "")

    match = _NUMBER_ONLY_RE.fullmatch(part)
    if match and previous_prefix:
        number, suffix = match.groups()
        return CourseCode(previous_prefix, number, suffix or "")

    return None


def parse_course_codes(text: str | None) -> list[CourseCode]:
    """Return every code in one cell, preserving their spelling.

    Slash-separated cells are supported, including a bare number after a prefix::

        "HUMA001/101"      -> [HUMA 001, HUMA 101]
        "CSCI207/ECEN204"  -> [CSCI 207, ECEN 204]
        "CSC 103"          -> [CSC 103]
        "CSC 3xx"          -> []
    """
    cleaned = _clean(text).upper()
    if not cleaned:
        return []

    parts = [p for p in cleaned.split("/") if p.strip()]
    if not parts:
        return []

    parsed: list[CourseCode] = []
    previous_prefix: str | None = None
    for part in parts:
        code = _parse_part(part, previous_prefix)
        if code is None:
            return []
        parsed.append(code)
        previous_prefix = code.prefix

    # Drop duplicates while keeping the source order.
    unique: dict[str, CourseCode] = {}
    for code in parsed:
        unique.setdefault(code.code, code)
    return list(unique.values())


def parse_course_code(text: str | None) -> CourseCode | None:
    """Return the first code in ``text``, or ``None`` if it is not a course code."""
    codes = parse_course_codes(text)
    return codes[0] if codes else None


def normalize_course_code(text: str | None) -> str:
    """Canonical spelling of the first code in ``text``, otherwise the trimmed text.

    The spelling is preserved on purpose: ``CSCI 205`` stays ``CSCI 205`` and is
    linked to ``CSC 205`` through course identity or alias data.
    """
    code = parse_course_code(text)
    if code is None:
        return (text or "").strip()
    return code.code


def course_identity(text: str | None) -> str:
    """Return the spelling-independent key used to group codes of one course."""
    code = parse_course_code(text)
    if code is None:
        return normalize_course_code(text)
    return code.identity


def identity_prefix(prefix: str) -> str:
    """Return the catalog prefix used for pattern and identity matching.

    ``CSCI`` -> ``CSC``. Register exports use the longer spelling, but a
    requirement such as ``CSC 3xx`` must match both.
    """
    return PREFIX_ALIASES.get(prefix.strip().upper(), prefix.strip().upper())


def program_for_code(text: str | None) -> str | None:
    """Return the program code implied by a suffix (``I`` -> ``AI``), or None."""
    code = parse_course_code(text)
    return code.program if code else None


def build_alias_map(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """``(primary, alias)`` pairs -> ``{normalized alias: normalized primary}``."""
    return {
        normalize_course_code(alias): normalize_course_code(primary)
        for primary, alias in pairs
    }


def resolve_course_code(
    text: str | None, aliases: Mapping[str, str] | None = None
) -> str:
    """Normalize a code, then follow one explicit alias hop if one is configured."""
    code = normalize_course_code(text)
    return aliases.get(code, code) if aliases else code
