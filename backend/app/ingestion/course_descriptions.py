"""Read prerequisite data from the course-description tables in extracted bylaws.

OVERVIEW
--------
The PDF has four prerequisite charts that are images, so the extractor can only
see their captions. The same prerequisite relationships are also written out in
the per-course description tables ("Course Code / Course Title / Prerequisite")
on the course-description pages. Those tables are ordinary Markdown and are
already part of the extracted corpus. This module reads them directly, so
prerequisite questions do not depend on the image-only charts.

The reader is deliberately independent of the academic-plan loader's
requirement-table logic: it only looks for description blocks, not requirement
labels or course rows. ``scripts/verify_academic.py`` uses it as an independent
cross-check of the loader, and ``scripts/export_prerequisites.py`` uses it to
write a structured prerequisite index.

HOW A BLOCK IS READ
-------------------
A description block starts at a row containing ``Course Code:`` or
``Course Title:`` (the colon distinguishes it from a requirement-table header,
which uses bare ``Course`` / ``Code`` / ``Course Title`` cells). A few blocks in
the source split the header across two rows, for example ``Course`` + ``Code:``
and ``Course`` + ``Title:``, or put the code on the row after the header. The
reader merges those first two non-separator rows before looking for the code,
title and prerequisite.

Titles and prerequisites wrap onto following rows, so every non-empty cell is
appended to the current field until the block ends. The block ends at
``Course Aim``, ``Course contents`` or ``Aim:`` in any cell, or at the next
non-table line.

FUNCTION GUIDE
--------------
Public
    description_blocks   {code: (title, prerequisite text, line)}
    prerequisite_index   {code: DescriptionPrerequisite} with parsed data
    prerequisite_report  summary counts and unresolved references
    index_as_dict        JSON-ready form of an index

Private
    _cells               split a pipe row into stripped cells
    _is_separator        true for a Markdown table separator row
    _starts_field        true when a cell starts a stop field
    _looks_like_block    true for a description-block header
    _merge_cells         join two header rows cell by cell

LIMITS
------
* Only courses with a description block are returned. A referenced code with no
  block is reported by ``prerequisite_report`` as a missing description.
* The image-only charts are intentionally not read. They are a visual duplicate
  of these per-course statements, not a second source of truth.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from app.services.prereq_parser import (
    ParsedPrereq,
    normalize_code,
    parse_prerequisites,
)

__all__ = [
    "DescriptionPrerequisite",
    "description_blocks",
    "prerequisite_index",
    "prerequisite_report",
    "index_as_dict",
    "build_index",
]

_CODE_RE = re.compile(r"[A-Z]{2,5}\s?\d{3,4}")
_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
_STOP_PREFIXES = ("Course Aim", "Course contents", "Course Contents", "Aim:")


@dataclass(frozen=True)
class DescriptionPrerequisite:
    """One course-description block and its parsed prerequisite."""

    code: str
    title: str
    prerequisite_text: str
    parsed: ParsedPrereq
    line: int

    def as_dict(self) -> dict[str, Any]:
        parsed = self.parsed
        return {
            "title": self.title,
            "prerequisite_text": self.prerequisite_text,
            "groups": parsed.group_codes(),
            "min_standing": parsed.min_standing,
            "min_credits": parsed.min_credits,
            "non_course_alternative": parsed.non_course_alternative,
            "non_course_text": parsed.non_course_text,
            "notes": list(parsed.notes),
            "source_line": self.line,
        }


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_separator(cells: Iterable[str]) -> bool:
    cells = list(cells)
    return bool(cells) and all(
        _SEPARATOR_CELL_RE.match(c.strip()) for c in cells if c.strip()
    )


def _starts_field(cell: str) -> bool:
    return cell.strip().startswith(_STOP_PREFIXES)


def _find_code(cells: list[str]) -> str | None:
    for cell in cells:
        match = _CODE_RE.search(cell)
        if match:
            return match.group(0)
    return None


def _find_title_header(cells: list[str]) -> int | None:
    return next(
        (
            j
            for j, c in enumerate(cells)
            if c.startswith("Course Title") or c.startswith("Title")
        ),
        None,
    )


def _looks_like_block(row: list[str], nxt: list[str]) -> bool:
    """True for a description header, false for a requirement-table header.

    Description blocks use colons (``Course Code:`` / ``Course Title:``). The
    requirement tables use bare header cells (``Course`` / ``Code`` / ``Course
    Title``), sometimes split across two rows, so they never match here.
    """
    joined = " ".join(row + nxt)
    if "Course Code:" in joined or "Course Title:" in joined:
        return True
    return "Code:" in joined and "Title:" in joined


def _merge_cells(row: list[str], nxt: list[str]) -> list[str]:
    width = max(len(row), len(nxt))
    out: list[str] = []
    for i in range(width):
        a = row[i] if i < len(row) else ""
        b = nxt[i] if i < len(nxt) else ""
        out.append(" ".join(part for part in (a, b) if part))
    return out


def _next_data_row(lines: list[str], start: int) -> int | None:
    """Index of the next non-separator table row at or after ``start``."""
    j = start
    while j < len(lines) and lines[j].startswith("|"):
        if not _is_separator(_cells(lines[j])):
            return j
        j += 1
    return None


def description_blocks(lines: list[str]) -> dict[str, tuple[str, str, int]]:
    """``{code: (title, prerequisite text, line)}`` from the description blocks.

    Titles and prerequisites wrap onto following rows, so every cell until the
    next ``Course Aim`` / ``Course contents`` / ``Aim:`` row is joined. A block
    with no course code is skipped.
    """
    out: dict[str, tuple[str, str, int]] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("|"):
            i += 1
            continue
        row = _cells(line)
        nxt_idx = _next_data_row(lines, i + 1)
        nxt = _cells(lines[nxt_idx]) if nxt_idx is not None else []
        if not _looks_like_block(row, nxt):
            i += 1
            continue

        # Some headers are split over two rows (Course / Code:, Course / Title:)
        # or put the code on the row after the header. Merge the next row only
        # when the first row is missing a code or a title header and the next row
        # is not the prerequisite row.
        header = list(row)
        consumed = i
        code = _find_code(header)
        title_idx = _find_title_header(header)
        if (
            (code is None or title_idx is None)
            and nxt
            and not any(c.startswith("Prerequisite") for c in nxt)
        ):
            header = _merge_cells(row, nxt)
            consumed = nxt_idx if nxt_idx is not None else i
            code = _find_code(header)
            title_idx = _find_title_header(header)
        if not code:
            i += 1
            continue

        title = [c for c in header[title_idx + 1 :] if c] if title_idx is not None else []
        prereq: list[str] = []
        seen_prereq = False
        j = consumed + 1
        while j < len(lines) and lines[j].startswith("|"):
            row = _cells(lines[j])
            if any(_starts_field(c) for c in row):
                break
            if not _is_separator(row):
                head = next(
                    (n for n, c in enumerate(row) if c.startswith("Prerequisite")), None
                )
                if head is not None:
                    seen_prereq = True
                    prereq += [c for c in row[head + 1 :] if c]
                else:
                    (prereq if seen_prereq else title).extend(c for c in row if c)
            j += 1
        out.setdefault(
            normalize_code(code), (" ".join(title), " ".join(prereq).strip(), i + 1)
        )
        i = j

    return out


def prerequisite_index(lines: list[str]) -> dict[str, DescriptionPrerequisite]:
    """Parse every description block into structured prerequisite data."""
    out: dict[str, DescriptionPrerequisite] = {}
    for code, (title, prereq_text, line) in description_blocks(lines).items():
        out[code] = DescriptionPrerequisite(
            code=code,
            title=title,
            prerequisite_text=prereq_text,
            parsed=parse_prerequisites(prereq_text),
            line=line,
        )
    return out


def build_index(text: str) -> dict[str, DescriptionPrerequisite]:
    """Convenience wrapper for callers that already hold the Markdown text."""
    return prerequisite_index(text.splitlines())


def _has_condition(parsed: ParsedPrereq) -> bool:
    return bool(
        parsed.min_standing or parsed.min_credits or parsed.non_course_alternative
    )


def prerequisite_report(
    index: dict[str, DescriptionPrerequisite],
) -> dict[str, Any]:
    """Coverage counts and references that have no description block."""
    with_edges = [d for d in index.values() if d.parsed.groups]
    conditions_only = [
        d for d in index.values() if not d.parsed.groups and _has_condition(d.parsed)
    ]
    text_only = [
        d
        for d in index.values()
        if not d.parsed.groups
        and not _has_condition(d.parsed)
        and d.parsed.non_course_text
    ]
    empty = [
        d
        for d in index.values()
        if not d.parsed.groups
        and not _has_condition(d.parsed)
        and not d.parsed.non_course_text
    ]
    referenced = {
        ref.code
        for d in index.values()
        for group in d.parsed.groups
        for ref in group
    }
    missing = sorted(referenced - set(index))
    return {
        "description_blocks": len(index),
        "with_course_edges": len(with_edges),
        "conditions_only": len(conditions_only),
        "non_course_text_only": len(text_only),
        "empty": len(empty),
        "referenced_courses": len(referenced),
        "missing_descriptions": missing,
    }


def index_as_dict(
    index: dict[str, DescriptionPrerequisite], *, source_file: str = ""
) -> dict[str, Any]:
    """JSON-ready form of an index, including the coverage report."""
    return {
        "source_file": source_file,
        "source": "course-description tables in the extracted Markdown",
        "ignored": "image-only prerequisite charts (CS 29-32, AI 41, BMD 51, CSEC 64)",
        "summary": prerequisite_report(index),
        "courses": {code: d.as_dict() for code, d in sorted(index.items())},
    }
