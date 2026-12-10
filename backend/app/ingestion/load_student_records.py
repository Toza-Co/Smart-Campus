"""Load a student-enrollment workbook (ActiveStudentsAllProg style) into Postgres.

OVERVIEW
--------
Reads the .xlsx with ``app.services.document_parser.parse_student_records`` and
writes ``students``, ``terms`` and ``enrollments`` (migration 0005) in ONE
transaction. No YAML is produced.

Pipeline:

    xlsx --parse_student_records--> EnrollmentRow list
         --prepare----------------> Prepared      (pure, no I/O)
         --load_into_db-----------> students, terms, courses (stubs), enrollments

GRAIN
-----
One enrollment row per (student, term, course_id, sub_type, section). A course
with a lecture and a lab gives two rows. Re-running the same file updates rows
in place, so it is safe to repeat. The unique key uses ``course_id``, not the
spelling, so changing ``CSC 205`` to ``CSCI 205`` in a later export updates the
same attempt.

COURSE CODES
------------
``Course ID`` is normalised with ``prereq_parser.normalize_code`` ('CSC103' ->
'CSC 103') and stored with the spelling the transcript used. ``course_registry``
then attaches that code to a course: ``CSCI 205`` is an alias of ``CSC 205``,
``MATH 211I`` is the AI variant of ``MATH 211``, slash cells such as
``HUMA001/101`` attach every code, and ``data/course_aliases.csv`` supplies
arbitrary aliases such as ``HUMA 001``/``HUMA 101``. The resolved
``courses.course_id`` is written on the enrollment next to the exact code.

A code that is not in the catalog gets a course with that code as its primary
code (title = the code) so the foreign key holds, the same policy as
``load_academic_plan --missing stub``. The report lists them.

REPEATED COURSES
----------------
Every attempt is stored (each term is its own row). Which attempt counts in the GPA
is decided by the views in scripts/repeatable/R002_views.sql: only the latest graded
attempt of a course counts.

TERMS
-----
The sheet's year is the CALENDAR year of the term (Spring 2025 is 2025SPRG and
comes before Fall 2025, 2025FALL). The calendar order inside a year is SPRG,
SUMMER, FALL:
term_id = year + term code (2025FALL), term_order = year * 10 + 1 (SPRG) /
2 (SUMMER) / 3 (FALL), academic_year = '2025-2026' for FALL and '2024-2025' for
SPRG and SUMMER (the academic year runs from Fall to Summer).

GRADES
------
Every grade used by the file must exist in ``grade_scale`` (the migration seeds
them). Unknown grades stop the load before anything is written.

OPTIONS
-------
    --dry-run   parse and report, no database access
    --replace   delete all existing enrollments of the students in the file
                first, so a smaller re-export does not leave stale rows

USAGE (from ``backend/``)
-------------------------
    python -m app.ingestion.load_student_records \\
        -i data/raw/ActiveStudentsAllProg_Anonymized.xlsx --dry-run
    python -m app.ingestion.load_student_records \\
        -i data/raw/ActiveStudentsAllProg_Anonymized.xlsx

EXIT CODES
----------
    0 success, 1 parse or load failure, 2 invalid usage
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.course_codes import normalize_course_code
from app.services.course_registry import CourseSpec, alias_map, sync_courses
from app.services.document_parser import (
    DocumentParserError,
    EnrollmentRow,
    parse_student_records,
)
from app.services.prereq_parser import normalize_code

logger = logging.getLogger("smartcampus.load_student_records")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2

# Calendar order inside a year. The sheet's year is the calendar year: in the
# anonymized export, "failed in SPRG, passed in FALL of the same year" occurs
# 316 times and the reverse 16 times, and the current term (2026FALL) is the
# only ungraded one while 2026SPRG and 2026SUMMER are graded.
_SEASON_RANK = {"SPRG": 1, "SUMMER": 2, "FALL": 3}

_STUB_CREDITS = Decimal("3.00")


# --------------------------------------------------------------------------- #
# Pure preparation
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class TermRow:
    term_id: str
    academic_year: str
    season: str
    term_order: int


def term_for(year: int, season: str) -> TermRow:
    """2025, 'FALL' -> TermRow('2025FALL', '2025-2026', 'FALL', 20253).

    2025, 'SPRG' -> TermRow('2025SPRG', '2024-2025', 'SPRG', 20251).
    """
    start = year if season == "FALL" else year - 1
    return TermRow(
        term_id=f"{year}{season}",
        academic_year=f"{start}-{start + 1}",
        season=season,
        term_order=year * 10 + _SEASON_RANK[season],
    )


# Source key: (student_id, term_id, course_code, sub_type, section)
EnrollmentKey = tuple[int, str, str, str, str]
# Database key: the same grain with course_id in place of the spelling
EnrollmentDbKey = tuple[int, str, int, str, str]
# (curriculum, department, credits, grade)
EnrollmentValue = tuple[str, str, Decimal, str | None]


@dataclass
class LoadResult:
    counts: dict[str, int]
    stub_codes: list[str]


@dataclass
class Prepared:
    # student_id -> (curriculum, department) taken from the student's latest term
    students: dict[int, tuple[str, str]] = field(default_factory=dict)
    terms: dict[str, TermRow] = field(default_factory=dict)
    enrollments: dict[EnrollmentKey, EnrollmentValue] = field(default_factory=dict)
    course_inputs: set[str] = field(default_factory=set)
    duplicates: int = 0
    # A bounded sample of the source keys that were overwritten, for the loader
    # report. Keeping every key could be large on a bad export.
    duplicate_keys: list[EnrollmentKey] = field(default_factory=list)

    @property
    def duplicate_key_sample(self) -> list[EnrollmentKey]:
        return self.duplicate_keys[:20]

    @property
    def course_codes(self) -> list[str]:
        return sorted({key[2] for key in self.enrollments})

    @property
    def sections(self) -> list[str]:
        return sorted({key[4] for key in self.enrollments})

    @property
    def grades_used(self) -> set[str]:
        return {v[3] for v in self.enrollments.values() if v[3]}


def prepare(rows: list[EnrollmentRow]) -> Prepared:
    """Turn parsed rows into the three table payloads (pure).

    Rows that repeat the same key keep the last one and are counted in
    ``duplicates``.
    """
    out = Prepared()
    latest_order: dict[int, int] = {}
    for row in rows:
        term = term_for(row.academic_year, row.term)
        out.terms[term.term_id] = term
        if (
            row.student_id not in latest_order
            or term.term_order >= latest_order[row.student_id]
        ):
            latest_order[row.student_id] = term.term_order
            out.students[row.student_id] = (row.curriculum, row.department)
        raw_code = row.course_id.strip().upper()
        out.course_inputs.add(raw_code)
        key: EnrollmentKey = (
            row.student_id,
            term.term_id,
            normalize_code(raw_code),
            row.course_sub_type,
            row.course_section,
        )
        if key in out.enrollments:
            out.duplicates += 1
            if len(out.duplicate_keys) < 20:
                out.duplicate_keys.append(key)
        out.enrollments[key] = (
            row.curriculum,
            row.department,
            Decimal(str(row.credits)),
            row.grade,
        )
    return out


# --------------------------------------------------------------------------- #
# Database writer
# --------------------------------------------------------------------------- #
_ENROLLMENT_SQL = (
    "INSERT INTO enrollments "
    "(student_id, term_id, course_id, course_code, sub_type, section, curriculum, "
    " department, credits, grade) "
    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) "
    "ON CONFLICT ON CONSTRAINT uq_enrollment_attempt DO UPDATE SET "
    "course_code = EXCLUDED.course_code, "
    "curriculum = EXCLUDED.curriculum, department = EXCLUDED.department, "
    "credits = EXCLUDED.credits, grade = EXCLUDED.grade"
)


async def load_into_db(
    pool: Any, prepared: Prepared, *, replace: bool = False
) -> LoadResult:
    """Write everything in one transaction and return row counts and stub codes."""
    known = {r["grade"] for r in await pool.fetch("SELECT grade FROM grade_scale")}
    missing = sorted(prepared.grades_used - known)
    if missing:
        raise ValueError(
            "grades missing from grade_scale: "
            + ", ".join(missing)
            + " (add them before loading)"
        )

    counts = {
        "students": len(prepared.students),
        "terms": len(prepared.terms),
        "stub_courses": 0,
        "enrollments": len(prepared.enrollments),
        "course_id_collisions": 0,
        "deleted": 0,
    }
    specs = [
        CourseSpec(
            raw,
            f"{normalize_course_code(raw)} (from enrollment export, not in catalog)",
            _STUB_CREDITS,
            is_stub=True,
        )
        for raw in sorted(prepared.course_inputs)
    ]
    async with pool.acquire() as conn:
        async with conn.transaction():
            synced = await sync_courses(
                conn, specs, alias_map(), source="load_student_records"
            )
            stubs = synced.stub_codes
            counts["stub_courses"] = len(stubs)

            # The source key keeps the spelling for diagnostics, but the database
            # key is the course. Two spellings of one attempt therefore update the
            # same row instead of creating a duplicate that would count twice in GPA.
            rows: dict[EnrollmentDbKey, tuple] = {}
            for key, value in prepared.enrollments.items():
                student_id, term_id, course_code, sub_type, section = key
                course_id = synced.code_to_course_id.get(course_code)
                if course_id is None:
                    raise ValueError(
                        f"course code {course_code!r} could not be resolved to a course"
                    )
                db_key: EnrollmentDbKey = (
                    student_id,
                    term_id,
                    course_id,
                    sub_type,
                    section,
                )
                if db_key in rows:
                    counts["course_id_collisions"] += 1
                rows[db_key] = (
                    student_id,
                    term_id,
                    course_id,
                    course_code,
                    sub_type,
                    section,
                    *value,
                )
            counts["enrollments"] = len(rows)

            await conn.executemany(
                "INSERT INTO terms (term_id, academic_year, season, term_order) "
                "VALUES ($1, $2, $3, $4) ON CONFLICT (term_id) DO NOTHING",
                [
                    (t.term_id, t.academic_year, t.season, t.term_order)
                    for t in prepared.terms.values()
                ],
            )
            await conn.executemany(
                "INSERT INTO students (student_id, curriculum, department) "
                "VALUES ($1, $2, $3) ON CONFLICT (student_id) DO UPDATE SET "
                "curriculum = EXCLUDED.curriculum, department = EXCLUDED.department",
                [(sid, cur, dep) for sid, (cur, dep) in prepared.students.items()],
            )
            if replace:
                status = await conn.execute(
                    "DELETE FROM enrollments WHERE student_id = ANY($1::bigint[])",
                    list(prepared.students),
                )
                counts["deleted"] = int(status.rsplit(" ", 1)[-1])
            await conn.executemany(_ENROLLMENT_SQL, list(rows.values()))
    return LoadResult(counts=counts, stub_codes=stubs)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="app.ingestion.load_student_records",
        description="Load an enrollment workbook straight into PostgreSQL.",
    )
    p.add_argument("-i", "--input", required=True, type=Path, help=".xlsx file.")
    p.add_argument("--sheet", default=None, help="Worksheet name (default: auto).")
    p.add_argument("--dry-run", action="store_true", help="Parse and report only.")
    p.add_argument(
        "--replace",
        action="store_true",
        help="Delete existing enrollments of the students in the file first.",
    )
    return p


async def _run(args: argparse.Namespace) -> int:
    try:
        result = parse_student_records(args.input, sheet_name=args.sheet)
    except DocumentParserError as exc:
        logger.error("%s", exc)
        return EXIT_FAILURE

    prepared = prepare(result.rows)
    print(f"\n=== STUDENT RECORDS {'(DRY RUN) ' if args.dry_run else ''}===")
    print(f"  sheet               : {result.sheet_name}")
    print(f"  rows read / valid   : {result.total_rows} / {result.valid_rows}")
    print(f"  rows skipped        : {result.skipped_rows}")
    print(f"  students            : {len(prepared.students)}")
    print(f"  terms               : {len(prepared.terms)}")
    print(f"  distinct courses    : {len(prepared.course_codes)}")
    print(f"  enrollment rows     : {len(prepared.enrollments)}")
    print(f"  duplicate keys      : {prepared.duplicates}")
    for key in prepared.duplicate_key_sample:
        print(f"    overwritten       : {key}")
    sections = prepared.sections
    print(
        f"  distinct sections   : {len(sections)} "
        f"({', '.join(sections[:12])}{' ...' if len(sections) > 12 else ''})"
    )
    print(f"  grades used         : {', '.join(sorted(prepared.grades_used)) or '-'}")
    for idx, msg in result.row_errors[:20]:
        print(f"  [skipped] row {idx}: {msg}")
    if len(result.row_errors) > 20:
        print(f"  ... {len(result.row_errors) - 20} more skipped rows")

    if args.dry_run:
        return EXIT_OK
    if not prepared.enrollments:
        logger.error("no valid rows to load")
        return EXIT_FAILURE

    from app.core.config import settings
    from app.ingestion.store import create_pool, migrate_database

    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL)
    try:
        loaded = await load_into_db(pool, prepared, replace=args.replace)
    except ValueError as exc:
        logger.error("%s", exc)
        return EXIT_FAILURE
    finally:
        await pool.close()
    print(f"  written             : {loaded.counts}")
    if loaded.stub_codes:
        print(
            f"  stub courses ({len(loaded.stub_codes)}) not in the catalog: "
            + ", ".join(loaded.stub_codes)
        )
    return EXIT_OK


def run_cli(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.input.is_file():
        logger.error("input file not found: %s", args.input)
        return EXIT_USAGE
    return asyncio.run(_run(args))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(run_cli())
