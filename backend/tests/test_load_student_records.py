"""Tests for the student-records loader (pure parts, no database).

Covers term ids and ordering, the one-row-per-component grain, course code
normalisation, duplicate handling, the latest-term student attributes, and that the
migration defines the unique key the loader upserts on. ``load_into_db`` runs against a
recording fake pool (write order, stub courses, grade check, --replace, upsert columns),
and the CLI is checked on tiny real workbooks (dry run, failures, no database needed).
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest

from app.ingestion.load_student_records import load_into_db, prepare, run_cli, term_for
from app.services.document_parser import EnrollmentRow
from tests.xlsx_factory import build_workbook, record


def row(**kw) -> EnrollmentRow:
    base = dict(
        student_id=1,
        academic_year=2023,
        term="FALL",
        curriculum="CS25",
        department="CS",
        course_id="CSC205",
        course_sub_type="LECT",
        course_section="01",
        credits=3.0,
        grade="B+",
    )
    base.update(kw)
    return EnrollmentRow(**base)


def test_term_ids_and_order_follow_the_calendar_year():
    spring, summer, fall = (term_for(2023, s) for s in ("SPRG", "SUMMER", "FALL"))
    assert (fall.term_id, fall.academic_year) == ("2023FALL", "2023-2024")
    assert (spring.term_id, spring.academic_year) == ("2023SPRG", "2022-2023")
    assert summer.academic_year == "2022-2023"
    # Calendar order: Spring, Summer, Fall of the same year, then next Spring.
    assert spring.term_order < summer.term_order < fall.term_order
    assert fall.term_order < term_for(2024, "SPRG").term_order


def test_lecture_and_lab_are_separate_rows():
    p = prepare(
        [
            row(),
            row(course_sub_type="LAB", credits=0.0, grade=None),
        ]
    )
    assert len(p.enrollments) == 2
    assert p.course_codes == ["CSC 205"]  # normalised to the catalog format


def test_lowercase_course_ids_are_normalised():
    p = prepare(
        [row(course_id="csc205"), row(course_id=" CSC 205 ", course_section="02")]
    )
    assert p.course_codes == ["CSC 205"]


def test_sections_are_reported_as_distinct_strings():
    p = prepare(
        [
            row(course_section="01"),
            row(course_section="02"),
            row(course_section="01", term="SPRG"),
        ]
    )
    assert p.sections == ["01", "02"]


def test_same_key_is_counted_as_duplicate_and_last_row_wins():
    p = prepare([row(grade="C"), row(grade="A")])
    assert p.duplicates == 1
    (value,) = p.enrollments.values()
    assert value[3] == "A" and value[2] == Decimal("3.0")


def test_different_section_or_term_is_a_different_attempt():
    p = prepare([row(), row(course_section="02"), row(term="SPRG")])
    assert len(p.enrollments) == 3 and p.duplicates == 0


def test_student_takes_curriculum_from_latest_term():
    p = prepare(
        [
            row(academic_year=2024, curriculum="CS25", department="CS"),
            row(academic_year=2022, curriculum="OLD", department="IT"),
        ]
    )
    assert p.students == {1: ("CS25", "CS")}


def test_grades_used_ignores_in_progress_rows():
    p = prepare([row(grade=None), row(course_id="MATH121", grade="W")])
    assert p.grades_used == {"W"}


def test_enrollment_migration_defines_the_grain_the_loader_conflicts_on():
    sql = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "migrations"
        / "0005_student_records.sql"
    ).read_text(encoding="utf-8")
    assert "course_id      BIGINT NOT NULL REFERENCES courses(course_id)" in sql
    assert "CONSTRAINT uq_enrollment_attempt" in sql
    assert "UNIQUE (student_id, term_id, course_id, sub_type, section)" in sql


# --------------------------------------------------------------------------- #
# load_into_db against a recording fake pool
# --------------------------------------------------------------------------- #
class FakeConn:
    def __init__(self, pool):
        self.pool = pool
        self.log = pool.log
        self._next_course_id = 100

    def transaction(self):
        log = self.log

        class _Tx:
            async def __aenter__(s):
                log.append(("tx", "begin", ()))

            async def __aexit__(s, *exc):
                log.append(("tx", "end", ()))
                return False

        return _Tx()

    async def fetch(self, sql, *args):
        self.log.append(("fetch", sql, args))
        if "FROM course_codes" in sql:
            wanted = set(args[0])
            return [
                {"code": c, "course_id": self.pool.course_ids[c]}
                for c in self.pool.existing_courses
                if c in wanted
            ]
        if "FROM courses" in sql:
            return []
        return []

    async def fetchval(self, sql, *args):
        self.log.append(("fetchval", sql, args))
        if "INSERT INTO courses" in sql:
            course_id = self._next_course_id
            self._next_course_id += 1
            return course_id
        return None

    async def executemany(self, sql, rows):
        self.log.append(("executemany", sql, list(rows)))

    async def execute(self, sql, *args):
        self.log.append(("execute", sql, args))
        return f"DELETE {self.pool.deleted}"


class FakePool:
    def __init__(
        self, grades=("A", "B+", "C", "F", "W"), existing_courses=(), deleted=0
    ):
        self.log: list[tuple] = []
        self.grades = grades
        self.existing_courses = tuple(existing_courses)
        self.course_ids = {
            code: 1 + index for index, code in enumerate(self.existing_courses)
        }
        self.deleted = deleted

    async def fetch(self, sql, *args):
        self.log.append(("pool.fetch", sql, args))
        return [{"grade": g} for g in self.grades]

    def acquire(self):
        conn = FakeConn(self)

        class _Acq:
            async def __aenter__(s):
                return conn

            async def __aexit__(s, *exc):
                return False

        return _Acq()


def load(rows, **pool_kw):
    pool = FakePool(**pool_kw)
    return pool, asyncio.run(load_into_db(pool, prepare(rows)))


def index_of(log, needle, kind=None):
    for i, (k, sql, _a) in enumerate(log):
        if needle in sql and (kind is None or k == kind):
            return i
    raise AssertionError(f"{needle!r} not found")


def inserted(log, needle):
    return [r for k, sql, rs in log if k == "executemany" and needle in sql for r in rs]


def course_inserts(log):
    return [
        args
        for kind, sql, args in log
        if kind == "fetchval" and "INSERT INTO courses" in sql
    ]


def test_load_writes_in_dependency_order_inside_one_transaction():
    pool, _ = load([row()])
    log = pool.log
    assert sum(1 for k, *_ in log if k == "tx") == 2
    order = [
        index_of(log, "INSERT INTO courses"),
        index_of(log, "INSERT INTO terms"),
        index_of(log, "INSERT INTO students"),
        index_of(log, "INSERT INTO enrollments"),
    ]
    assert order == sorted(order)
    assert index_of(log, "SELECT grade FROM grade_scale") < index_of(log, "begin", "tx")


def test_missing_courses_get_stub_rows_and_are_reported():
    rows = [row(), row(course_id="MATH121"), row(course_id="PHYS 101")]
    pool, result = load(rows, existing_courses=("CSC 205",))
    stubs = course_inserts(pool.log)
    assert sorted(s[0] for s in stubs) == ["MATH 121", "PHYS 101"]
    assert all(s[2] == Decimal("3.00") and "not in catalog" in s[1] for s in stubs)
    assert result.stub_codes == ["MATH 121", "PHYS 101"]
    assert result.counts["stub_courses"] == 2


def test_no_stub_insert_when_every_course_exists():
    pool, result = load([row()], existing_courses=("CSC 205",))
    assert not course_inserts(pool.log)
    assert result.stub_codes == [] and result.counts["stub_courses"] == 0


def test_unknown_grade_stops_before_anything_is_written():
    pool = FakePool(grades=("A", "B+"))
    with pytest.raises(ValueError, match="grade_scale") as info:
        asyncio.run(
            load_into_db(
                pool, prepare([row(grade="WF"), row(course_id="MATH 121", grade="A")])
            )
        )
    assert "WF" in str(info.value)
    assert [k for k, *_ in pool.log] == ["pool.fetch"]  # no transaction, no writes


def test_in_progress_rows_do_not_need_a_grade_scale_entry():
    pool, result = load([row(grade=None)], grades=())
    assert result.counts["enrollments"] == 1


def test_enrollment_rows_follow_the_column_order_of_the_insert():
    pool, _ = load([row(student_id=7, credits=3.0, grade="A")])
    (enrollment,) = inserted(pool.log, "INSERT INTO enrollments")
    assert enrollment == (
        7,
        "2023FALL",
        100,
        "CSC 205",
        "LECT",
        "01",
        "CS25",
        "CS",
        Decimal("3.0"),
        "A",
    )


def test_enrollment_upsert_conflicts_on_the_named_constraint():
    pool, _ = load([row()])
    sql = next(
        s
        for k, s, _a in pool.log
        if k == "executemany" and "INSERT INTO enrollments" in s
    )
    assert "ON CONFLICT ON CONSTRAINT uq_enrollment_attempt DO UPDATE" in sql
    assert "course_code = EXCLUDED.course_code" in sql


def test_alias_spellings_of_one_attempt_collapse_to_one_row():
    pool, result = load([row(course_id="CSC205"), row(course_id="CSCI205")])
    rows = inserted(pool.log, "INSERT INTO enrollments")
    assert len(rows) == 1
    assert rows[0][2] == 100  # course_id, shared through CSC/CSCI identity
    assert result.counts["enrollments"] == 1
    assert result.counts["course_id_collisions"] == 1


def test_terms_and_students_payloads():
    pool, result = load(
        [
            row(student_id=1, academic_year=2024, curriculum="NEW", department="AI"),
            row(student_id=1, academic_year=2022, curriculum="OLD", department="IT"),
            row(student_id=2, term="SPRG"),
        ]
    )
    terms = {t[0]: t for t in inserted(pool.log, "INSERT INTO terms")}
    assert terms["2024FALL"] == ("2024FALL", "2024-2025", "FALL", 20243)
    assert terms["2023SPRG"] == ("2023SPRG", "2022-2023", "SPRG", 20231)
    students = {s[0]: s for s in inserted(pool.log, "INSERT INTO students")}
    assert students[1] == (1, "NEW", "AI")  # latest term wins
    assert result.counts["students"] == 2 and result.counts["terms"] == 3


def test_replace_deletes_the_students_enrollments_before_inserting():
    pool = FakePool(deleted=7)
    prepared = prepare([row(student_id=5), row(student_id=9)])
    result = asyncio.run(load_into_db(pool, prepared, replace=True))
    delete = index_of(pool.log, "DELETE FROM enrollments")
    assert delete < index_of(pool.log, "INSERT INTO enrollments")
    assert delete > index_of(pool.log, "INSERT INTO students")
    args = pool.log[delete][2]
    assert sorted(args[0]) == [5, 9]
    assert result.counts["deleted"] == 7


def test_without_replace_nothing_is_deleted():
    pool, result = load([row()])
    assert not any("DELETE" in sql for _k, sql, _a in pool.log)
    assert result.counts["deleted"] == 0


def test_counts_match_the_prepared_data():
    rows = [
        row(),
        row(course_sub_type="LAB", credits=0.0, grade=None),
        row(student_id=2),
    ]
    _pool, result = load(rows)
    assert result.counts == {
        "students": 2,
        "terms": 1,
        "stub_courses": 1,
        "enrollments": 3,
        "course_id_collisions": 0,
        "deleted": 0,
    }


# --------------------------------------------------------------------------- #
# CLI (dry run and failures never touch the database)
# --------------------------------------------------------------------------- #
def test_cli_dry_run_reports_counts_and_sections(tmp_path, capsys):
    src = build_workbook(
        tmp_path / "r.xlsx",
        [
            record(),
            record(course_sub_type="LAB", credits=0, grade=None),
            record(course_section="02", student_id=1002),
            record(grade="Z"),
        ],
    )
    assert run_cli(["-i", str(src), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "rows read / valid   : 4 / 3" in out
    assert "rows skipped        : 1" in out
    assert "students            : 2" in out
    assert "distinct sections   : 2 (01, 02)" in out
    assert "[skipped] row 5" in out and "invalid Grade" in out


def test_cli_missing_input_is_a_usage_error(tmp_path):
    assert run_cli(["-i", str(tmp_path / "nope.xlsx"), "--dry-run"]) == 2


def test_cli_unknown_sheet_fails(tmp_path):
    src = build_workbook(tmp_path / "r.xlsx", [record()])
    assert run_cli(["-i", str(src), "--sheet", "Nope", "--dry-run"]) == 1


def test_cli_not_a_workbook_fails(tmp_path):
    bad = tmp_path / "bad.xlsx"
    bad.write_text("nope", encoding="utf-8")
    assert run_cli(["-i", str(bad), "--dry-run"]) == 1


def test_cli_with_no_valid_rows_fails_before_touching_the_database(tmp_path):
    src = build_workbook(tmp_path / "r.xlsx", [record(grade="Z")])
    assert run_cli(["-i", str(src)]) == 1
