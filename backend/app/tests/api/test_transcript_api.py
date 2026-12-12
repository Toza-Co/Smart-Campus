"""Tests for Task 7.10: ``GET /api/v1/students/me/transcript``.

Needs Postgres (a ``*_test`` database, see conftest.py). Student 000000101
(stored as 101: the leading zeros must survive) has this hand-made record
(points: A 4, B 3, C 2, F 0; all LECT unless noted):

    2023FALL    CSCI 101 F 3cr, CSCI 101 LAB (0 cr, no grade), MATH 121 A 3cr,
                ENGL 101 TR 3cr, PHYS 101 C 3cr
    2024SPRG    CSCI 101 B 3cr (replaces F), CSCI 205 W 3cr,
                CSCI 102 C 3cr, CSCI 102 LAB F 1cr
    2024SUMMER  CSCI 102 LAB B 1cr (component-only retake: the LAB F is
                replaced, the LECT C stays), ETHC 001 P 0cr
    2024FALL    PHYS 101 W 3cr (does not replace C), CSCI 205 I 3cr,
                CSCI 205 TUT F 0cr (graded, no weight)
    2025SPRG    in progress: CSCI 201 3cr, CSCI 201 LAB 1cr, CSCI 201 TUT 0cr

Worked by hand:

    term      attempted earned gpa_cr qp  term_gpa  cum_gpa_cr cum_qp cum_gpa
    2023FALL      9       9      9    18   2.00          9       18    2.00
    2024SPRG     10       6      7    15   2.14 (15/7)  13       33    2.54
    2024SUMMER    1       1      1     3   3.00         13       36    2.77
    2024FALL      6       0      0     0   null         13       36    2.77
    2025SPRG    0 (in progress; 4 in-progress credits)    -       -    2.77

    cum GPA 36/13 = 2.769 -> 2.77; earned 3 MATH + 3 TR + 3 CSCI 101
    + 3 PHYS + 3 CSCI 102 + 1 CSCI 102 LAB + 0 ETHC = 16; transfer 3;
    in progress 3 + 1 = 4 (the 0-credit TUT adds nothing).

The terms are inserted out of order to prove ordering uses ``term_order``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings, settings
from app.db.credit_rules import in_progress_credit_sql
from app.db.session import get_db
from app.ingestion.load_student_records import term_for
from app.ingestion.store import apply_migration, create_pool, migrate_database
from app.main import create_app

pytestmark = pytest.mark.asyncio

URL = "/api/v1/students/me/transcript"
DASHBOARD_URL = "/api/v1/students/me/dashboard"

TERMS = [  # deliberately not chronological
    (2024, "FALL"),
    (2025, "SPRG"),
    (2023, "FALL"),
    (2024, "SUMMER"),
    (2024, "SPRG"),
]
COURSES = [
    "CSCI 101",
    "CSCI 102",
    "CSCI 201",
    "CSCI 205",
    "MATH 121",
    "PHYS 101",
    "ENGL 101",
    "ETHC 001",
]
ROWS_101 = [
    # term, course, sub_type, credits, grade
    ("2023FALL", "CSCI 101", "LECT", 3, "F"),
    ("2023FALL", "CSCI 101", "LAB", 0, None),
    ("2023FALL", "MATH 121", "LECT", 3, "A"),
    ("2023FALL", "ENGL 101", "LECT", 3, "TR"),
    ("2023FALL", "PHYS 101", "LECT", 3, "C"),
    ("2024SPRG", "CSCI 101", "LECT", 3, "B"),
    ("2024SPRG", "CSCI 205", "LECT", 3, "W"),
    ("2024SPRG", "CSCI 102", "LECT", 3, "C"),
    ("2024SPRG", "CSCI 102", "LAB", 1, "F"),
    ("2024SUMMER", "CSCI 102", "LAB", 1, "B"),
    ("2024SUMMER", "ETHC 001", "LECT", 0, "P"),
    ("2024FALL", "PHYS 101", "LECT", 3, "W"),
    ("2024FALL", "CSCI 205", "LECT", 3, "I"),
    ("2024FALL", "CSCI 205", "TUT", 0, "F"),
    ("2025SPRG", "CSCI 201", "LECT", 3, None),
    ("2025SPRG", "CSCI 201", "LAB", 1, None),
    ("2025SPRG", "CSCI 201", "TUT", 0, None),
]
# Student 103: a stray ungraded credit-bearing row inside a graded term.
ROWS_103 = [
    ("2024SPRG", "MATH 121", "LECT", 3, "B"),
    ("2024SPRG", "PHYS 101", "LECT", 3, None),
    ("2024SPRG", "PHYS 101", "LAB", 0, "WP"),
]


@pytest_asyncio.fixture
async def db_pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL)
    await apply_migration(pool)
    await pool.execute(
        "TRUNCATE enrollments, students, terms, courses, programs "
        "RESTART IDENTITY CASCADE"
    )
    try:
        await _seed(pool)
        yield pool
    finally:
        await pool.close()


async def _seed(pool: asyncpg.Pool) -> None:
    for year, season in TERMS:
        t = term_for(year, season)
        await pool.execute(
            "INSERT INTO terms (term_id, academic_year, season, term_order) "
            "VALUES ($1, $2, $3, $4)",
            t.term_id,
            t.academic_year,
            t.season,
            t.term_order,
        )
    ids: dict[str, int] = {}
    for code in COURSES:
        ids[code] = await pool.fetchval(
            "INSERT INTO courses (canonical_code, title) VALUES ($1, $2) "
            "RETURNING course_id",
            code,
            f"Title of {code}",
        )
        await pool.execute(
            "INSERT INTO course_codes (code, course_id, is_primary) "
            "VALUES ($1, $2, TRUE)",
            code,
            ids[code],
        )
    for sid, name in ((101, "Main"), (102, "Empty"), (103, "Stray")):
        await pool.execute(
            "INSERT INTO students (student_id, full_name, curriculum, program) "
            "VALUES ($1, $2, 'CS25', 'CS')",
            sid,
            name,
        )
    for sid, rows in ((101, ROWS_101), (103, ROWS_103)):
        for term_id, code, sub, credits, grade in rows:
            await pool.execute(
                "INSERT INTO enrollments (student_id, term_id, course_id, "
                "course_code, sub_type, section, credits, grade) "
                "VALUES ($1, $2, $3, $4, $5, '01', $6, $7)",
                sid,
                term_id,
                ids[code],
                code,
                sub,
                credits,
                grade,
            )


def _make_app(pool: asyncpg.Pool) -> Any:
    app = create_app()
    test_settings = settings.model_copy(update={"AUTH_MODE": "dev"})
    app.dependency_overrides[get_db] = lambda: pool
    app.dependency_overrides[get_settings] = lambda: test_settings
    return app


async def _get(pool: asyncpg.Pool, url: str, sid: str | None) -> Any:
    headers = {} if sid is None else {"X-Student-Id": sid}
    transport = ASGITransport(app=_make_app(pool))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(url, headers=headers)


def _course(body: dict, term_id: str, code: str, sub: str) -> dict:
    term = next(t for t in body["terms"] if t["term_id"] == term_id)
    return next(
        c for c in term["courses"] if c["course_code"] == code and c["sub_type"] == sub
    )


def _term(body: dict, term_id: str) -> dict:
    return next(t for t in body["terms"] if t["term_id"] == term_id)


async def test_hand_calculated_summary_and_leading_zero_id(db_pool) -> None:
    resp = await _get(db_pool, URL, "000000101")
    assert resp.status_code == 200
    body = resp.json()
    assert "student_id" not in body and "000000101" not in resp.text
    assert body["curriculum"] == "CS25"
    assert body["data_as_of"] is not None
    assert body["summary"] == {
        "cum_gpa": 2.77,
        "earned_credits": 16.0,
        "transfer_credits": 3.0,
        "in_progress_credits": 4.0,
    }


async def test_terms_are_chronological_across_spring_summer_fall(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000101")).json()
    assert [(t["year"], t["term"], t["term_id"]) for t in body["terms"]] == [
        (2023, "FALL", "2023FALL"),
        (2024, "SPRG", "2024SPRG"),
        (2024, "SUMMER", "2024SUMMER"),
        (2024, "FALL", "2024FALL"),
        (2025, "SPRG", "2025SPRG"),
    ]


async def test_per_term_series_matches_hand_calculation(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000101")).json()
    series = [
        (
            t["status"],
            t["attempted_credits"],
            t["earned_credits"],
            t["term_gpa"],
            t["cum_gpa"],
            t["in_progress_credits"],
        )
        for t in body["terms"]
    ]
    assert series == [
        ("completed", 9.0, 9.0, 2.0, 2.0, 0.0),
        ("completed", 10.0, 6.0, 2.14, 2.54, 0.0),
        ("completed", 1.0, 1.0, 3.0, 2.77, 0.0),
        ("completed", 6.0, 0.0, None, 2.77, 0.0),
        ("in_progress", 0.0, 0.0, None, 2.77, 4.0),
    ]


async def test_repeat_lists_every_attempt_and_flags_the_replaced_one(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000101")).json()
    first = _course(body, "2023FALL", "CSCI 101", "LECT")
    retake = _course(body, "2024SPRG", "CSCI 101", "LECT")
    assert (first["grade"], first["is_latest_attempt"], first["counts_for_gpa"]) == (
        "F",
        False,
        False,
    )
    assert (retake["grade"], retake["is_latest_attempt"], retake["counts_for_gpa"]) == (
        "B",
        True,
        True,
    )
    assert retake["title"] == "Title of CSCI 101"
    assert retake["section"] == "01"


async def test_component_only_retake(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000101")).json()
    lect = _course(body, "2024SPRG", "CSCI 102", "LECT")
    lab_f = _course(body, "2024SPRG", "CSCI 102", "LAB")
    lab_b = _course(body, "2024SUMMER", "CSCI 102", "LAB")
    assert (lect["counts_for_gpa"], lect["is_latest_attempt"]) == (True, True)
    assert (lab_f["counts_for_gpa"], lab_f["is_latest_attempt"]) == (False, False)
    assert (lab_b["counts_for_gpa"], lab_b["credits_earned"]) == (True, 1.0)


async def test_zero_credit_components_are_shown_without_weight(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000101")).json()
    lab = _course(body, "2023FALL", "CSCI 101", "LAB")
    assert (lab["credits"], lab["grade"], lab["credits_earned"]) == (0.0, None, 0.0)
    assert lab["counts_for_gpa"] is False
    assert lab["is_in_progress"] is False  # finished term, no weight
    tut = _course(body, "2024FALL", "CSCI 205", "TUT")
    assert (tut["grade"], tut["credits"]) == ("F", 0.0)
    # A graded 0-credit F leaves the term with no GPA credits.
    assert _term(body, "2024FALL")["term_gpa"] is None
    p = _course(body, "2024SUMMER", "ETHC 001", "LECT")
    assert (p["grade"], p["credits_earned"], p["counts_for_gpa"]) == ("P", 0.0, False)


async def test_in_progress_term(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000101")).json()
    term = _term(body, "2025SPRG")
    assert term["status"] == "in_progress"
    assert term["attempted_credits"] == 0.0  # only in in_progress_credits
    assert term["in_progress_credits"] == 4.0
    assert term["term_gpa"] is None
    assert all(c["is_in_progress"] and c["grade"] is None for c in term["courses"])
    assert [c["sub_type"] for c in term["courses"]] == ["LAB", "LECT", "TUT"]
    for t in body["terms"][:-1]:
        assert t["status"] == "completed"


async def test_transfer_rows_are_earned_but_never_in_gpa(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000101")).json()
    tr = _course(body, "2023FALL", "ENGL 101", "LECT")
    assert tr["is_transfer"] is True
    assert tr["counts_for_gpa"] is False
    assert tr["credits_earned"] == 3.0
    # 2023FALL attempted excludes the transfer row (9 = CSCI 101 + MATH + PHYS).
    assert _term(body, "2023FALL")["attempted_credits"] == 9.0
    assert body["summary"]["transfer_credits"] == 3.0


async def test_w_wp_i_are_shown_but_never_count_or_replace(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000101")).json()
    w = _course(body, "2024FALL", "PHYS 101", "LECT")
    c = _course(body, "2023FALL", "PHYS 101", "LECT")
    i = _course(body, "2024FALL", "CSCI 205", "LECT")
    assert (w["grade"], w["counts_for_gpa"], w["credits_earned"]) == ("W", False, 0.0)
    assert (c["counts_for_gpa"], c["is_latest_attempt"]) == (True, True)
    assert (i["grade"], i["counts_for_gpa"], i["is_in_progress"]) == ("I", False, False)
    stray = (await _get(db_pool, URL, "000000103")).json()
    wp = _course(stray, "2024SPRG", "PHYS 101", "LAB")
    assert (wp["grade"], wp["counts_for_gpa"]) == ("WP", False)


async def test_stray_ungraded_row_in_a_graded_term(db_pool) -> None:
    body = (await _get(db_pool, URL, "000000103")).json()
    term = _term(body, "2024SPRG")
    assert term["status"] == "completed"  # one row is graded
    assert term["in_progress_credits"] == 3.0
    assert _course(body, "2024SPRG", "PHYS 101", "LECT")["is_in_progress"] is True
    # attempted comes from v_term_gpa unchanged (it includes the ungraded row).
    assert term["attempted_credits"] == 6.0
    assert body["summary"]["in_progress_credits"] == 3.0


async def test_student_without_enrollments_gets_empty_terms(db_pool) -> None:
    resp = await _get(db_pool, URL, "000000102")
    assert resp.status_code == 200
    assert resp.json()["terms"] == []
    assert resp.json()["summary"] == {
        "cum_gpa": None,
        "earned_credits": 0.0,
        "transfer_credits": 0.0,
        "in_progress_credits": 0.0,
    }


@pytest.mark.parametrize(
    ("sid", "status", "code"),
    [
        ("999999999", 404, "student_not_found"),
        ("12345678a", 401, "unauthenticated"),
        ("101", 401, "unauthenticated"),  # leading zeros are required
        ("0000001010", 401, "unauthenticated"),
        (None, 401, "unauthenticated"),
    ],
)
async def test_unknown_malformed_and_missing_ids(db_pool, sid, status, code) -> None:
    resp = await _get(db_pool, URL, sid)
    assert resp.status_code == status
    assert resp.json()["error"]["code"] == code
    if sid:
        assert sid not in resp.text


async def test_summary_matches_the_dashboard(db_pool) -> None:
    for sid in ("000000101", "000000102", "000000103"):
        t = (await _get(db_pool, URL, sid)).json()
        d = (await _get(db_pool, DASHBOARD_URL, sid)).json()
        assert t["summary"]["cum_gpa"] == d["summary"]["cumulative_gpa"]
        assert t["summary"]["earned_credits"] == d["summary"]["credits_earned"]
        assert (
            t["summary"]["in_progress_credits"] == d["summary"]["credits_in_progress"]
        )
        assert t["curriculum"] == d["student"]["curriculum"]
        assert t["data_as_of"] == d["data_as_of"]
        last = t["terms"][-1]["term_id"] if t["terms"] else None
        assert last == d["current_term"]


async def test_dashboard_counts_a_credit_bearing_lab_as_in_progress(db_pool) -> None:
    # Unified rule: grade IS NULL AND credits > 0, whatever the sub_type. The
    # old dashboard rule (LECT/PRAC/PROJ only) gave 3 here; the 1-credit LAB
    # now counts and the 0-credit TUT still does not.
    d = (await _get(db_pool, DASHBOARD_URL, "000000101")).json()
    assert d["summary"]["credits_in_progress"] == 4.0


async def test_in_progress_rule_rejects_bad_alias() -> None:
    assert in_progress_credit_sql("e") == "(e.grade IS NULL AND e.credits > 0)"
    with pytest.raises(ValueError):
        in_progress_credit_sql("e; DROP TABLE x")


async def test_no_full_student_id_in_logs(db_pool, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    for sid in ("000000101", "000000102", "999999999", "12345678a"):
        await _get(db_pool, URL, sid)
    assert "******101" in caplog.text  # the service does log, masked
    for sid in ("000000101", "000000102", "999999999", "12345678a"):
        assert sid not in caplog.text


async def test_three_queries_regardless_of_term_count(db_pool) -> None:
    from app.db.transcript_repository import TranscriptRepository

    calls: list[str] = []

    class CountingConn:
        def __init__(self, conn: Any) -> None:
            self._conn = conn

        def transaction(self, **kw: Any) -> Any:
            return self._conn.transaction(**kw)

        async def fetch(self, sql: str, *args: Any) -> Any:
            calls.append("fetch")
            return await self._conn.fetch(sql, *args)

        async def fetchrow(self, sql: str, *args: Any) -> Any:
            calls.append("fetchrow")
            return await self._conn.fetchrow(sql, *args)

    async with db_pool.acquire() as conn:
        record = await TranscriptRepository(CountingConn(conn)).get_transcript(
            "000000101"
        )
    assert record is not None and len(record.terms) == 5
    assert calls == ["fetchrow", "fetch", "fetch"]
