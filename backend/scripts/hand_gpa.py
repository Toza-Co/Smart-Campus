"""Independent GPA calculation from the raw student-records sheet (Task 7.10).

Used to build ``tests/data/transcript_expected_gpa.json`` and to cross-check the
views. It deliberately shares NO code with the loader or the views: it reads
the raw cells with openpyxl and applies the written grade policy
(docs/schema.md, docs/demo_data.md "Grade Policy and GPA"):

* letter grades A+..D, F and WF count in the GPA (points below, the 4.0 scale);
  P, TR, W, WP, I, INC and ungraded rows never count;
* only the latest GPA-counting attempt of a (course, component) counts;
  attempts are ordered chronologically: calendar year, then SPRG < SUMMER < FALL,
  then sheet row order inside a term;
* GPA = sum(credits * points) / sum(credits), rounded half-up to 2 decimals.

Usage (prints masked IDs only)::

    python scripts/hand_gpa.py data/raw/ActiveStudentsAllProg_Anonymized.xlsx \
        061380746 249817734 [--explain 679615069]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Iterable, Optional

import openpyxl

POINTS = {
    "A+": Decimal("4.00"),
    "A": Decimal("4.00"),
    "A-": Decimal("3.70"),
    "B+": Decimal("3.30"),
    "B": Decimal("3.00"),
    "B-": Decimal("2.70"),
    "C+": Decimal("2.30"),
    "C": Decimal("2.00"),
    "C-": Decimal("1.70"),
    "D+": Decimal("1.30"),
    "D": Decimal("1.00"),
    "F": Decimal("0.00"),
    "WF": Decimal("0.00"),
}
SEASON_RANK = {"SPRG": 1, "SUMMER": 2, "FALL": 3}
HEADERS = (
    "Student ID",
    "Year",
    "Term",
    "Course ID",
    "Course Sub Type",
    "Course Section",
    "Credits",
    "Grade",
)


def mask(student_id: str) -> str:
    return "*" * (len(student_id) - 3) + student_id[-3:]


@dataclass(frozen=True)
class Row:
    student_id: str
    year: int
    season: str
    course: str
    sub_type: str
    section: str
    credits: Decimal
    grade: Optional[str]
    order: int  # sheet row number

    @property
    def when(self) -> tuple[int, int, int]:
        return (self.year, SEASON_RANK[self.season], self.order)


# Spellings of the same course in the sheet (confirmed by the project owner:
# there is no ENGL 001A course; "ENGL001-A" is ENGL 001).
SAME_COURSE = {"ENGL001A": "ENGL001"}


def _course_key(raw: object) -> str:
    key = re.sub(r"[^A-Z0-9]", "", str(raw).upper())
    return SAME_COURSE.get(key, key)


def read_rows(path: Path, wanted: set[str]) -> list[Row]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    col: dict[str, int] = {}
    out: list[Row] = []
    for n, cells in enumerate(ws.iter_rows(values_only=True)):
        if not col:
            names = [str(c).strip() if c is not None else "" for c in cells]
            if "Student ID" in names:
                col = {h: names.index(h) for h in HEADERS}
            continue
        sid_cell = cells[col["Student ID"]]
        if sid_cell is None:
            continue
        sid = str(sid_cell).strip().split(".")[0].zfill(9)
        if sid not in wanted:
            continue
        grade = cells[col["Grade"]]
        grade = str(grade).strip().upper() if grade not in (None, "") else None
        out.append(
            Row(
                student_id=sid,
                year=int(str(cells[col["Year"]]).strip().split(".")[0]),
                season=str(cells[col["Term"]]).strip().upper(),
                course=_course_key(cells[col["Course ID"]]),
                sub_type=str(cells[col["Course Sub Type"]]).strip().upper(),
                section=str(cells[col["Course Section"]]).strip(),
                credits=Decimal(str(cells[col["Credits"]] or 0)),
                grade=grade,
                order=n,
            )
        )
    return out


def gpa_for(
    rows: Iterable[Row],
) -> tuple[Optional[Decimal], Decimal, Decimal, list[Row]]:
    """Return (cum_gpa, gpa_credits, quality_points, counted rows)."""
    latest: dict[tuple[str, str], Row] = {}
    for r in sorted(rows, key=lambda r: r.when):
        if r.grade in POINTS:
            latest[(r.course, r.sub_type)] = r  # a later counting attempt replaces
    counted = sorted(latest.values(), key=lambda r: r.when)
    credits = sum((r.credits for r in counted), Decimal("0"))
    qp = sum((r.credits * POINTS[r.grade or ""] for r in counted), Decimal("0"))
    if credits == 0:
        return None, credits, qp, counted
    return (qp / credits).quantize(Decimal("0.01"), ROUND_HALF_UP), credits, qp, counted


def explain(rows: list[Row]) -> str:
    by_key: dict[tuple[str, str], list[Row]] = defaultdict(list)
    for r in sorted(rows, key=lambda r: r.when):
        by_key[(r.course, r.sub_type)].append(r)
    gpa, credits, qp, counted = gpa_for(rows)
    lines = []
    for (course, sub), attempts in by_key.items():
        hist = ", ".join(
            f"{a.year}{a.season} {a.grade or '-'} ({a.credits:g} cr)" for a in attempts
        )
        mark = next(
            (
                f"counts {c.credits:g} x {POINTS[c.grade or '']} = "
                f"{c.credits * POINTS[c.grade or '']}"
                for c in counted
                if (c.course, c.sub_type) == (course, sub)
            ),
            "not in GPA",
        )
        lines.append(f"  {course} {sub}: {hist} -> {mark}")
    lines.append(f"  total {qp} / {credits} = {gpa}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("sheet", type=Path)
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--explain", action="append", default=[])
    args = ap.parse_args(argv)
    wanted = {i.zfill(9) for i in args.ids + args.explain}
    rows = read_rows(args.sheet, wanted)
    result = {}
    for sid in sorted(wanted):
        mine = [r for r in rows if r.student_id == sid]
        gpa, credits, _qp, _ = gpa_for(mine)
        result[mask(sid)] = {
            "cum_gpa": None if gpa is None else str(gpa),
            "gpa_credits": format(credits.normalize(), "f"),
            "rows": len(mine),
        }
        if sid in {e.zfill(9) for e in args.explain}:
            print(f"{mask(sid)}:\n{explain(mine)}", file=sys.stderr)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
