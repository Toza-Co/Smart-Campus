"""``GET /api/v1/students/me/degree-audit`` for synthetic demo students (7.11).

Needs Postgres (the ``*_test`` database). The fixture loads the real 2025 CS
plan from the tracked ``data/ingest/bylaws_2025/bylaws_2025_cs.md`` (plan data,
no student data) and seeds the synthetic demo dataset (ids 990000001-099).

Expected values are worked out by hand from the Software Engineering track
tables (bylaws pages 24-28, Article 36), not copied from the code's output:

    English 6 (ENGL 001-003 placement, ENGL 201, 202)   Humanities pool 6
    Social Sciences pool 6     Social Science (SSCI 301) 3     Physics 4
    Mathematics 18 (MATH 120 placement + six 3-credit courses)   ECEN 111 3
    Compulsory 38   Compulsory 27   Training and Graduation Project 12
    Compulsory 6    Software Engineering Track pool 9          total 138

The plan is loaded with ``--core-plan general`` as well, so a Computer Science
student with no track recorded is audited against the shared core: the ten
requirements above without "Compulsory: 6" (track specific) and the track
pool, 138 - 6 - 9 = 123 credits.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.deps.identity import get_current_student_id
from app.core.config import get_settings, settings
from app.db.session import get_db
from app.ingestion.load_academic_plan import (
    load_into_db,
    parse_plan_markdown,
    parse_ranges,
    resolve_prereqs,
)
from app.ingestion.load_student_records import term_for
from app.ingestion.store import apply_migration, create_pool, migrate_database
from app.main import create_app
from app.schemas.degree_audit import PLAN_NOT_AVAILABLE_MESSAGE
from app.seeds.demo_data import DEMO_STUDENT_SPECS, demo_email
from app.seeds.seed_demo import seed_database
from app.services.degree_audit import CORE_PLAN_WARNING

pytestmark = pytest.mark.asyncio

BACKEND = Path(__file__).resolve().parents[3]
CS_PLAN = BACKEND / "data" / "ingest" / "bylaws_2025" / "bylaws_2025_cs.md"
SOURCE = "bylaws_2025_cs.md"

SPEC = {spec.key: spec for spec in DEMO_STUDENT_SPECS}

ENGLISH = "English"
HUMANITIES = "Humanities"
MATHEMATICS = "Mathematics"
PHYSICS = "Physics"
CORE_38 = "Compulsory: 38 credit hours"
PROJECT = "Industrial/Research Training and Graduation Project"
SE_TRACK = "Software Engineering Track"

_TRUNCATE = """
TRUNCATE message_feedback, chat_messages, chat_sessions, users,
         term_summaries, enrollments, students, terms,
         course_prerequisite_conditions, course_prerequisites,
         prerequisite_groups, courses, programs
RESTART IDENTITY CASCADE
"""


@pytest_asyncio.fixture
async def audit_pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL)
    await apply_migration(pool)
    await pool.execute(_TRUNCATE)

    plan = parse_plan_markdown(
        CS_PLAN.read_text(encoding="utf-8"),
        source_file=SOURCE,
        pages=parse_ranges("24-28"),
        shared_pages=parse_ranges("24-25,28"),
    )
    await load_into_db(
        pool,
        plan,
        resolve_prereqs(plan, "stub"),
        program_code="CS",
        program_name="Computer Science",
        catalog_year="2025-2026",
        default_track="general",
        total_credits_override=None,
        core_track="general",
    )
    await seed_database(pool)
    try:
        yield pool
    finally:
        await pool.execute(_TRUNCATE)
        await pool.close()


def _app(
    pool: asyncpg.Pool, *, student_key: str | None = None, dev: bool = False
) -> Any:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: pool
    app.state.db_pool = pool  # require_admin reads users from the app pool
    if student_key is not None:
        sid = f"{SPEC[student_key].student_id:09d}"
        app.dependency_overrides[get_current_student_id] = lambda: sid
    if dev:
        dev_settings = settings.model_copy(update={"AUTH_MODE": "dev"})
        app.dependency_overrides[get_settings] = lambda: dev_settings
    return app


async def _audit(pool: asyncpg.Pool, key: str, **params: str) -> tuple[int, Any, str]:
    async with AsyncClient(
        transport=ASGITransport(app=_app(pool, student_key=key)), base_url="http://t"
    ) as client:
        res = await client.get("/api/v1/students/me/degree-audit", params=params)
    return res.status_code, res.json(), res.text


def _req(body: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [r for r in body["requirements"] if r["name"] == name]
    assert len(matches) == 1, name
    return matches[0]


def _others_satisfied(body: dict[str, Any], *not_these: str) -> None:
    for req in body["requirements"]:
        if req["name"] not in not_these:
            assert req["status"] == "satisfied", req["name"]
            assert req["citation"] is None, req["name"]


def _cite(page: int) -> dict[str, Any]:
    return {"source_file": SOURCE, "article": "36", "page": page}


def _plan_head(body: dict[str, Any]) -> None:
    assert body["program_code"] == "CS"
    assert body["track"] == "software_engineering"
    assert body["catalog_year"] == "2025-2026"
    assert body["total_required"] == 138
    assert len(body["requirements"]) == 12


# --------------------------------------------------------------------------- #
# 10. Edge-case students: exact status and key totals
# --------------------------------------------------------------------------- #
async def test_salma_complete_plan_is_satisfied(audit_pool: asyncpg.Pool) -> None:
    status, body, _ = await _audit(audit_pool, "salma_fawzy")
    assert status == 200
    _plan_head(body)
    assert body["status"] == "satisfied"
    assert body["total_earned"] == 138
    assert body["total_missing"] == 0
    _others_satisfied(body)
    assert body["unused_courses"] == []
    assert body["in_progress"] == []
    assert CORE_PLAN_WARNING not in body["warnings"]
    english = _req(body, ENGLISH)
    assert english["earned_credits"] == 6
    assert sorted(c["code"] for c in english["used_courses"]) == [
        "ENGL 001",
        "ENGL 002",
        "ENGL 003",
        "ENGL 201",
        "ENGL 202",
    ]


async def test_khaled_later_fail_replaces_the_pass(audit_pool: asyncpg.Pool) -> None:
    _, body, _ = await _audit(audit_pool, "khaled_mounir")
    _plan_head(body)
    assert body["status"] == "partial"
    assert body["total_earned"] == 135
    core = _req(body, CORE_38)
    assert core["status"] == "unmet"
    assert core["earned_credits"] == 35
    assert core["missing_credits"] == 3
    assert core["missing_courses"] == ["CSC 221"]
    assert core["citation"] == _cite(25)
    _others_satisfied(body, CORE_38)


async def test_dina_transfer_and_fail_then_pass_count(audit_pool: asyncpg.Pool) -> None:
    _, body, _ = await _audit(audit_pool, "dina_raouf")
    assert body["status"] == "satisfied"
    assert body["total_earned"] == 138
    assert _req(body, PHYSICS)["used_courses"] == [
        {"code": "PHYS 101", "grade": "TR", "credits": 4}
    ]
    core_27 = _req(body, "Compulsory: 27 credit hours")
    csc_442 = [c for c in core_27["used_courses"] if c["code"] == "CSC 442"]
    assert len(csc_442) == 1 and csc_442[0]["grade"] != "F"
    _others_satisfied(body)


async def test_hany_w_wp_i_are_not_credited(audit_pool: asyncpg.Pool) -> None:
    _, body, _ = await _audit(audit_pool, "hany_lotfy")
    assert body["status"] == "partial"
    assert body["total_earned"] == 129
    track = _req(body, SE_TRACK)
    assert track["status"] == "unmet"
    assert track["earned_credits"] == 0
    assert track["missing_credits"] == 9
    assert track["used_courses"] == []
    assert track["citation"] == _cite(27)
    _others_satisfied(body, SE_TRACK)
    assert body["in_progress"] == []
    assert body["unused_courses"] == []


async def test_rana_in_progress_listed_not_credited(audit_pool: asyncpg.Pool) -> None:
    _, body, _ = await _audit(audit_pool, "rana_samy")
    assert body["status"] == "partial"
    assert body["total_earned"] == 129
    project = _req(body, PROJECT)
    assert project["status"] == "unmet"
    assert project["earned_credits"] == 9
    assert project["missing_courses"] == ["CSC 494"]
    assert project["citation"] == _cite(28)
    track = _req(body, SE_TRACK)
    assert track["status"] == "partial"
    assert track["earned_credits"] == 3
    assert track["missing_credits"] == 6
    assert track["citation"] == _cite(27)
    _others_satisfied(body, PROJECT, SE_TRACK)
    term = term_for(2026, "FALL").term_id
    assert [(c["code"], c["credits"], c["term_id"]) for c in body["in_progress"]] == [
        ("CSC 426", 3, term),
        ("CSC 427", 3, term),
        ("CSC 494", 3, term),
    ]


async def test_ziad_missing_placement_needs_review(audit_pool: asyncpg.Pool) -> None:
    _, body, _ = await _audit(audit_pool, "ziad_hamdy")
    assert body["status"] == "review"
    assert body["total_earned"] == 138
    maths = _req(body, MATHEMATICS)
    assert maths["status"] == "review"
    assert maths["review_courses"] == ["MATH 120"]
    assert maths["missing_courses"] == []
    assert maths["earned_credits"] == 18
    assert maths["citation"] == _cite(24)
    _others_satisfied(body, MATHEMATICS)


async def test_nada_overfilled_pool_reports_unused(audit_pool: asyncpg.Pool) -> None:
    _, body, _ = await _audit(audit_pool, "nada_sabry")
    assert body["status"] == "satisfied"
    assert body["total_earned"] == 138
    humanities = _req(body, HUMANITIES)
    assert humanities["earned_credits"] == 6
    assert sorted(c["code"] for c in humanities["used_courses"]) == [
        "HUMA 103",
        "HUMA 111",
    ]
    assert [c["code"] for c in body["unused_courses"]] == ["HUMA 203"]


async def test_every_requirement_row_has_an_article(audit_pool: asyncpg.Pool) -> None:
    rows = await audit_pool.fetch(
        "SELECT dr.article, dr.source_file FROM degree_requirements dr "
        "JOIN degree_plans dp USING (plan_id) WHERE dp.track = 'software_engineering'"
    )
    assert rows and {(r["article"], r["source_file"]) for r in rows} == {("36", SOURCE)}


# --------------------------------------------------------------------------- #
# 11. No plan for the curriculum
# --------------------------------------------------------------------------- #
async def test_unmapped_curriculum_is_plan_not_available(
    audit_pool: asyncpg.Pool,
) -> None:
    status, body, _ = await _audit(audit_pool, "mariam_adly")
    assert status == 200
    assert body == {
        "status": "plan_not_available",
        "message": PLAN_NOT_AVAILABLE_MESSAGE,
    }


# --------------------------------------------------------------------------- #
# 11b. Computer Science with no major: the CS shared core, on every endpoint
# --------------------------------------------------------------------------- #
CORE_REQUIREMENTS = {
    ENGLISH,
    HUMANITIES,
    "Social Sciences",
    "Social Science",
    PHYSICS,
    MATHEMATICS,
    "Electrical and Computer Engineering",
    CORE_38,
    "Compulsory: 27 credit hours",
    PROJECT,
}
# Salma's Software Engineering-only courses (bylaws p. 27), 3 credits each
SE_ONLY = ["CSC 422", "CSC 423", "CSC 424", "CSC 426", "CSC 427"]


async def _set_major(pool: asyncpg.Pool, key: str, major: str | None) -> None:
    await pool.execute(
        "UPDATE students SET major = $2 WHERE student_id = $1",
        SPEC[key].student_id,
        major,
    )


@pytest.mark.parametrize(
    "major",
    [None, "", "  ", "Computer Science"],
    ids=["null", "empty", "blank", "no-track"],
)
async def test_me_no_major_defaults_to_cs_shared_core(
    audit_pool: asyncpg.Pool, major: str | None
) -> None:
    await _set_major(audit_pool, "salma_fawzy", major)
    status, body, _ = await _audit(audit_pool, "salma_fawzy")
    assert status == 200
    assert body["program_code"] == "CS"
    assert body["track"] == "general"
    assert body["catalog_year"] == "2025-2026"
    assert {r["name"] for r in body["requirements"]} == CORE_REQUIREMENTS
    assert body["total_required"] == 123
    assert body["total_earned"] == 123
    assert body["total_missing"] == 0
    assert body["status"] == "satisfied"
    _others_satisfied(body)
    assert sorted(c["code"] for c in body["unused_courses"]) == SE_ONLY
    assert body["warnings"] == [CORE_PLAN_WARNING]


async def test_me_no_major_demo_student_gets_the_shared_core(
    audit_pool: asyncpg.Pool,
) -> None:
    """Layla (990000001) is a CS demo student with no major recorded."""
    _, body, _ = await _audit(audit_pool, "layla_hassan")
    assert body["status"] != "plan_not_available"
    assert body["track"] == "general"
    assert body["total_required"] == 123
    assert CORE_PLAN_WARNING in body["warnings"]


async def test_admin_route_without_track_uses_cs_shared_core(
    audit_pool: asyncpg.Pool,
) -> None:
    sid = SPEC["salma_fawzy"].student_id
    async with AsyncClient(
        transport=ASGITransport(app=_app(audit_pool, dev=True)), base_url="http://t"
    ) as client:
        res = await client.get(
            f"/api/v1/advising/students/{sid}/degree-audit",
            params={"program": "CS"},
            headers={"X-Admin-Email": demo_email("admin")},
        )
    assert res.status_code == 200
    body = res.json()
    assert body["track"] == "general"
    assert body["total_required"] == 123
    assert body["total_earned"] == 123
    assert body["status"] == "satisfied"


async def test_dashboard_no_major_uses_cs_shared_core(
    audit_pool: asyncpg.Pool,
) -> None:
    await _set_major(audit_pool, "salma_fawzy", None)
    async with AsyncClient(
        transport=ASGITransport(app=_app(audit_pool, student_key="salma_fawzy")),
        base_url="http://t",
    ) as client:
        res = await client.get("/api/v1/students/me/dashboard")
    assert res.status_code == 200
    progress = res.json()["degree_progress"]
    assert progress["available"] is True
    assert progress["program_code"] == "CS"
    assert progress["total_required_credits"] == 123
    assert progress["total_earned_credits"] == 123


async def test_eligible_courses_no_major_still_has_a_plan(
    audit_pool: asyncpg.Pool,
) -> None:
    """Eligible courses keeps its own plan choice (see the PR notes)."""
    await _set_major(audit_pool, "salma_fawzy", None)
    async with AsyncClient(
        transport=ASGITransport(app=_app(audit_pool, student_key="salma_fawzy")),
        base_url="http://t",
    ) as client:
        res = await client.get("/api/v1/students/me/eligible-courses")
    assert res.status_code == 200
    assert res.json()["plan_available"] is True


# --------------------------------------------------------------------------- #
# 12. Only the logged-in student, no student id parameter
# --------------------------------------------------------------------------- #
async def test_student_id_query_parameter_is_ignored(audit_pool: asyncpg.Pool) -> None:
    other = f"{SPEC['khaled_mounir'].student_id}"
    _, own, _ = await _audit(audit_pool, "salma_fawzy")
    _, with_param, _ = await _audit(audit_pool, "salma_fawzy", student_id=other)
    assert with_param == own
    assert with_param["total_earned"] == 138  # Salma's, not Khaled's 135


async def test_route_has_no_student_id_parameter() -> None:
    schema = create_app().openapi()["paths"]["/api/v1/students/me/degree-audit"]
    assert "parameters" not in schema["get"] or not schema["get"]["parameters"]


# --------------------------------------------------------------------------- #
# 13. The old route is admin-only
# --------------------------------------------------------------------------- #
async def _old_route(pool: asyncpg.Pool, headers: dict[str, str], *, dev: bool) -> Any:
    sid = SPEC["salma_fawzy"].student_id
    async with AsyncClient(
        transport=ASGITransport(app=_app(pool, dev=dev)), base_url="http://t"
    ) as client:
        return await client.get(
            f"/api/v1/advising/students/{sid}/degree-audit",
            params={"program": "CS", "track": "software_engineering"},
            headers=headers,
        )


@pytest.mark.parametrize(
    ("headers", "dev", "expected"),
    [
        ({"X-Student-Id": "990000049"}, True, 401),
        ({"X-Student-Id": "990000050"}, True, 401),
        ({"X-Admin-Email": demo_email("salma_fawzy")}, True, 403),
        ({"X-Admin-Email": demo_email("dr.mona")}, True, 403),
        ({"X-Admin-Email": "nobody@demo.smartcampus.test"}, True, 403),
        ({"X-Admin-Email": demo_email("admin")}, False, 401),
        ({"X-Admin-Email": demo_email("admin")}, True, 200),
    ],
    ids=[
        "student-own-id",
        "student-other-id",
        "student-email",
        "faculty",
        "unknown-email",
        "admin-outside-dev",
        "admin",
    ],
)
async def test_old_route_is_admin_only(
    audit_pool: asyncpg.Pool, headers: dict[str, str], dev: bool, expected: int
) -> None:
    res = await _old_route(audit_pool, headers, dev=dev)
    assert res.status_code == expected
    if expected != 200:
        assert "requirements" not in res.text


# --------------------------------------------------------------------------- #
# 14-15. No student ID, name or email in the response or the logs
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "key", ["salma_fawzy", "khaled_mounir", "rana_samy", "ziad_hamdy", "mariam_adly"]
)
async def test_no_identity_in_response_or_logs(
    audit_pool: asyncpg.Pool, key: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    spec = SPEC[key]
    _, body, text = await _audit(audit_pool, key)
    secrets = (
        str(spec.student_id),
        f"{spec.student_id:09d}",
        spec.full_name,
        demo_email(spec.key),
    )
    dumped = json.dumps(body, ensure_ascii=False)
    for secret in secrets:
        assert secret not in text
        assert secret not in dumped
        assert secret not in caplog.text
        for record in caplog.records:
            assert secret not in record.getMessage()
    assert "student_id" not in body
