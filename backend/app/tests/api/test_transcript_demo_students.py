"""Task 7.10: transcript of the 8 demo students against the hand calculation.

Needs Postgres (a ``*_test`` database) AND the local, gitignored sheet
``backend/data/raw/ActiveStudentsAllProg_Anonymized.xlsx``; skipped without it.

Only the 8 demo students are loaded, through the real loader
(``parse_student_records`` -> ``prepare`` -> ``load_into_db``). Expected values
come from ``tests/data/transcript_expected_gpa.json`` (built independently by
``scripts/hand_gpa.py``). A mismatch is a finding: do not change a view or an
expected value to make this pass.
"""

from __future__ import annotations

import functools
import importlib.util
import json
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

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not SHEET.exists(),
        reason=(
            "student-records sheet not present (backend/data/raw is gitignored); "
            "demo-student transcript checks need the local copy"
        ),
    ),
]


def _hand_gpa_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "hand_gpa", BACKEND / "scripts" / "hand_gpa.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("hand_gpa", module)  # dataclasses need it
    spec.loader.exec_module(module)
    return module


@functools.lru_cache(maxsize=1)
def _demo_rows() -> list[Any]:
    wanted = {int(sid) for sid in EXPECTED}
    return [r for r in parse_student_records(SHEET).rows if r.student_id in wanted]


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
    try:
        yield pool
    finally:
        await pool.close()


async def _get(pool: asyncpg.Pool, url: str, sid: str) -> Any:
    app = create_app()
    test_settings = settings.model_copy(update={"AUTH_MODE": "dev"})
    app.dependency_overrides[get_db] = lambda: pool
    app.dependency_overrides[get_settings] = lambda: test_settings
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get(url, headers={"X-Student-Id": sid})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_fixture_matches_an_independent_recalculation() -> None:
    hand = _hand_gpa_module()
    rows = hand.read_rows(SHEET, set(EXPECTED))
    for sid, want in EXPECTED.items():
        gpa, credits, _qp, _ = hand.gpa_for([r for r in rows if r.student_id == sid])
        assert (str(gpa), credits) == (want["cum_gpa"], Decimal(want["gpa_credits"]))


@pytest.mark.parametrize("sid", sorted(EXPECTED))
async def test_api_gpa_matches_hand_calculation(demo_pool, sid: str) -> None:
    body = await _get(demo_pool, "/api/v1/students/me/transcript", sid)
    want = EXPECTED[sid]
    assert body["summary"]["cum_gpa"] == float(want["cum_gpa"])
    gpa_credits = await demo_pool.fetchval(
        "SELECT g.cum_gpa_credits FROM v_term_gpa g JOIN terms t USING (term_id) "
        "WHERE g.student_id = $1 ORDER BY t.term_order DESC LIMIT 1",
        int(sid),
    )
    assert gpa_credits == Decimal(want["gpa_credits"])
    assert body["terms"][-1]["cum_gpa"] == body["summary"]["cum_gpa"]


@pytest.mark.parametrize("sid", sorted(EXPECTED))
async def test_transcript_is_consistent_with_dashboard(demo_pool, sid: str) -> None:
    t = await _get(demo_pool, "/api/v1/students/me/transcript", sid)
    d = await _get(demo_pool, "/api/v1/students/me/dashboard", sid)
    assert t["summary"]["cum_gpa"] == d["summary"]["cumulative_gpa"]
    assert t["summary"]["earned_credits"] == d["summary"]["credits_earned"]
    assert t["summary"]["in_progress_credits"] == d["summary"]["credits_in_progress"]
    assert t["terms"][-1]["term_id"] == d["current_term"]
    assert t["curriculum"] == d["student"]["curriculum"]
    # Term series is chronological; per-term in-progress credits add up to the
    # summary (same rule). Earned credits need not add up: a pass that is later
    # retaken is earned in its own term but superseded in the cumulative figure.
    seasons = ["SPRG", "SUMMER", "FALL"]
    orders = [(x["year"], seasons.index(x["term"])) for x in t["terms"]]
    assert orders == sorted(orders)
    assert round(sum(x["in_progress_credits"] for x in t["terms"]), 2) == (
        t["summary"]["in_progress_credits"]
    )
