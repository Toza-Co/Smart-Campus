"""Load the academic tree (catalog, prerequisites, degree plans) from bylaws markdown.

OVERVIEW
--------
Input is the markdown produced by ``scripts/extract_documents.py``. The loader reads
the bylaws tables, turns them into plain Python objects, validates them, and
(unless ``--dry-run``) writes everything to PostgreSQL in ONE transaction.

Pipeline (see ``_run``):

    markdown --parse_plan_markdown--> ParsedPlan   (pure, no I/O)
             --resolve_prereqs------> Resolved     (handle missing courses)
             --find_cycles----------> prerequisite loops (error-level)
             --check_requirements---> cross-checks per track (review-level)
             --load_into_db---------> courses, prereqs, conditions, plans, requirements

Two table families are understood:

* requirement tables: an optional label row (``Compulsory: 38 credit hours``,
  ``Select 9 credit hours``, ``Pool 1 - General Pool`` ...), one or more header
  rows (merged column by column, so ``Credit`` over ``Hours`` becomes
  ``Credit Hours``), then course rows. These become degree requirements.
* suggested study plans (any table under a ``... study plan`` title): skipped
  entirely, because they are recommendations, not rules.

HOW PARSING WORKS
-----------------
``parse_plan_markdown`` walks the file line by line and tracks the current page
(``<!-- Page N -->``), the current track title, and pending label lines. Each
pipe table goes to ``_process_table``, which feeds a ``_Builder``:

* label rows          -> ``classify_label`` -> new requirement (``_Builder.label``)
* course rows         -> ``_course_shape`` reads code, title, credits and
                         prerequisite by cell shape, not column position, so odd
                         layouts (extra empty column, code in 2nd cell, no header
                         on a continuation page) still work
* zero-credit courses -> kept but flagged ``placement_gated``
* ``CSC 3xx`` slots   -> stored as ``any_course`` pattern requirements
* wildcard rows       -> warned about, never loaded

Each prerequisite cell is parsed by ``prereq_parser.parse_prerequisites`` into
AND-of-OR groups plus conditions (class standing, credit-hour minimum,
non-course alternatives such as "High School certificate").

FUNCTION GUIDE
--------------
Label grammar
    classify_label       text of a label row -> (kind, name, credits)
    parse_ranges         "24-25,28" -> {24, 25, 28} for --pages,
                         --shared-pages and --catalog-pages

Markdown helpers (private)
    _split_row, _is_separator, _merge_header, _find_columns, _credits,
    _is_code_like        split pipe rows and recognise cells

Table parsing
    _Scan                scanning state (page, track, pending labels, context)
    _Builder             builds requirements from one table, then validates them
    _course_shape        read one course row by shape
    _process_table       handle one markdown table (skips study plans, handles
                         page-break continuations)
    _register_course     add a course to the catalog (first occurrence wins)
    _register_prereq     parse and store a prerequisite cell
    _finalize_scan       validate builders and split them into one PlanTable per track
    parse_plan_markdown  entry point: markdown text -> ParsedPlan

Plans and validation (pure)
    iter_reqs            flatten a requirement tree (parents and child pools)
    plans_by_track       copy shared requirements into every track plan
    core_plan            the shared requirements alone (--core-plan), for
                         students whose track is not recorded
    merge_catalog_courses add prerequisite courses found only on --catalog-pages
    resolve_prereqs      apply the --missing policy (stub / skip / fail) for
                         prerequisite codes absent from the catalog
    find_cycles          detect prerequisite loops (corequisite pairs are fine)
    check_requirements   warn when a course is both compulsory and elective, or
                         when its prerequisites lie outside the plan
    table_summaries      per-table summary for the JSON report

Database writer
    _write_req           insert one requirement, its courses, patterns, children
    load_into_db         single transaction: courses and their codes first (so
                         spelling variants share one course_id), then prerequisite
                         rules (replaced per course), conditions, then program,
                         plans and requirements (replaced per program/track/year)

CLI
    build_parser, _summary, _run, run_cli

TRACK HANDLING
--------------
Tables before the first track title (or on ``--shared-pages``) are shared and
copied into every track plan. Check the ``tables`` section of the report to
confirm every table landed where you expect.

CATALOG PAGES
-------------
``--catalog-pages`` reads extra pages for course rows only. It is used when a
program's prerequisites reference courses taught by another program (CSEC
needs ``CSC 331`` from the CS pages). Only referenced courses that are absent
from the program pages are copied; the extra pages' requirement tables are
ignored.

ISSUE LEVELS
------------
    warning  informational, does not block
    review   needs a human look, does not block
    error    blocks all database writes (exit code 1)

RELOAD BEHAVIOUR
----------------
Prerequisite rules and degree plans are replaced per course / per
(program, track, catalog_year) in one transaction, so re-runs are safe.

USAGE (from ``backend/``)
-------------------------
    python -m app.ingestion.load_academic_plan \\
        --input data/extracted/cs_new_bylaws_25.md --pages 24-34 \\
        --program CS --program-name "Computer Science" --catalog-year 2025-2026 \\
        --shared-pages 24-25,28 --dry-run --report data/extracted/cs_report.json

LABEL SEMANTICS (``classify_label``)
------------------------------------
    Compulsory: N credit hours            -> all_of (core)
    <Name> - Compulsory N credits         -> all_of (core)
    Select N credit hours                 -> choose_credits (elective)
    Elective: N / Elective - select N     -> choose_credits
    <Name> - select N credit hours        -> choose_credits
    Pool K - <Name> then Select N         -> child choose_credits of the open
                                             "Select M" parent (parent = M credits,
                                             children are NOT added to the plan total)
    <Name> - N credit hours / (N credit hours)
                                          -> all_of, flagged for review because the
                                             label has no Compulsory/Select keyword

EXIT CODES
----------
    0 success, 1 error-level issues or no courses found, 2 invalid usage
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import logging
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.services.course_codes import identity_prefix, normalize_course_code
from app.services.course_registry import CourseSpec, alias_map, sync_courses
from app.services.prereq_parser import (
    ParsedPrereq,
    PrereqRef,
    normalize_code,
    parse_prerequisites,
)

logger = logging.getLogger("smartcampus.load_academic_plan")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2

_REVIEW_NOTES = {
    "mixed-and-or",
    "implicit-and",
    "non-course-alternative",
    "placeholder",
}

_FRONTMATTER_RE = re.compile(r"\A---\n.*?\n---\n\n?", re.DOTALL)
_SOURCE_FILE_RE = re.compile(r"^source_file:\s*(.+)$", re.MULTILINE)
# Article heading in the Arabic bylaws: "## مادة (36) ..." The PDF extraction
# often mirrors the brackets, giving "مادة )36(", so either order is accepted.
_ARTICLE_RE = re.compile(r"^#*\s*(?:ال)?مادة\s*[()]\s*(\d+)\s*[()]")
_PAGE_RE = re.compile(r"<!--\s*Page\s+(\d+)")
_COURSE_CODE_CELL_RE = re.compile(r"^([A-Z]{2,5})\s*(\d{3,4})$")
_TEXT_ROW_RE = re.compile(r"^([A-Z]{2,5}\s*\d{3,4})\s+(.+)$")
_FREE_SLOT_RE = re.compile(r"^X{3,5}\s*X{3}$")
_SLOT_RE = re.compile(r"^([A-Z]{2,5}(?:/[A-Z]{2,5})*)\s?(\d)[xX]{2}$")
_WILDCARD_RE = re.compile(r"[A-Z]{2,5}(?:/[A-Z]{2,5})+\*+|\*{2,}")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")
_HEADER_REPEAT = {"code", "course", "coursecode"}
# A table is a suggested study plan (not a requirement) when any cell says so.
_PLAN_MARK_RE = re.compile(
    r"study\s+plan|\b(?:first|second|third|fourth|fifth)\s+year\b"
    r"|\bsemester\s*\d|\bsummer\s+semester\b",
    re.IGNORECASE,
)
_NUM_ONLY_RE = re.compile(r"^\d+(?:\.\d+)?$")
_HEADER_WORDS_RE = re.compile(
    r"\b(?:course|code|title|credits?|hours|lecture|tutorial|lab|prerequisites?"
    r"|contact|weekly|student|workload|number|weeks)\b",
    re.IGNORECASE,
)
_HEADER_FILLER_RE = re.compile(
    r"\b(?:course|code|title|credits?|hours?|lecture|tutorial|lab|prerequisites?"
    r"|contact|weekly|student|workload|number|weeks|in|of|and|per|the|a)\b",
    re.IGNORECASE,
)
_CONTINUATION_NOTE_RE = re.compile(r"^\*Table continues from page\b.*\*$")

DEFAULT_TRACK_MAP: tuple[tuple[str, str], ...] = (
    (r"general\s+track", "general"),
    (r"big\s+data", "big_data"),
    (r"data\s+engineering", "data_engineering"),
    (r"media\s+informatics", "media_informatics"),
    (r"software\s+engineering", "software_engineering"),
    (r"quantum\s+computing", "quantum_computing"),
    (r"computer\s+science\s+track", "computer_science"),
)

# --- label grammar -------------------------------------------------------- #
_N = r"(?P<n>\d+(?:\.\d+)?)"
_COMP_RE = re.compile(rf"^compulsory\s*[:\-]?\s*{_N}\s*credit", re.IGNORECASE)
_COMP2_RE = re.compile(
    rf"^(?P<name>.+?)\s*[-:]\s*compulsory\s*{_N}\s*credit", re.IGNORECASE
)
_ELEC_RE = re.compile(
    rf"^elective\s*[:\-]\s*(?:select\s+)?{_N}\s*credit", re.IGNORECASE
)
_SELECT_RE = re.compile(
    rf"^(?:(?P<name>.+?)\s*[-:]\s*)?select\s+{_N}\s*credit", re.IGNORECASE
)
_POOL_RE = re.compile(r"^pool\s*(?P<num>\d+)\s*[-:]\s*(?P<name>.+)$", re.IGNORECASE)
_TITLED1_RE = re.compile(
    rf"^(?P<name>.+?)\s*-\s*{_N}\s*credit\s*hours?\.?$", re.IGNORECASE
)
_TITLED2_RE = re.compile(
    rf"^(?P<name>.+?)\s*\(\s*{_N}\s*credit\s*hours?\s*\)\.?$", re.IGNORECASE
)
_REQUIREMENT_KINDS = {"compulsory", "select", "pool"}


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass
class CourseRow:
    code: str
    title: str
    credits: Decimal
    page: int | None
    from_plan: bool = False


@dataclass
class Slot:
    label: str
    kind: str  # 'prefix' | 'free'
    prefixes: tuple[str, ...]
    min_level: int | None
    max_level: int | None
    credits: Decimal
    title: str


@dataclass
class Req:
    """One requirement. ``children`` are pools nested under a ``Select N`` parent."""

    name: str
    rule: str  # 'all_of' | 'choose_credits' | 'any_course'
    category: str  # 'core' | 'elective' | 'free'
    credits: Decimal = Decimal(0)
    header_credits: Decimal | None = None
    labeled: bool = True
    page: int | None = None
    article: str | None = None  # bylaws article heading above the table, if any
    courses: list[str] = field(default_factory=list)
    credit_of: dict[str, Decimal] = field(default_factory=dict)
    placement_gated: set[str] = field(default_factory=set)
    pattern: Slot | None = None
    children: list["Req"] = field(default_factory=list)
    track: str | None = None  # None = shared by every track
    section: str = ""  # nearest title above the requirement (track or section name)


@dataclass
class PlanTable:
    track: str | None  # None = shared by every track
    name: str
    page: int | None
    reqs: list[Req] = field(default_factory=list)


@dataclass
class PrereqCell:
    parsed: ParsedPrereq
    page: int | None
    from_plan: bool = False


@dataclass
class Issue:
    level: str  # 'warning' | 'review' | 'error'
    where: str
    message: str


@dataclass
class ParsedPlan:
    source_file: str
    courses: dict[str, CourseRow] = field(default_factory=dict)
    prereqs: dict[str, PrereqCell] = field(default_factory=dict)
    tables: list[PlanTable] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    plan_tables_skipped: int = 0
    summary_tables_skipped: int = 0
    plan_slots_ignored: int = 0
    split_rows_merged: int = 0

    def issue(self, level: str, where: str, message: str) -> None:
        self.issues.append(Issue(level, where, message))


@dataclass
class Resolved:
    groups: dict[str, list[tuple[PrereqRef, ...]]]
    stubs: list[str]


# --------------------------------------------------------------------------- #
# Label grammar (pure)
# --------------------------------------------------------------------------- #
def classify_label(text: str) -> tuple[str, str | None, Decimal | None]:
    """Return ``(kind, name, credits)``.

    kind is one of ``compulsory`` ``select`` ``pool`` ``titled`` ``title``.
    ``titled`` = "<name> - N credit hours" with no Compulsory/Select keyword.
    """
    s = re.sub(r"\s+", " ", re.sub(r"[–—−]", "-", text)).strip()
    if m := _COMP_RE.match(s):
        return "compulsory", None, Decimal(m.group("n"))
    if m := _COMP2_RE.match(s):
        return "compulsory", m.group("name").strip(), Decimal(m.group("n"))
    if m := _ELEC_RE.match(s):
        return "select", None, Decimal(m.group("n"))
    if m := _SELECT_RE.match(s):
        name = (m.group("name") or "").strip() or None
        return "select", name, Decimal(m.group("n"))
    if m := _POOL_RE.match(s):
        return "pool", f"Pool {m.group('num')} - {m.group('name').strip()}", None
    for rx in (_TITLED1_RE, _TITLED2_RE):
        if m := rx.match(s):
            return "titled", m.group("name").strip(), Decimal(m.group("n"))
    return "title", None, None


# --------------------------------------------------------------------------- #
# Markdown parsing
# --------------------------------------------------------------------------- #
def _split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    return [c.strip().replace("\\|", "|") for c in _UNESCAPED_PIPE_RE.split(body)]


def _is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(_SEPARATOR_CELL_RE.match(c) for c in cells if c)


def _merge_header(rows: list[list[str]]) -> list[str]:
    width = max((len(r) for r in rows), default=0)
    return [
        re.sub(r"\s+", " ", " ".join(r[i] for r in rows if i < len(r) and r[i])).strip()
        for i in range(width)
    ]


def _find_columns(header: list[str]) -> dict[str, int]:
    cols: dict[str, int] = {}
    for idx, raw in enumerate(header):
        h = raw.strip().lower()
        if "code" not in cols and "code" in h and "contact" not in h:
            cols["code"] = idx
        elif "title" not in cols and ("title" in h or h in ("course", "course name")):
            cols["title"] = idx
        elif "prereq" not in cols and "prereq" in h:
            cols["prereq"] = idx
        elif "credits" not in cols and (
            "credit" in h or re.fullmatch(r"c\.?\s?h\.?", h) or h == "hours"
        ):
            cols["credits"] = idx
    return cols


def _credits(cell: str) -> Decimal | None:
    m = _NUMBER_RE.search(cell or "")
    if not m:
        return None
    try:
        return Decimal(m.group(0))
    except InvalidOperation:
        return None


def _is_code_like(cell: str) -> bool:
    c = re.sub(r"\s+", " ", cell).strip()
    return bool(
        _COURSE_CODE_CELL_RE.match(c) or _SLOT_RE.match(c) or _FREE_SLOT_RE.match(c)
    )


def parse_ranges(spec: str | None) -> set[int] | None:
    if not spec:
        return None
    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        lo, hi = int(a), int(b or a)
        if hi < lo:
            raise ValueError(f"bad page range {part!r}")
        pages.update(range(lo, hi + 1))
    return pages


@dataclass
class _Scan:
    """Mutable scanning state shared by tables and the text around them."""

    plan: ParsedPlan
    track_map: list[tuple[re.Pattern[str], str]]
    shared_pages: set[int]
    page: int | None = None
    article: str | None = None  # last "مادة (N)" heading seen, on any page
    track: str | None = None
    seen_track: bool = False
    context: str = ""
    pending_labels: list[str] = field(default_factory=list)
    plan_pending: bool = False  # a "study plan" title was seen on plan_pending_page
    plan_pending_page: int | None = None
    at_page_start: bool = False  # first non-empty text after a page marker
    carry: Any = None  # builder of the previous table, for page-break continuations
    records: list[tuple[Any, str, int | None]] = field(default_factory=list)

    def where(self, name: str = "") -> str:
        return f"page {self.page}, table '{(name or self.context)[:60]}'"

    def note_title(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if _CONTINUATION_NOTE_RE.match(text):
            return
        low = text.lower()
        if "study plan" in low:
            self.plan_pending, self.plan_pending_page = True, self.page
        if len(text) <= 140:
            for rx, slug in self.track_map:
                if rx.search(text):
                    self.track, self.seen_track = slug, True
                    break
            else:
                if re.search(r"\btrack\b", text, re.IGNORECASE) and len(text) <= 100:
                    self.plan.issue(
                        "review",
                        f"page {self.page}",
                        f"possible track title not in the track map: {text!r}",
                    )
        self.context = text

    def table_track(self) -> str | None:
        if self.seen_track and self.page not in self.shared_pages:
            return self.track
        return None


def _is_header_leftover(
    text: str, track_map: list[tuple[re.Pattern[str], str]]
) -> bool:
    """A single header cell that markdown left on a row of its own."""
    if len(text.split()) > 3 or not _HEADER_WORDS_RE.search(text):
        return False
    return not any(rx.search(text) for rx, _slug in track_map)


class _Builder:
    """Turns the label rows and course rows of one table into requirements."""

    def __init__(self, st: _Scan) -> None:
        self.st = st
        self.reqs: list[Req] = []
        self.active: Req | None = None
        self.parent: Req | None = None
        self.pool_name: str | None = None
        self.title = ""

    # -- labels ------------------------------------------------------------- #
    def label(self, text: str) -> None:
        st = self.st
        kind, name, n = classify_label(text)
        if kind == "title":
            if _is_header_leftover(text, st.track_map):
                return  # "Course Title", "Weekly", "in Hours": a header cell, not a title
            st.note_title(text)
            self.title = text
            return
        if kind == "pool":
            self.pool_name = name
            return
        if kind == "compulsory":
            self.parent = None
            req = Req(
                name=name or text, rule="all_of", category="core", header_credits=n
            )
            self._add_top(req)
        elif kind == "titled":
            self.parent = None
            if not self.title:
                self.title = name or text
            req = Req(
                name=name or text,
                rule="all_of",
                category="core",
                header_credits=n,
                labeled=False,
            )
            self._add_top(req)
        else:  # select
            assert n is not None
            if self.pool_name is not None:
                child = Req(
                    name=self.pool_name,
                    rule="choose_credits",
                    category="elective",
                    credits=n,
                    header_credits=n,
                    page=st.page,
                    article=st.article,
                    track=st.table_track(),
                    section=self.title,
                )
                if self.parent is not None and not self.parent.courses:
                    self.parent.children.append(child)
                else:
                    self.reqs.append(child)
                    self.parent = None
                self.active = child
                self.pool_name = None
            else:
                # A plain "Select N credit hours" row takes the section title
                # ("Cybersecurity Program Pools"), but an "Elective: N credit
                # hours" row keeps its own wording: once issue #2 moves the
                # section title out of the table header, using it here would
                # name the elective pool after the whole specialization.
                fallback = (
                    text
                    if re.search(r"\belective\b", text, re.IGNORECASE)
                    else self.title
                )
                req = Req(
                    name=name or fallback or text,
                    rule="choose_credits",
                    category="elective",
                    credits=n,
                    header_credits=n,
                )
                self._add_top(req)
                self.parent = req

    def _add_top(self, req: Req) -> None:
        req.page = self.st.page
        req.article = self.st.article
        req.track = self.st.table_track()
        req.section = self.title
        self.reqs.append(req)
        self.active = req

    # -- rows --------------------------------------------------------------- #
    def add_course(self, code: str, credits: Decimal) -> None:
        if self.active is None:
            name = self.title or self.st.context or "Unlabeled table"
            self.st.plan.issue(
                "review",
                self.st.where(name),
                "table has no Compulsory/Select label: loaded as all_of",
            )
            self._add_top(Req(name=name, rule="all_of", category="core", labeled=False))
        req = self.active
        assert req is not None
        if code not in req.courses:
            req.courses.append(code)
        req.credit_of[code] = credits
        if credits == 0:
            req.placement_gated.add(code)

    def add_slot(self, slot: Slot) -> None:
        req = Req(
            name=(slot.title or slot.label),
            rule="any_course",
            category="free" if slot.kind == "free" else "elective",
            credits=slot.credits,
            pattern=slot,
            page=self.st.page,
            article=self.st.article,
            track=self.st.table_track(),
            section=self.title,
        )
        self.reqs.append(req)

    # -- checks ------------------------------------------------------------- #
    def finalize(self) -> list[Req]:
        # Section headers such as "Basic Computing Sciences (38 credit hours)" own no
        # rows: they only name what the next label opens, so they are not requirements.
        self.reqs = [
            r
            for r in self.reqs
            if r.labeled or r.courses or r.children or r.pattern is not None
        ]
        for req in self.reqs:
            self._check(req)
        return self.reqs

    def _check(self, req: Req) -> None:
        plan = self.st.plan
        where = f"page {req.page}, '{req.name[:60]}'"
        for child in req.children:
            self._check(child)
        if req.children:
            for child in req.children:
                for code in child.courses:
                    if code not in req.courses:
                        req.courses.append(code)
                    req.credit_of[code] = child.credit_of[code]
                req.placement_gated |= child.placement_gated
            pool_sum = sum((c.credits for c in req.children), Decimal(0))
            if pool_sum != req.credits:
                plan.issue(
                    "review",
                    where,
                    f"pools add up to {pool_sum} credits but the parent asks for {req.credits}",
                )
        if req.rule == "all_of":
            row_sum = sum(req.credit_of.values(), Decimal(0))
            if req.header_credits is not None and req.header_credits != row_sum:
                plan.issue(
                    "review",
                    where,
                    f"header says {req.header_credits} credits but the rows add up to "
                    f"{row_sum}: using the rows",
                )
            if not req.labeled:
                plan.issue(
                    "review",
                    where,
                    "label has no Compulsory/Select keyword: loaded as all_of "
                    f"({row_sum} credits), confirm this is not an elective table",
                )
            req.credits = row_sum
        elif req.rule == "choose_credits":
            available = sum(req.credit_of.values(), Decimal(0))
            if not req.courses and not req.children:
                plan.issue("warning", where, "select requirement lists no courses")
            elif available < req.credits:
                plan.issue(
                    "error",
                    where,
                    f"unsatisfiable pool: asks for {req.credits} credits but the listed "
                    f"courses only add up to {available}",
                )
        if req.placement_gated:
            plan.issue(
                "review",
                where,
                "zero-credit courses kept and marked placement_gated: "
                + ", ".join(sorted(req.placement_gated)),
            )


_PARTIAL_CODE_RE = re.compile(r"^([A-Z]{2,5})\s*(\d{1,2})$")


def _join_split_code_cells(cells: list[str]) -> list[str]:
    """Rejoin a course code the extractor split over two cells.

    Some rows in the training tables come out as ``AIS | 291`` or
    ``CSEC 29 | 1``. Only the first three cells are considered, so credit and
    workload columns are left alone.
    """
    out = list(cells)
    for i in range(min(3, len(out) - 1)):
        a = re.sub(r"\s+", " ", out[i]).strip()
        b = re.sub(r"\s+", " ", out[i + 1]).strip()
        if not a or not b or _COURSE_CODE_CELL_RE.match(a):
            continue
        if re.fullmatch(r"[A-Z]{2,5}", a) and re.fullmatch(r"\d{3,4}", b):
            combined = f"{a} {b}"
        elif (m := _PARTIAL_CODE_RE.match(a)) and re.fullmatch(r"\d{1,2}", b):
            combined = f"{m.group(1)} {m.group(2)}{b}"
        else:
            continue
        if _COURSE_CODE_CELL_RE.match(combined):
            out[i], out[i + 1] = combined, ""
    return out


def _course_shape(cells: list[str]) -> tuple[str, str, Decimal | None, str] | None:
    """Read a course row by its shape, not by header position.

    Layouts differ between tables (an extra empty column, the code in the second
    cell, no header at all on a continuation page), so: the code is the first
    code-like cell, the title is the first text cell after it, the prerequisite is
    the last text cell, and the credit is the last number between title and
    prerequisite (contact hours and workloads come before it).
    """
    cells = _join_split_code_cells(cells)
    ci = next((i for i, c in enumerate(cells[:3]) if _is_code_like(c)), None)
    if ci is None:
        return None
    after = [
        (i, re.sub(r"\s+", " ", c).strip())
        for i, c in enumerate(cells)
        if i > ci and c.strip()
    ]
    title_at = next((i for i, t in after if not _NUM_ONLY_RE.match(t)), None)
    rest = [(i, t) for i, t in after if title_at is None or i > title_at]
    prereq_at = next((i for i, t in reversed(rest) if not _NUM_ONLY_RE.match(t)), None)
    texts = dict(after)
    nums = [
        t
        for i, t in rest
        if _NUM_ONLY_RE.match(t) and (prereq_at is None or i < prereq_at)
    ]
    return (
        re.sub(r"\s+", " ", cells[ci]).strip(),
        texts.get(title_at, "") if title_at is not None else "",
        Decimal(nums[-1]) if nums else None,
        texts.get(prereq_at, "") if prereq_at is not None else "",
    )


def _text_course_shape(line: str) -> tuple[str, str, Decimal | None, str] | None:
    """Read a course row that the extractor left as a plain text line.

    Page-break continuations can place a single course row above the next
    ruled table (for example ``ECEN 111`` at the top of the AI plan page).
    """
    m = _TEXT_ROW_RE.match(line.strip())
    if not m:
        return None
    tokens = m.group(2).split()
    runs: list[list[int]] = []
    run: list[int] = []
    for i, token in enumerate(tokens):
        if _NUM_ONLY_RE.match(token):
            run.append(i)
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    if not runs:
        return None
    numbers = max(runs, key=len)
    if len(numbers) < 2:
        return None  # contact hours + credit; a lone number is too ambiguous
    first_num, last_num = numbers[0], numbers[-1]
    title = " ".join(tokens[:first_num]).strip()
    if not title:
        return None
    credits = Decimal(tokens[last_num])
    if credits > 30:  # a code suffix, not a credit value
        return None
    prereq = " ".join(tokens[last_num + 1 :]).strip()
    return re.sub(r"\s+", " ", m.group(1)).strip(), title, credits, prereq


def _is_header_only_row(cells: list[str]) -> bool:
    """True for a row made only of column-header words."""
    nonempty = [c.strip() for c in cells if c.strip()]
    if not nonempty or any(_is_code_like(c) for c in nonempty):
        return False
    for cell in nonempty:
        remainder = _HEADER_FILLER_RE.sub("", cell)
        if re.sub(r"[\s\d.,:;/()\-–—]+", "", remainder):
            return False
    return True


_HEADER_WORDS = (
    "course",
    "code",
    "title",
    "credit",
    "credits",
    "hour",
    "hours",
    "lecture",
    "tutorial",
    "lab",
    "prerequisite",
    "prerequisites",
    "contact",
    "weekly",
    "student",
    "workload",
    "number",
    "weeks",
)


def _is_header_fragment_row(cells: list[str]) -> bool:
    """True for a row that only holds the tail of a split header word.

    The BMD tables extract ``Lecture`` as ``Lect`` + ``ure`` and ``Tutorial``
    as ``Tutor`` + ``ial``. The tail rows carry no data and should not warn.
    """
    nonempty = [re.sub(r"\s+", " ", c).strip().lower() for c in cells if c.strip()]
    if not nonempty or any(_is_code_like(c) for c in nonempty):
        return False
    for cell in nonempty:
        if not cell.isalpha() or len(cell) > 5:
            return False
        if not any(
            word.startswith(cell) or word.endswith(cell) for word in _HEADER_WORDS
        ):
            return False
    return True


def _is_summary_table(rows: list[list[str]]) -> bool:
    """True for a curriculum-contents summary (subject areas vs. credits).

    These tables describe how a program's credits are distributed; they are not
    requirement tables and must not become a plan table.
    """
    text = " ".join(c.lower() for r in rows[:2] for c in r)
    return "subject area" in text and (
        "number of credits" in text or "nars tolerance" in text
    )


def _process_table(lines: list[str], st: _Scan) -> None:
    plan = st.plan
    rows = [_split_row(ln) for ln in lines]
    rows = [r for r in rows if not _is_separator(r)]

    announced = st.plan_pending and st.plan_pending_page == st.page
    if announced or any(_PLAN_MARK_RE.search(c) for r in rows for c in r):
        # Suggested study plans are recommendations, not rules: nothing is loaded.
        st.plan_pending = False
        st.pending_labels.clear()
        st.carry = None
        plan.plan_tables_skipped += 1
        return

    if _is_summary_table(rows):
        # Curriculum-contents summaries sit next to real tables (BMD page 46):
        # skip them without letting them become the next table's carry.
        st.pending_labels.clear()
        st.carry = None
        st.context = ""
        plan.summary_tables_skipped += 1
        return

    first = next((r for r in rows if any(c.strip() for c in r)), None)
    carry_page = (
        st.records[-1][2] if st.records and st.records[-1][0] is st.carry else None
    )
    header_fragment = (
        carry_page is not None
        and carry_page != st.page
        and first is not None
        and _is_header_only_row(first)
        and any(_course_shape(r) is not None for r in rows)
    )
    leftover_fragment = (
        not header_fragment
        and carry_page is not None
        and carry_page != st.page
        and first is not None
        and len([c for c in first if c.strip()]) == 1
        and next(i for i, c in enumerate(first) if c.strip()) == len(first) - 1
        and any(_course_shape(r) is not None for r in rows)
    )
    continues = (
        st.carry is not None
        and not st.pending_labels
        and (
            (first is not None and _course_shape(first) is not None)
            or header_fragment
            or leftover_fragment
        )
    )
    if continues:
        b = st.carry
        if b.active is not None:
            plan.issue(
                "review",
                st.where(b.title),
                f"table has no label: rows continue '{b.active.name[:60]}' from the previous page",
            )
    else:
        b = _Builder(st)
        for text in st.pending_labels:
            b.label(text)
        st.pending_labels.clear()
        st.records.append((b, st.context, st.page))
    st.carry = b
    if leftover_fragment and first is not None:
        # The extractor left the tail of the previous page's last cell on its
        # own row (a wrapped prerequisite such as "CSC 313 Operating Systems").
        # It carries no row data, so drop it instead of reading it as a label.
        rows = rows[rows.index(first) + 1 :]

    for cells in rows:
        nonempty = [c for c in cells if c.strip()]
        if not nonempty:
            continue
        shape = _course_shape(cells)
        if shape is None:
            if _is_header_fragment_row(cells):
                continue
            if len(nonempty) == 1:
                b.label(nonempty[0])
            elif _WILDCARD_RE.search(cells[0]):
                plan.issue(
                    "warning",
                    st.where(b.title),
                    f"wildcard row not loaded: {cells[0].strip()!r}",
                )
            elif not _HEADER_WORDS_RE.search(" ".join(nonempty)):
                plan.issue(
                    "warning",
                    st.where(b.title),
                    f"unrecognised row skipped: {nonempty[0]!r}",
                )
            continue

        code_cell, title, credits, prereq = shape
        where = st.where(b.title)
        slot_m = _SLOT_RE.match(code_cell)
        if slot_m or _FREE_SLOT_RE.match(code_cell):
            if slot_m:
                level = int(slot_m.group(2)) * 100
                b.add_slot(
                    Slot(
                        code_cell,
                        "prefix",
                        tuple(slot_m.group(1).split("/")),
                        level,
                        level + 99,
                        credits or Decimal(0),
                        title,
                    )
                )
            else:
                b.add_slot(
                    Slot(
                        code_cell, "free", (), None, None, credits or Decimal(0), title
                    )
                )
            continue

        if not _COURSE_CODE_CELL_RE.match(code_cell):
            plan.issue(
                "warning", where, f"unrecognised code cell {code_cell!r}, row skipped"
            )
            continue
        code = normalize_code(code_cell)
        if credits is None:
            plan.issue("warning", where, f"{code}: no credit value found, read as 0")
            credits = Decimal(0)
        _register_course(plan, st, code, title, credits, where)
        _register_prereq(plan, st, code, prereq, where)
        b.add_course(code, credits)


def _process_text_row(line: str, st: _Scan) -> bool:
    """Attach a plain-text course row to the active table builder.

    Returns True when the line was consumed as a course row.
    """
    if st.carry is None:
        return False
    shape = _text_course_shape(line)
    if shape is None:
        return False
    code_cell, title, credits, prereq = shape
    if not _COURSE_CODE_CELL_RE.match(code_cell):
        return False
    b = st.carry
    where = st.where(b.title)
    code = normalize_code(code_cell)
    if credits is None:
        credits = Decimal(0)
    _register_course(st.plan, st, code, title, credits, where)
    _register_prereq(st.plan, st, code, prereq, where)
    b.add_course(code, credits)
    st.plan.issue(
        "review",
        where,
        f"row read from plain text at the top of page {st.page}: {code}",
    )
    return True


def _register_course(
    plan: ParsedPlan, st: _Scan, code: str, title: str, credits: Decimal, where: str
) -> None:
    if not title:
        plan.issue("warning", where, f"{code}: empty title")
    old = plan.courses.get(code)
    if old is None:
        plan.courses[code] = CourseRow(code, title, credits, st.page)
    elif (old.title.lower(), old.credits) != (title.lower(), credits):
        plan.issue(
            "warning",
            where,
            f"{code} appears again with different title/credits "
            f"({old.title!r}/{old.credits} vs {title!r}/{credits}), keeping first",
        )


def _register_prereq(
    plan: ParsedPlan, st: _Scan, code: str, text: str, where: str
) -> None:
    parsed = parse_prerequisites(text)
    old = plan.prereqs.get(code)
    if old is not None:
        if old.parsed.group_codes() != parsed.group_codes():
            plan.issue(
                "warning",
                where,
                f"{code}: conflicting prerequisite cells, keeping first",
            )
        return
    plan.prereqs[code] = PrereqCell(parsed, st.page)
    for note in parsed.notes:
        if note in _REVIEW_NOTES:
            plan.issue(
                "review", where, f"{code}: {note} in prerequisite cell {parsed.raw!r}"
            )


def _finalize_scan(st: _Scan) -> None:
    """Check every builder once (continuations add rows after the first table) and
    split its requirements into one PlanTable per track."""
    for b, _ctx, page in st.records:
        for track, grp in itertools.groupby(b.finalize(), key=lambda r: r.track):
            reqs = list(grp)
            st.plan.tables.append(
                PlanTable(
                    track=track,
                    name=reqs[0].section or reqs[0].name,
                    page=reqs[0].page or page,
                    reqs=reqs,
                )
            )


# --------------------------------------------------------------------------- #
# Rows cut in half by a page break
# --------------------------------------------------------------------------- #
def _join_cells(top: list[str], tail: list[str]) -> str:
    cells = [
        " ".join(p for p in (a.strip(), b.strip()) if p).replace("|", "\\|")
        for a, b in zip(top, tail)
    ]
    return "| " + " | ".join(cells) + " |"


def _is_row_fragment(cells: list[str], prev: list[str]) -> bool:
    """The tail of a course row that the PDF cut at a page break.

    It sits where a header would be, has the same column count as the row above,
    fills at most half of its cells, and is not a label, header or course row.
    """
    if len(cells) != len(prev) or len(cells) < 3:
        return False
    filled = [c for c in cells if c.strip()]
    if len(filled) < 2 or len(filled) * 2 > len(cells):
        return False
    if _course_shape(cells) is not None or _HEADER_WORDS_RE.search(" ".join(filled)):
        return False
    prev_filled = [c.strip() for c in prev if c.strip()]
    return len(prev_filled) >= 4 and any(_NUM_ONLY_RE.match(c) for c in prev_filled)


def merge_split_rows(
    lines: list[str], pages: set[int] | None = None
) -> tuple[list[str], list[tuple[int | None, str]]]:
    """Rejoin rows split across a page break, cell by cell (pure).

    Only the first row after a ``<!-- Page N -->`` marker is a candidate, and only when
    markdown parsed it as a header (a separator line follows it). The fragment and that
    separator are removed and the cell texts are appended to the last row of the
    previous page. With ``pages`` set, both the fragment's page and the previous row's
    page must be selected, so tables outside the requested range are never touched.
    Returns ``(lines, [(page, merged_row), ...])``.
    """
    out: list[str] = []
    merged: list[tuple[int | None, str]] = []
    page: int | None = None
    last_row: int | None = None  # index in ``out`` of the last table row
    last_page: int | None = None  # page that row is on
    crossed = False  # a page marker was seen since that row
    after_blank_header = False  # a header-less table started on this page
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("<!--"):
            m = _PAGE_RE.search(s)
            if m:
                page, crossed = int(m.group(1)), True
        elif s.startswith("|"):
            cells = _split_row(s)
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if (
                not any(c.strip() for c in cells)
                and nxt.startswith("|")
                and _is_separator(_split_row(nxt))
            ):
                # Issue #1 renders a header-less continuation table with a
                # blank header.  It carries no data: keep looking at the body.
                out.extend((lines[i], lines[i + 1]))
                after_blank_header = True
                i += 2
                continue
            if not _is_separator(cells):
                body_fragment = after_blank_header
                if (
                    last_row is not None
                    and crossed
                    and (pages is None or (page in pages and last_page in pages))
                    and (
                        body_fragment
                        or (nxt.startswith("|") and _is_separator(_split_row(nxt)))
                    )
                    and _is_row_fragment(cells, _split_row(out[last_row]))
                ):
                    out[last_row] = _join_cells(_split_row(out[last_row]), cells)
                    merged.append((page, out[last_row]))
                    crossed = False
                    after_blank_header = False
                    i += 1 if body_fragment else 2
                    continue
                last_row, last_page, crossed = len(out), page, False
                after_blank_header = False
        elif s:
            # prose between tables ends the carry
            last_row, crossed, after_blank_header = None, False, False
        out.append(lines[i])
        i += 1
    return out, merged


def parse_plan_markdown(
    text: str,
    source_file: str = "",
    *,
    pages: set[int] | None = None,
    shared_pages: set[int] | None = None,
    track_map: list[tuple[str, str]] | None = None,
) -> ParsedPlan:
    """Parse extractor markdown into a :class:`ParsedPlan` (no I/O)."""
    if not source_file:
        m = _SOURCE_FILE_RE.search(text[:2000])
        source_file = m.group(1).strip().strip("'\"") if m else ""
    body = _FRONTMATTER_RE.sub("", text, count=1)
    plan = ParsedPlan(source_file=source_file)
    st = _Scan(
        plan=plan,
        track_map=[
            (re.compile(rx, re.IGNORECASE), slug)
            for rx, slug in (track_map or []) + list(DEFAULT_TRACK_MAP)
        ],
        shared_pages=set(shared_pages or ()),
    )

    lines, rejoined = merge_split_rows(body.splitlines(), pages)
    for pg, row in rejoined:
        plan.split_rows_merged += 1
        plan.issue(
            "review", f"page {pg}", f"row split across a page break was rejoined: {row}"
        )
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("<!--"):
            m = _PAGE_RE.search(s)
            if m:
                st.page = int(m.group(1))
                st.at_page_start = True
            i += 1
            continue
        heading = _ARTICLE_RE.match(s)
        if heading:
            # Remembered even outside --pages: the article heading usually sits
            # on an earlier page than the requirement tables it introduces.
            st.article = heading.group(1)
        active = pages is None or (st.page is not None and st.page in pages)
        if s.startswith("|"):
            j = i
            while j < len(lines) and lines[j].strip().startswith("|"):
                j += 1
            st.at_page_start = False
            if active:
                _process_table(lines[i:j], st)
            i = j
            continue
        if s:
            if st.at_page_start:
                st.at_page_start = False
                if active and _process_text_row(s, st):
                    i += 1
                    continue
            if active:
                label = s.lstrip("#").strip()
                kind, _n, _c = classify_label(label)
                if kind in _REQUIREMENT_KINDS or kind == "titled":
                    st.pending_labels.append(label)
                else:
                    st.note_title(label)
                if s.startswith("#"):
                    st.carry = None  # a markdown heading starts a new section
        i += 1
    _finalize_scan(st)
    return plan


# --------------------------------------------------------------------------- #
# Plans, resolution and validation (pure)
# --------------------------------------------------------------------------- #
def iter_reqs(reqs: list[Req]):
    for r in reqs:
        yield r
        yield from iter_reqs(r.children)


def plans_by_track(plan: ParsedPlan, default_track: str) -> dict[str, list[Req]]:
    """Shared requirements are copied into every track plan."""
    shared: list[Req] = []
    per_track: dict[str, list[Req]] = {}
    for table in plan.tables:
        if table.track is None:
            shared.extend(table.reqs)
        else:
            per_track.setdefault(table.track, []).extend(table.reqs)
    if not per_track:
        return {default_track: shared} if shared else {}
    return {track: shared + reqs for track, reqs in per_track.items()}


def core_plan(plan: ParsedPlan) -> list[Req]:
    """Requirements shared by every track, or ``[]`` when there are no tracks.

    Loaded as an extra plan (``--core-plan``) so a student whose track is not
    recorded is audited against what every track requires, without guessing
    the track. A document without track titles already has one plan.
    """
    if not any(table.track is not None for table in plan.tables):
        return []
    return [req for table in plan.tables if table.track is None for req in table.reqs]


def merge_catalog_courses(plan: ParsedPlan, catalog: ParsedPlan) -> list[str]:
    """Copy prerequisite courses that only exist on ``--catalog-pages``.

    Cross-program prerequisites (for example ``CSC 331`` in the CSEC plan)
    are real courses that are not listed in the program's own requirement
    pages. They are added to the catalog so the edge resolves instead of
    becoming a stub; the catalog parse's requirement tables are ignored.
    """
    referenced = {
        ref.code
        for cell in plan.prereqs.values()
        for group in cell.parsed.groups
        for ref in group
    }
    added: list[str] = []
    for code in sorted(referenced - set(plan.courses)):
        row = catalog.courses.get(code)
        if row is not None:
            plan.courses[code] = row
            added.append(code)
    if added:
        plan.issue(
            "review",
            "catalog pages",
            "prerequisite course(s) loaded from catalog pages only: "
            + ", ".join(added),
        )
    return added


def resolve_prereqs(plan: ParsedPlan, missing: str) -> Resolved:
    referenced = {
        ref.code
        for cell in plan.prereqs.values()
        for group in cell.parsed.groups
        for ref in group
    }
    absent = sorted(referenced - set(plan.courses))
    if absent:
        level = "error" if missing == "fail" else "warning"
        plan.issue(
            level,
            "prerequisites",
            f"{len(absent)} referenced course(s) not in the catalog: {', '.join(absent)} "
            f"(policy: {missing})",
        )
        if missing == "fail":
            raise ValueError("prerequisites reference courses missing from the catalog")

    groups: dict[str, list[tuple[PrereqRef, ...]]] = {}
    for code, cell in plan.prereqs.items():
        kept: list[tuple[PrereqRef, ...]] = []
        for group in cell.parsed.groups:
            refs = tuple(
                r
                for r in group
                if r.code != code and (missing != "skip" or r.code in plan.courses)
            )
            if len(refs) != len(group):
                plan.issue(
                    "warning",
                    f"prerequisites of {code}",
                    f"edges removed from group {[r.code for r in group]} "
                    "(self reference or course not in catalog)",
                )
            if refs:
                kept.append(refs)
            elif group:
                plan.issue(
                    "warning",
                    f"prerequisites of {code}",
                    "group dropped (no usable edges)",
                )
        groups[code] = kept
    return Resolved(groups, absent if missing == "stub" else [])


def find_cycles(groups: dict[str, list[tuple[PrereqRef, ...]]]) -> list[list[str]]:
    graph: dict[str, set[str]] = defaultdict(set)
    for course, gs in groups.items():
        for group in gs:
            for ref in group:
                if ref.type == "prerequisite":
                    graph[course].add(ref.code)
    cycles: list[list[str]] = []
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> None:
        state[node] = 1
        path.append(node)
        for nxt in sorted(graph.get(node, ())):
            if state.get(nxt) == 1:
                cycles.append(path[path.index(nxt) :] + [nxt])
            elif nxt not in state:
                visit(nxt, path)
        path.pop()
        state[node] = 2

    for start in sorted(graph):
        if start not in state:
            visit(start, [])
    return cycles


def check_requirements(
    plan: ParsedPlan, resolved: Resolved, default_track: str
) -> None:
    """Cross-requirement checks per track plan (review level, never blocking)."""
    for track, reqs in plans_by_track(plan, default_track).items():
        where = f"track {track}"
        kinds: dict[str, set[str]] = defaultdict(set)
        for req in reqs:
            for code in req.courses:
                kinds[code].add("compulsory" if req.rule == "all_of" else "elective")
        for code, ks in sorted(kinds.items()):
            if len(ks) > 1:
                plan.issue(
                    "review",
                    where,
                    f"{code} is both compulsory and elective in the same plan",
                )
        in_plan = set(kinds)
        gaps: list[str] = []
        for code in sorted(in_plan):
            for group in resolved.groups.get(code, []):
                if not any(r.code in in_plan for r in group):
                    gaps.append(f"{code} needs {' or '.join(r.code for r in group)}")
        if gaps:
            shown = "; ".join(gaps[:15]) + (
                f"; +{len(gaps) - 15} more" if len(gaps) > 15 else ""
            )
            plan.issue(
                "review",
                where,
                "prerequisites outside this plan (fine if students may take them from "
                f"another program): {shown}",
            )


def table_summaries(plan: ParsedPlan) -> list[dict[str, Any]]:
    def describe(r: Req) -> dict[str, Any]:
        return {
            "name": r.name,
            "rule": r.rule,
            "credits": str(r.credits),
            "header_credits": (
                None if r.header_credits is None else str(r.header_credits)
            ),
            "courses": len(r.courses),
            "labeled": r.labeled,
            "children": [describe(c) for c in r.children],
        }

    return [
        {
            "page": t.page,
            "track": t.track or "(shared)",
            "title": t.name,
            "requirements": [describe(r) for r in t.reqs],
        }
        for t in plan.tables
    ]


# --------------------------------------------------------------------------- #
# Database writer
# --------------------------------------------------------------------------- #
def _missing_requirement_codes(
    reqs: list[Req], code_to_course_id: dict[str, int]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return ``(required, optional)`` listed codes absent from the catalog.

    ``all_of`` courses are mandatory: a typo there silently removes a graduation
    requirement, so the loader must fail. Missing courses in an elective pool are
    reported but do not block, because the pool can still be satisfied by its
    other courses.
    """
    required: list[tuple[str, str]] = []
    optional: list[tuple[str, str]] = []

    def walk(req: Req) -> None:
        for code in req.courses:
            if normalize_course_code(code) in code_to_course_id:
                continue
            entry = (code, req.name)
            if req.rule == "all_of":
                required.append(entry)
            else:
                optional.append(entry)
        for child in req.children:
            walk(child)

    for req in reqs:
        walk(req)
    return required, optional


_REQ_SQL = (
    "INSERT INTO degree_requirements "
    "(plan_id, category, name, rule_type, min_credits, parent_requirement_id, "
    " source_file, source_page, article) "
    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING requirement_id"
)


async def _write_req(
    conn: Any,
    plan_id: int,
    req: Req,
    parent_id: int | None,
    source_file: str | None,
    counts: dict[str, int],
    code_to_course_id: dict[str, int],
) -> None:
    rid = await conn.fetchval(
        _REQ_SQL,
        plan_id,
        req.category,
        req.name[:200],
        req.rule,
        req.credits,
        parent_id,
        source_file,
        req.page,
        req.article,
    )
    counts["requirements"] += 1
    if req.courses:
        # A requirement lists courses, not spellings. If two listed codes are
        # aliases of the same course, keep one row and preserve a placement flag.
        listed: dict[int, bool] = {}
        for code in req.courses:
            course_id = code_to_course_id.get(normalize_course_code(code))
            if course_id is None:
                continue
            listed[course_id] = listed.get(course_id, False) or (
                code in req.placement_gated
            )
        if listed:
            await conn.executemany(
                "INSERT INTO degree_requirement_courses "
                "(requirement_id, course_id, placement_gated) VALUES ($1, $2, $3)",
                [(rid, course_id, gated) for course_id, gated in listed.items()],
            )
    if req.pattern is not None and req.pattern.kind == "prefix":
        # Patterns are stored with the identity prefix so CSC 3xx matches both
        # CSC and CSCI spellings. Deduplicate after mapping.
        prefixes = sorted({identity_prefix(p) for p in req.pattern.prefixes})
        await conn.executemany(
            "INSERT INTO degree_requirement_patterns "
            "(requirement_id, subject_prefix, min_level, max_level) VALUES ($1, $2, $3, $4)",
            [(rid, p, req.pattern.min_level, req.pattern.max_level) for p in prefixes],
        )
    for child in req.children:
        await _write_req(
            conn, plan_id, child, rid, source_file, counts, code_to_course_id
        )


async def load_into_db(
    pool: Any,
    plan: ParsedPlan,
    resolved: Resolved,
    *,
    program_code: str,
    program_name: str,
    catalog_year: str,
    default_track: str,
    total_credits_override: Decimal | None,
    prune_plans: bool = False,
    core_track: str | None = None,
) -> dict[str, int]:
    counts = {
        "courses": 0,
        "stubs": 0,
        "groups": 0,
        "edges": 0,
        "conditions": 0,
        "plans": 0,
        "requirements": 0,
        "skipped_requirement_courses": 0,
        "pruned_plans": 0,
    }
    by_track = plans_by_track(plan, default_track)
    core_tracks: set[str] = set()
    if core_track:
        core = core_plan(plan)
        if core_track in by_track:
            plan.issue(
                "error",
                f"track {core_track}",
                "--core-plan name is already a track, core plan skipped",
            )
        elif core:
            by_track[core_track] = core
            core_tracks.add(core_track)
    source = plan.source_file or None
    aliases = alias_map()
    specs = [
        CourseSpec(c.code, c.title or c.code, c.credits) for c in plan.courses.values()
    ]
    specs.extend(
        CourseSpec(
            code,
            f"{code} (referenced as prerequisite, not in catalog)",
            Decimal("3.00"),
            is_stub=True,
        )
        for code in resolved.stubs
    )

    async with pool.acquire() as conn:
        async with conn.transaction():
            # 1. Courses and all their codes. Every later row points at course_id.
            synced = await sync_courses(
                conn, specs, aliases, source=source or "load_academic_plan"
            )
            code_to_course_id = synced.code_to_course_id
            counts["courses"] = len(set(code_to_course_id.values()))
            counts["stubs"] = len(synced.stub_codes)

            # D2: never silently drop a required course. All-of requirements are
            # mandatory, so a missing catalog code aborts the transaction; an
            # elective pool can still be satisfied by its other courses, so a
            # missing entry is reported and counted.
            missing_required, missing_optional = _missing_requirement_codes(
                [req for reqs in by_track.values() for req in reqs],
                code_to_course_id,
            )
            for code, where in missing_required:
                plan.issue(
                    "error",
                    where,
                    f"required course {code} is not in the catalog",
                )
            for code, where in missing_optional:
                plan.issue(
                    "warning",
                    where,
                    f"listed course {code} is not in the catalog; skipped",
                )
                counts["skipped_requirement_courses"] += 1
            if missing_required:
                raise ValueError(
                    "required degree-requirement courses are missing from the "
                    "catalog: "
                    + ", ".join(sorted({code for code, _where in missing_required}))
                )

            def course_id_for(code: str) -> int:
                course_id = code_to_course_id.get(normalize_course_code(code))
                if course_id is None:
                    raise ValueError(
                        f"course code {code!r} was not written to the catalog"
                    )
                return course_id

            # 2. Prerequisite rules: replace per course so re-runs never duplicate groups.
            for code, groups in resolved.groups.items():
                course_id = course_id_for(code)
                cell = plan.prereqs[code]
                await conn.execute(
                    "DELETE FROM prerequisite_groups WHERE course_id = $1", course_id
                )
                note = ", ".join(cell.parsed.notes) or None
                for group in groups:
                    gid = await conn.fetchval(
                        "INSERT INTO prerequisite_groups "
                        "(course_id, note, source_file, source_page) "
                        "VALUES ($1, $2, $3, $4) RETURNING group_id",
                        course_id,
                        note,
                        source,
                        cell.page,
                    )
                    await conn.executemany(
                        "INSERT INTO course_prerequisites "
                        "(group_id, course_id, requires_course_id, type) "
                        "VALUES ($1, $2, $3, $4)",
                        [
                            (gid, course_id, course_id_for(ref.code), ref.type)
                            for ref in group
                        ],
                    )
                    counts["groups"] += 1
                    counts["edges"] += len(group)

                p = cell.parsed
                if (
                    p.min_standing
                    or p.min_credits
                    or p.non_course_alternative
                    or p.non_course_text
                ):
                    await conn.execute(
                        "INSERT INTO course_prerequisite_conditions "
                        "(course_id, min_standing, min_credits, non_course_alternative, "
                        " non_course_text, raw_text, source_file, source_page) "
                        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8) "
                        "ON CONFLICT (course_id) DO UPDATE SET "
                        "min_standing = EXCLUDED.min_standing, min_credits = EXCLUDED.min_credits, "
                        "non_course_alternative = EXCLUDED.non_course_alternative, "
                        "non_course_text = EXCLUDED.non_course_text, raw_text = EXCLUDED.raw_text, "
                        "source_file = EXCLUDED.source_file, source_page = EXCLUDED.source_page",
                        course_id,
                        p.min_standing,
                        p.min_credits,
                        p.non_course_alternative,
                        p.non_course_text,
                        p.raw or None,
                        source,
                        cell.page,
                    )
                    counts["conditions"] += 1
                else:
                    await conn.execute(
                        "DELETE FROM course_prerequisite_conditions "
                        "WHERE course_id = $1",
                        course_id,
                    )

            # 3. Program, plans and requirements: replace per (program, track, year).
            program_id = await conn.fetchval(
                "INSERT INTO programs (code, name) VALUES ($1, $2) "
                "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name RETURNING program_id",
                program_code,
                program_name,
            )
            written_keys: list[tuple[str, str]] = []
            for track, reqs in by_track.items():
                computed = sum((r.credits for r in reqs), Decimal(0))
                # The override is the full degree total; never apply it to
                # the shared-core plan, which is smaller by design.
                total = (
                    computed
                    if track in core_tracks
                    else total_credits_override or computed
                )
                if total <= 0:
                    plan.issue(
                        "error", f"track {track}", "total credits is 0, plan skipped"
                    )
                    continue
                await conn.execute(
                    "DELETE FROM degree_plans WHERE program_id = $1 AND track = $2 AND catalog_year = $3",
                    program_id,
                    track,
                    catalog_year,
                )
                plan_id = await conn.fetchval(
                    "INSERT INTO degree_plans (program_id, track, catalog_year, total_credits, source_file) "
                    "VALUES ($1, $2, $3, $4, $5) RETURNING plan_id",
                    program_id,
                    track,
                    catalog_year,
                    total,
                    source,
                )
                counts["plans"] += 1
                written_keys.append((track, catalog_year))
                for req in reqs:
                    await _write_req(
                        conn,
                        plan_id,
                        req,
                        None,
                        source,
                        counts,
                        code_to_course_id,
                    )

            # D5: optional declarative cleanup. Only prune when this run wrote at
            # least one plan, so an accidental empty parse cannot wipe a program.
            if prune_plans and written_keys:
                status = await conn.execute(
                    "DELETE FROM degree_plans dp "
                    "WHERE dp.program_id = $1 "
                    "  AND NOT EXISTS ("
                    "    SELECT 1 FROM unnest($2::text[], $3::text[]) "
                    "      AS loaded(track, catalog_year) "
                    "    WHERE loaded.track = dp.track "
                    "      AND loaded.catalog_year = dp.catalog_year"
                    "  )",
                    program_id,
                    [track for track, _year in written_keys],
                    [year for _track, year in written_keys],
                )
                counts["pruned_plans"] = int(status.rsplit(" ", 1)[-1]) if status else 0
    return counts


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="app.ingestion.load_academic_plan",
        description="Load courses, prerequisites and degree plans from extracted bylaws markdown.",
    )
    p.add_argument(
        "-i", "--input", required=True, type=Path, help="Extracted .md file."
    )
    p.add_argument("--program", required=True, help="Program code, e.g. CS.")
    p.add_argument(
        "--program-name", default=None, help="Program display name (default: code)."
    )
    p.add_argument("--catalog-year", required=True, help="e.g. 2025-2026.")
    p.add_argument(
        "--pages",
        default=None,
        help="Only read these pages, e.g. 24-34. Use one run per program.",
    )
    p.add_argument(
        "--shared-pages",
        default=None,
        help="Pages whose tables are shared by all tracks, e.g. 24-25,28.",
    )
    p.add_argument(
        "--catalog-pages",
        default=None,
        help="Extra pages read only for course catalog rows, e.g. 24-26. "
        "Their requirement tables are ignored.",
    )
    p.add_argument(
        "--track-map",
        action="append",
        default=[],
        metavar="REGEX=SLUG",
        help="Extra track title pattern (checked before the defaults).",
    )
    p.add_argument(
        "--default-track",
        default="general",
        help="Track slug when the document has no track titles.",
    )
    p.add_argument(
        "--total-credits",
        type=Decimal,
        default=None,
        help="Override computed plan total.",
    )
    p.add_argument(
        "--missing",
        choices=("stub", "skip", "fail"),
        default="stub",
        help="Policy for prerequisite codes absent from the catalog.",
    )
    p.add_argument(
        "--dry-run", action="store_true", help="Parse and validate only, no DB access."
    )
    p.add_argument(
        "--prune-plans",
        action="store_true",
        help="Delete plans of this program that this run did not write "
        "(removed tracks or catalog years).",
    )
    p.add_argument(
        "--core-plan",
        metavar="TRACK",
        default=None,
        help="Also write a plan with only the requirements shared by every "
        "track, under this track slug (for example general). Used for "
        "students whose track is not recorded.",
    )
    p.add_argument(
        "--report", type=Path, default=None, help="Write a JSON report here."
    )
    return p


def _summary(
    plan: ParsedPlan,
    resolved: Resolved,
    cycles: list[list[str]],
    db_counts: dict[str, int] | None,
) -> dict[str, Any]:
    return {
        "source_file": plan.source_file,
        "courses": len(plan.courses),
        "requirement_tables": len(plan.tables),
        "study_plan_tables_skipped": plan.plan_tables_skipped,
        "summary_tables_skipped": plan.summary_tables_skipped,
        "study_plan_slots_ignored": plan.plan_slots_ignored,
        "split_rows_merged": plan.split_rows_merged,
        "courses_with_prereq_rules": sum(1 for g in resolved.groups.values() if g),
        "stub_courses": resolved.stubs,
        "cycles": cycles,
        "db": db_counts,
        "tables": table_summaries(plan),
        "issues": [i.__dict__ for i in plan.issues],
    }


async def _run(args: argparse.Namespace) -> int:
    try:
        pages = parse_ranges(args.pages)
        shared = parse_ranges(args.shared_pages)
        catalog_pages = parse_ranges(args.catalog_pages)
        track_map = []
        for item in args.track_map:
            rx, _, slug = item.partition("=")
            if not rx or not slug:
                raise ValueError(f"--track-map expects REGEX=SLUG, got {item!r}")
            track_map.append((rx, slug))
    except ValueError as exc:
        logger.error("%s", exc)
        return EXIT_USAGE

    text = args.input.read_text(encoding="utf-8")
    plan = parse_plan_markdown(
        text,
        source_file=args.input.name,
        pages=pages,
        shared_pages=shared,
        track_map=track_map,
    )
    if not plan.courses:
        logger.error("no course rows found in %s", args.input)
        return EXIT_FAILURE

    if catalog_pages:
        catalog = parse_plan_markdown(
            text,
            source_file=args.input.name,
            pages=catalog_pages,
        )
        merge_catalog_courses(plan, catalog)

    try:
        resolved = resolve_prereqs(plan, args.missing)
    except ValueError as exc:
        logger.error("%s", exc)
        return EXIT_FAILURE

    cycles = find_cycles(resolved.groups)
    for cyc in cycles:
        plan.issue("error", "prerequisites", "cycle: " + " -> ".join(cyc))
    check_requirements(plan, resolved, args.default_track)

    blocked = any(i.level == "error" for i in plan.issues)
    db_counts: dict[str, int] | None = None
    if not args.dry_run and not blocked:
        from app.core.config import settings
        from app.ingestion.store import create_pool, migrate_database

        assert settings.DATABASE_URL is not None
        await migrate_database(settings.DATABASE_URL)
        pool = await create_pool(settings.DATABASE_URL)
        try:
            db_counts = await load_into_db(
                pool,
                plan,
                resolved,
                program_code=args.program,
                program_name=args.program_name or args.program,
                catalog_year=args.catalog_year,
                default_track=args.default_track,
                total_credits_override=args.total_credits,
                prune_plans=args.prune_plans,
                core_track=args.core_plan,
            )
        except ValueError as exc:
            logger.error("%s", exc)
            return EXIT_FAILURE
        finally:
            await pool.close()

    summary = _summary(plan, resolved, cycles, db_counts)
    if args.report:
        args.report.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    print(f"\n=== ACADEMIC LOAD {'(DRY RUN) ' if args.dry_run else ''}===")
    for key in (
        "courses",
        "requirement_tables",
        "study_plan_tables_skipped",
        "summary_tables_skipped",
        "study_plan_slots_ignored",
        "split_rows_merged",
        "courses_with_prereq_rules",
    ):
        print(f"  {key:<27}: {summary[key]}")
    print(f"  stub courses               : {len(resolved.stubs)}")
    if db_counts:
        print(f"  written                    : {db_counts}")
    for issue in plan.issues:
        print(f"  [{issue.level}] {issue.where}: {issue.message}")
    if blocked:
        print("  BLOCKED: fix the error-level issues above, nothing was written.")
    return EXIT_FAILURE if any(i.level == "error" for i in plan.issues) else EXIT_OK


def run_cli(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.input.is_file():
        logger.error("input file not found: %s", args.input)
        return EXIT_USAGE
    return asyncio.run(_run(args))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(run_cli())
