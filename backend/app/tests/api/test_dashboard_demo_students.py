"""Task 7.3 (Issue #33): Dashboard verification on 8 real anonymized demo students.

Needs Postgres (a ``*_test`` database) AND the local, gitignored workbook
``backend/data/raw/ActiveStudentsAllProg_Anonymized.xlsx``; skipped without it.

Reuses the 8 demo student IDs from ``tests/data/transcript_expected_gpa.json``
(covering repeats, withdrawals, transfer grades, zero-credit courses,
Artificial Intelligence, Biomedical Informatics, and typical CS) and checks
every dashboard figure against independent calculations directly from the raw
Excel cells via ``scripts/hand_gpa.py``. Also seeds a 2025-2026 CS degree plan
to prove AI, BI, and pre-2025 cohorts still return ``degree_progress.available
= False`` instead of applying the wrong plan.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import logging
import sys
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings, settings
from app.db.session import get_db
from app.ingestion.load_student_records import load_into_db, prepare
from app.ingestion.store import apply_migration, create_pool, migrate_database
from app.main import create_app
from app.services.document_parser import parse_student_records

BACKEND = Path(__file__).resolve().parents[3]
SHEET = BACKEND / "data" / "raw" / "ActiveStudentsAllProg_Anonymized.xlsx"
EXPECTED = json.loads(
    (BACKEND / "tests" / "data" / "transcript_expected_gpa.json").read_text("utf-8")
)["students"]

PASSING_GRADES = frozenset(
    {"A+", "A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "P", "TR"}
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not SHEET.exists(),
        reason=(
            "student-records sheet not present (backend/data/raw is gitignored); "
            "demo-student dashboard hand-checks need the local copy"
        ),
    ),
]


def _hand_gpa_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "hand_gpa", BACKEND / "scripts" / "hand_gpa.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("hand_gpa", module)
    spec.loader.exec_module(module)
    return module


@functools.lru_cache(maxsize=1)
def _demo_rows() -> list[Any]:
    wanted = {int(sid) for sid in EXPECTED}
    return [r for r in parse_student_records(SHEET).rows if r.student_id in wanted]


def _hand_dashboard_figures(rows: list[Any], hand: Any) -> dict[str, Any]:
    """Independently compute dashboard KPIs directly from raw Excel ``Row`` objects."""
    # Deduplicate identical source keys (last row wins, matching loader grain).
    dedup: dict[tuple[int, str, str, str, str], Any] = {}
    for r in rows:
        dedup[(r.year, r.season, r.course, r.sub_type, r.section)] = r
    ordered = sorted(dedup.values(), key=lambda r: r.when)

    cum_gpa, _gpa_cr, _qp, _ = hand.gpa_for(ordered)

    # Track latest GPA-counting attempt per (course, sub_type) for repeat replacement.
    latest_gpa_when: dict[tuple[str, str], tuple[int, int, int]] = {}
    for r in ordered:
        if r.grade in hand.POINTS:
            latest_gpa_when[(r.course, r.sub_type)] = r.when

    earned = Decimal("0")
    attempted_all = Decimal("0")
    in_progress = Decimal("0")
    terms_seen: set[tuple[int, str]] = set()
    graded_terms: set[tuple[int, str]] = set()

    for r in ordered:
        terms_seen.add((r.year, r.season))
        if r.grade is not None:
            graded_terms.add((r.year, r.season))
        else:
            if r.credits > 0:
                in_progress += r.credits

        if r.grade != "TR":
            attempted_all += r.credits

        # Earned credits exclude rows superseded by a later GPA-counting attempt.
        latest = latest_gpa_when.get((r.course, r.sub_type))
        is_superseded = latest is not None and latest > r.when
        if not is_superseded and r.grade in PASSING_GRADES:
            earned += r.credits

    attempted_completed = max(attempted_all - in_progress, Decimal("0"))

    # Expected number of distinct (term, course) entries that are in progress
    ip_course_keys: set[tuple[int, str, str]] = set()
    for r in ordered:
        term_key = (r.year, r.season)
        if r.grade is None and (term_key not in graded_terms or r.credits > 0):
            ip_course_keys.add((r.year, r.season, r.course))

    return {
        "cumulative_gpa": None if cum_gpa is None else float(cum_gpa),
        "credits_earned": round(float(earned), 2),
        "credits_attempted": round(float(attempted_completed), 2),
        "credits_in_progress": round(float(in_progress), 2),
        "term_count": len(terms_seen),
        "in_progress_course_count": len(ip_course_keys),
    }


@pytest_asyncio.fixture
async def demo_pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL)
    await apply_migration(pool)
    await pool.execute(
        "TRUNCATE enrollments, students, terms, courses, programs "
        "RESTART IDENTITY CASCADE"
    )
    await load_into_db(pool, prepare(_demo_rows()))

    # Seed a 2025-2026 CS degree plan with requirements so degree_progress.available=False
    # for pre-2025 CS, AI, and BI students is genuinely verified (not vacuously empty).
    cid = await pool.fetchval(
        "INSERT INTO courses (canonical_code, title, default_credits, is_stub) "
        "VALUES ('CSC 999', 'Synthetic 2025 Core', 3, FALSE) RETURNING course_id"
    )
    await pool.execute(
        "INSERT INTO course_codes (code, course_id, is_primary) VALUES ('CSC 999', $1, TRUE)",
        cid,
    )
    pid = await pool.fetchval(
        "INSERT INTO programs (code, name) VALUES ('CS', 'Computer Science') "
        "RETURNING program_id"
    )
    plan_id = await pool.fetchval(
        "INSERT INTO degree_plans (program_id, track, catalog_year, total_credits) "
        "VALUES ($1, 'general', '2025-2026', 129) RETURNING plan_id",
        pid,
    )
    req_id = await pool.fetchval(
        "INSERT INTO degree_requirements (plan_id, category, name, rule_type, min_credits) "
        "VALUES ($1, 'core', 'Core', 'all_of', 3) RETURNING requirement_id",
        plan_id,
    )
    await pool.execute(
        "INSERT INTO degree_requirement_courses (requirement_id, course_id) VALUES ($1, $2)",
        req_id,
        cid,
    )

    try:
        yield pool
    finally:
        await pool.close()


async def _get_dashboard(pool: asyncpg.Pool, sid: str) -> tuple[dict[str, Any], str]:
    app = create_app()
    test_settings = settings.model_copy(update={"AUTH_MODE": "dev"})
    app.dependency_overrides[get_db] = lambda: pool
    app.dependency_overrides[get_settings] = lambda: test_settings
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get(
            "/api/v1/students/me/dashboard", headers={"X-Student-Id": sid}
        )
    assert resp.status_code == 200, resp.text
    return resp.json(), resp.text


@pytest.mark.parametrize("sid", sorted(EXPECTED))
async def test_dashboard_matches_hand_calculation_for_demo_students(
    demo_pool: asyncpg.Pool,
    caplog: pytest.LogCaptureFixture,
    sid: str,
) -> None:
    hand = _hand_gpa_module()
    raw_rows = hand.read_rows(SHEET, {sid})
    hand_calc = _hand_dashboard_figures(raw_rows, hand)

    caplog.set_level(logging.DEBUG)
    body, raw_text = await _get_dashboard(demo_pool, sid)

    # Privacy: never echo or log full student ID
    assert sid not in raw_text
    assert sid not in caplog.text
    assert "student_id" not in body
    assert "student_id" not in body["student"]

    # Hand-verified KPIs match exactly
    assert body["summary"]["cumulative_gpa"] == hand_calc["cumulative_gpa"]
    assert body["summary"]["credits_earned"] == hand_calc["credits_earned"]
    assert body["summary"]["credits_attempted"] == hand_calc["credits_attempted"]
    assert body["summary"]["credits_in_progress"] == hand_calc["credits_in_progress"]
    assert body["summary"]["gpa_basis"] == "provisional"

    # Chronological term series & count match
    assert len(body["terms"]) == hand_calc["term_count"]
    seasons = ["SPRG", "SUMMER", "FALL"]
    orders = [(t["year"], seasons.index(t["term"])) for t in body["terms"]]
    assert orders == sorted(orders)

    # Current courses credit sum equals summary.credits_in_progress
    assert round(sum(c["credits"] for c in body["current_courses"]), 2) == (
        body["summary"]["credits_in_progress"]
    )
    assert len(body["current_courses"]) == hand_calc["in_progress_course_count"]

    # Grade distribution has positive integer counts
    assert body["grade_distribution"]
    assert all(v > 0 for v in body["grade_distribution"].values())

    # Pre-2025 cohorts, AI, and Biomedical Informatics must NOT get the 2025 CS plan
    assert body["degree_progress"]["available"] is False
    assert body["degree_progress"]["reason"]

    # Provenance
    assert body["data_source"] == "demo_anonymized"
    assert body["demo_mode"] is True
