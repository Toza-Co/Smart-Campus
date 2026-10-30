"""Cross-check the academic loader against independent parts of the same bylaws file.

OVERVIEW
--------
The loader (``app.ingestion.load_academic_plan``) turns bylaws tables into courses,
prerequisites and degree requirements. This script asks: "did it read the file
correctly?" It re-reads the same markdown in three independent ways and compares
the results with what the loader produced.

It is READ-ONLY: it parses the markdown with the loader's pure functions and never
touches the database. Run it after every ``load_academic_plan --dry-run`` and
before the real load.

THE THREE CHECKS
----------------
1. coverage     Scan every table row on the selected pages and collect each course
                code that starts a row. Every one of them must be in the loaded
                catalog (study-plan-only codes are excused). A missing code is a
                PROBLEM and makes the exit code 1. Also lists loaded courses that
                belong to no requirement ("orphans").
2. details      The bylaws contain "Course Code / Course Title / Prerequisite"
                description blocks. For every loaded course that has one, compare
                the table title and the table prerequisites with the block.
                Differences are PRINTED, not counted as problems: the blocks are
                shared by several programs, so an extra "or BMD 241" alternative
                is not necessarily an error.
3. study plan   Collect the course codes in the suggested study plan tables, which
                the loader skips on purpose, and list those that no loaded
                requirement contains ("PLAN-ONLY"). This can reveal a course that
                a requirement table forgot.

LISTING MODE (--list)
---------------------
Prints every requirement table with its rule, credits, placement-gated courses,
and one line per course (code, credits, title, prerequisites), then a per-track
summary (total credits, requirement count, distinct courses). Use it to compare
the loader's output with the PDF page by page. ``--list`` stops after printing
unless ``--check`` is also given. ``--track`` limits the listing to one track.

FUNCTION GUIDE
--------------
Independent readers (do not use the loader's requirement logic)
    description_blocks   {code: (title, prerequisite text, line)} from the
                         description blocks. Titles and prerequisites wrap onto
                         following rows, so all cells are joined until the next
                         "Course Aim" / "Course contents" row
    raw_row_codes        {code: page} for every code that starts a table row on
                         the selected pages
    study_plan_codes     {code: page} for codes inside study plan tables. A plan
                         region starts at a "study plan" title and ends at the
                         next requirement label

Helpers
    _cells               split a pipe row into stripped cells
    _norm                lowercase and strip non-alphanumerics, for title comparison
    _prereq_text         one-line display of parsed prerequisites
                         (AND between groups, "or" inside, "*" = corequisite)

Entry points
    run                  runs the listing and the three checks, returns the exit code
    main                 argparse wrapper

READING THE OUTPUT
------------------
    MISSING  code    a row-leading code on the selected pages is not in the catalog
    TITLE    code    table title and description title differ (prefix matches are
                     ignored, since titles often wrap)
    PREREQ   code    table prerequisites and description prerequisites differ
    PLAN-ONLY code   in a study plan, in no loaded requirement

LIMITS
------
It cannot detect a course placed in the wrong table, a wrong credit value, or a
wrong pool. For those, read the ``--list`` output against the PDF.

USAGE (from ``backend/``)
-------------------------
    python -m scripts.verify_academic -i data/extracted/cs_new_bylaws_25.md \\
        --pages 24-34 --shared-pages 24-25,28 [--list] [--check] [--track media_informatics]

EXIT CODES
----------
    0  no course code is missing
    1  at least one row-leading course code was not loaded
    2  input file not found
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ingestion.load_academic_plan import (  # noqa: E402
    _PAGE_RE,
    _course_shape,
    _is_separator,
    _split_row,
    parse_plan_markdown,
    parse_ranges,
    plans_by_track,
)
from app.services.prereq_parser import normalize_code, parse_prerequisites  # noqa: E402

_CODE = re.compile(r"[A-Z]{2,5}\s?\d{3,4}")
_norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())  # noqa: E731


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


# --------------------------------------------------------------------------- #
# Independent readers
# --------------------------------------------------------------------------- #
def description_blocks(lines: list[str]) -> dict[str, tuple[str, str, int]]:
    """``{code: (title, prerequisite text, line)}`` from the course description blocks.

    Titles and prerequisites wrap onto the following rows, so every cell until the next
    ``Course Aim`` / ``Course contents`` row is joined.
    """
    out: dict[str, tuple[str, str, int]] = {}
    for i, line in enumerate(lines):
        if not (line.startswith("|") and "Course Code:" in line):
            continue
        cells = _cells(line)
        code = next((c for c in cells if _CODE.fullmatch(c)), None)
        if not code:
            continue
        k = next((j for j, c in enumerate(cells) if c.startswith("Course Title")), None)
        title = [c for c in cells[k + 1 :] if c] if k is not None else []
        prereq: list[str] = []
        seen_prereq = False
        j = i + 1
        while j < len(lines) and lines[j].startswith("|"):
            row = _cells(lines[j])
            if row and row[0].startswith(
                ("Course Aim", "Course contents", "Course Contents")
            ):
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
    return out


def raw_row_codes(lines: list[str], pages: set[int] | None) -> dict[str, int]:
    """Every course code that starts a table row on the selected pages (``{code: page}``)."""
    found: dict[str, int] = {}
    page: int | None = None
    for line in lines:
        s = line.strip()
        if s.startswith("<!--"):
            m = _PAGE_RE.search(s)
            if m:
                page = int(m.group(1))
            continue
        if not s.startswith("|") or (pages is not None and page not in pages):
            continue
        cells = _split_row(s)
        if _is_separator(cells):
            continue
        for c in cells[:3]:
            c = re.sub(r"\s+", " ", c).strip()
            if re.fullmatch(r"[A-Z]{2,5}\s?\d{3,4}", c):
                found.setdefault(normalize_code(c), page or 0)
                break
    return found


def study_plan_codes(lines: list[str], pages: set[int] | None) -> dict[str, int]:
    """Course codes that appear in the suggested study plan tables (``{code: page}``)."""
    found: dict[str, int] = {}
    page: int | None = None
    in_plan = False
    for line in lines:
        s = line.strip()
        if s.startswith("<!--"):
            m = _PAGE_RE.search(s)
            if m:
                page = int(m.group(1))
            continue
        if pages is not None and page not in pages:
            continue
        if re.search(r"study\s+plan", s, re.IGNORECASE):
            in_plan = True
        if not s.startswith("|"):
            continue
        cells = _split_row(s)
        if _is_separator(cells):
            continue
        if re.search(
            r"credit\s+hours|compulsory|select\s+\d", " ".join(cells), re.IGNORECASE
        ) and not re.search(r"semester|year", " ".join(cells), re.IGNORECASE):
            in_plan = False
        if in_plan:
            for c in cells:
                for m in re.finditer(
                    r"(?<![A-Za-z0-9/])([A-Z]{2,5})\s?(\d{3,4})(?!\d)", c
                ):
                    found.setdefault(f"{m.group(1)} {m.group(2)}", page or 0)
    return found


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def _prereq_text(p) -> str:
    parts = [
        " or ".join(r.code + ("*" if r.type == "corequisite" else "") for r in g)
        for g in p.groups
    ]
    extra = [
        x
        for x in (
            p.min_standing and f"{p.min_standing} standing",
            p.min_credits and f"{p.min_credits} credit hours",
            p.non_course_alternative and f"or {p.non_course_alternative}",
            p.non_course_text,
        )
        if x
    ]
    return "; ".join([" AND ".join(parts)] * bool(parts) + extra) or "-"


def run(args: argparse.Namespace) -> int:
    pages = parse_ranges(args.pages)
    shared = parse_ranges(args.shared_pages)
    text = args.input.read_text(encoding="utf-8")
    lines = text.splitlines()
    plan = parse_plan_markdown(
        text, source_file=args.input.name, pages=pages, shared_pages=shared
    )
    problems = 0

    # -- listing -------------------------------------------------------------- #
    if args.list:
        for t in plan.tables:
            if args.track and t.track not in (None, args.track):
                continue
            print(f"\n##### page {t.page} | {t.track or 'ALL TRACKS'} | {t.name}")
            for r in t.reqs:
                gated = (
                    f"  [placement-gated: {', '.join(sorted(r.placement_gated))}]"
                    if r.placement_gated
                    else ""
                )
                print(f"\n  [{r.rule}] {r.name} - {r.credits} credits{gated}")
                for code in r.courses:
                    cr = r.credit_of.get(code)
                    print(
                        f"    {code:<9} {cr!s:>2}  {plan.courses[code].title[:52]:<52}  <- {_prereq_text(plan.prereqs[code].parsed)}"
                    )
        for track, reqs in plans_by_track(plan, "general").items():
            if not args.track or track == args.track:
                n = len({c for r in reqs for c in r.courses})
                print(
                    f"\n===== {track}: {sum(r.credits for r in reqs)} credits, {len(reqs)} requirements, {n} distinct courses"
                )
        if not args.check:
            return 0

    # -- 1. coverage ---------------------------------------------------------- #
    loaded = set(plan.courses)
    raw = raw_row_codes(lines, pages)
    plan_pages = study_plan_codes(lines, pages)
    in_req = {
        c
        for _t, rs in plans_by_track(plan, "general").items()
        for r in rs
        for c in r.courses
    }
    print(
        "\n== 1. coverage (every row-leading course code on the selected pages is loaded)"
    )
    miss = {c: p for c, p in raw.items() if c not in loaded and c not in plan_pages}
    print(
        f"   row codes found: {len(raw)} | loaded: {len(loaded)} | missing: {len(miss)}"
    )
    for c, p in sorted(miss.items()):
        print(f"   MISSING {c} (page {p})")
    problems += len(miss)
    orphan = sorted(loaded - in_req)
    print(f"   loaded but in no requirement: {orphan or 'none'}")

    # -- 2. description blocks ------------------------------------------------- #
    desc = description_blocks(lines)
    print("\n== 2. course description blocks (title and prerequisite)")
    no_desc = sorted(c for c in loaded if c not in desc)
    print(
        f"   courses without a description block (nothing to compare): {no_desc or 'none'}"
    )
    tdiff, pdiff = [], []
    for code, c in plan.courses.items():
        if code not in desc:
            continue
        d_title, d_pre, ln = desc[code]
        a, b = _norm(c.title), _norm(d_title)
        if a and b and a != b and not a.startswith(b) and not b.startswith(a):
            tdiff.append((code, c.title, d_title, ln))
        mine = {tuple(sorted(g)) for g in plan.prereqs[code].parsed.group_codes()}
        theirs = {
            tuple(sorted(g))
            for g in parse_prerequisites(
                re.sub(r"([A-Z]{2,5})(\d{3})", r"\1 \2", d_pre)
            ).group_codes()
        }
        if mine != theirs:
            pdiff.append((code, sorted(mine), sorted(theirs), d_pre, ln))
    print(f"   title differences (prefix matches ignored): {len(tdiff)}")
    for code, mine, theirs, ln in tdiff:
        print(f"   TITLE {code}: table {mine!r} vs description {theirs!r} (line {ln})")
    print(f"   prerequisite differences: {len(pdiff)}")
    for code, mine, theirs, raw_pre, ln in pdiff:
        print(
            f"   PREREQ {code}: table {mine} vs description {theirs} (line {ln}) {raw_pre!r}"
        )

    # -- 3. study plan ---------------------------------------------------------- #
    print(
        "\n== 3. suggested study plan (codes listed there that the requirements do not contain)"
    )
    only_plan = {c: p for c, p in plan_pages.items() if c not in in_req}
    print(
        f"   study plan codes: {len(plan_pages)} | not in any loaded requirement: {len(only_plan)}"
    )
    for c, p in sorted(only_plan.items()):
        print(f"   PLAN-ONLY {c} (page {p})")
    print(
        "\nRead the listing against the PDF for credits and pool membership: "
        "this script cannot see a course that is in the wrong table."
    )
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="verify_academic", description=__doc__.split("\n")[0]
    )
    p.add_argument("-i", "--input", required=True, type=Path)
    p.add_argument("--pages", default=None)
    p.add_argument("--shared-pages", default=None)
    p.add_argument(
        "--list",
        action="store_true",
        help="Print every table with its courses and prerequisites, then stop.",
    )
    p.add_argument(
        "--check", action="store_true", help="With --list, also run the cross-checks."
    )
    p.add_argument("--track", default=None, help="Limit --list to one track slug.")
    args = p.parse_args(argv)
    if not args.input.is_file():
        print(f"input file not found: {args.input}", file=sys.stderr)
        return 2
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
