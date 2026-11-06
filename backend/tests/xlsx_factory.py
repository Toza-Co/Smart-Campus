"""Tiny helper for building enrollment ``.xlsx`` workbooks in tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import openpyxl

HEADER: tuple[str, ...] = (
    "Student ID",
    "Year",
    "Term",
    "Curriculum",
    "Department",
    "Course ID",
    "Course Sub Type",
    "Course Section",
    "Credits",
    "Grade",
)

_SENTINEL = object()


def record(
    *,
    student_id: Any = 1001,
    year: Any = 2023,
    term: Any = "FALL",
    curriculum: Any = "CS25",
    department: Any = "CS",
    course_id: Any = "CSC 205",
    course_sub_type: Any = "LECT",
    course_section: Any = "01",
    credits: Any = 3.0,
    grade: Any = "B+",
) -> dict[str, Any]:
    """Return one enrollment record dict keyed by the standard header names."""
    return {
        "Student ID": student_id,
        "Year": year,
        "Term": term,
        "Curriculum": curriculum,
        "Department": department,
        "Course ID": course_id,
        "Course Sub Type": course_sub_type,
        "Course Section": course_section,
        "Credits": credits,
        "Grade": grade,
    }


def build_workbook(
    path: Path,
    rows: Sequence[Mapping[str, Any] | Sequence[Any]],
    *,
    header: Sequence[str] = HEADER,
    sheet: str = "ActiveStudentsAllProg",
    title_rows: Sequence[Sequence[Any]] = (),
    extra_sheets: Sequence[str] = (),
) -> Path:
    """Create and save an ``.xlsx`` workbook at ``path`` and return ``path``."""
    wb = openpyxl.Workbook()
    default_ws = wb.active
    assert default_ws is not None

    if extra_sheets:
        default_ws.title = extra_sheets[0]
        for name in extra_sheets[1:]:
            wb.create_sheet(title=name)
        ws = wb.create_sheet(title=sheet)
    else:
        default_ws.title = sheet
        ws = default_ws

    for title_row in title_rows:
        ws.append(list(title_row))

    ws.append(list(header))

    for row in rows:
        if isinstance(row, Mapping):
            ws.append([row.get(col) for col in header])
        else:
            ws.append(list(row))

    wb.save(path)
    wb.close()
    return path
