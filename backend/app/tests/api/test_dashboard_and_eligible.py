"""Tests for Task 7.3 Part A: identity dependency, dashboard, and eligible courses."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings, settings
from app.db.session import get_db
from app.ingestion.load_student_records import term_for
from app.ingestion.store import apply_migration, create_pool, migrate_database
from app.main import create_app
from app.schemas.dashboard import DashboardResponse, build_dashboard_openapi
from app.services.rules import (
    CS_OLD_BYLAWS_INTERNSHIP_REFERENCE,
    INTERNSHIP_GUIDELINES_REFERENCE,
    STANDING_RULE_REFERENCE,
    evaluate_internship_eligibility,
    evaluate_standing,
)


# --------------------------------------------------------------------------- #
# Pure unit tests: config validation & rules.py
# --------------------------------------------------------------------------- #
def test_auth_mode_dev_fails_fast_in_staging_and_production() -> None:
    """AUTH_MODE='dev' must be rejected in staging and production environments."""
    base_kwargs: dict[str, Any] = {
        "POSTGRES_USER": "campus_admin",
        "POSTGRES_PASSWORD": "strong_prod_password_123!",
        "POSTGRES_DB": "smartcampus_db",
        "DEBUG": False,
        "OPENAI_API_KEY": "sk-real-key-value",
        "HUGGINGFACE_API_KEY": "hf-real-key-value",
        "LLM_API_KEY": "real-llm-key-value",
        "ALLOWED_ORIGINS": ["https://campus.nu.edu.eg"],
    }
    for env_name in ("staging", "production"):
        with pytest.raises(ValidationError, match="AUTH_MODE='dev' is forbidden"):
            Settings(ENVIRONMENT=env_name, AUTH_MODE="dev", **base_kwargs)

    ok_dev = Settings(ENVIRONMENT="development", AUTH_MODE="dev", **base_kwargs)
    assert ok_dev.AUTH_MODE == "dev"


def test_rules_unit_standing_and_internship() -> None:
    """Verify standing and internship rules including rule_not_determined."""
    good = evaluate_standing(Decimal("2.00"), "CS25")
    assert good.status == "good_standing"
    assert good.rule_reference == STANDING_RULE_REFERENCE

    prob = evaluate_standing(Decimal("1.99"), "CS25")
    assert prob.status == "probation"
    assert prob.rule_reference == STANDING_RULE_REFERENCE

    no_gpa = evaluate_standing(None, "CS25")
    assert no_gpa.status is None
    assert no_gpa.reason_code == "rule_not_determined"

    no_rule = evaluate_standing(Decimal("3.50"), "UNKNOWN", rule_defined=False)
    assert no_rule.status is None
    assert no_rule.rule_reference is None
    assert no_rule.reason_code == "rule_not_determined"

    undetermined = evaluate_internship_eligibility(
        Decimal("110"), Decimal("3.40"), "CS25"
    )
    assert undetermined.eligible is None
    assert undetermined.reasons[0].code == "rule_not_determined"
    assert undetermined.rule_reference == INTERNSHIP_GUIDELINES_REFERENCE

    cs_old_ineligible = evaluate_internship_eligibility(
        Decimal("90"), Decimal("3.00"), "CS-OLD"
    )
    assert cs_old_ineligible.eligible is False
    assert cs_old_ineligible.reasons[0].code == "insufficient_credits"
    assert cs_old_ineligible.rule_reference == CS_OLD_BYLAWS_INTERNSHIP_REFERENCE

    cs_old_eligible = evaluate_internship_eligibility(
        Decimal("106"), Decimal("3.00"), "CS-OLD"
    )
    assert cs_old_eligible.eligible is True
    assert cs_old_eligible.rule_reference == CS_OLD_BYLAWS_INTERNSHIP_REFERENCE


# --------------------------------------------------------------------------- #
# Database fixture for API integration tests
# --------------------------------------------------------------------------- #
@pytest_asyncio.fixture
async def db_pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL)
    await apply_migration(pool)
    await pool.execute(
        "TRUNCATE enrollments, students, terms, courses, programs RESTART IDENTITY CASCADE"
    )
    try:
        yield pool
    finally:
        await pool.close()


async def _seed_catalog_and_students(pool: asyncpg.Pool) -> dict[str, int]:
    """Seed a comprehensive catalog, prerequisite graph, degree plan, and students."""
    courses = [
        ("CSCI 101", "Introduction to Computer Science", 3, False),
        ("CSCI 102", "Structured Programming", 3, False),
        ("CSCI 201", "Data Structures and Algorithms", 3, False),
        ("CSCI 205", "Database Systems", 3, False),
        ("CSCI 310", "Operating Systems", 3, False),
        ("CSCI 320", "Computer Networks", 3, False),
        ("CSCI 350", "Embedded Systems", 3, False),
        ("CSCI 351", "Embedded Systems Lab", 1, False),
        ("CSCI 410", "Distributed Systems", 3, False),
        ("CSCI 490", "Senior Project I", 3, False),
        ("CSCI 499", "Special Topics Requiring Approval", 3, False),
        ("MATH 121", "Calculus I", 3, False),
        ("PHYS 101", "General Physics I", 3, False),
        ("ENGL 001", "Remedial English Placement", 0, False),
        ("ENGL 101", "Academic English I", 3, False),
        ("ETHC 001", "University Ethics Seminar", 0, False),
        ("HIST 201", "World History Outside Plan", 3, False),
        ("STUB 999", "STUB 999", 3, True),
    ]
    cids: dict[str, int] = {}
    for code, title, credits, is_stub in courses:
        cid = await pool.fetchval(
            "INSERT INTO courses (canonical_code, title, default_credits, is_stub) "
            "VALUES ($1, $2, $3, $4) RETURNING course_id",
            code,
            title,
            Decimal(credits),
            is_stub,
        )
        cids[code] = int(cid)
        await pool.execute(
            "INSERT INTO course_codes (code, course_id, is_primary) VALUES ($1, $2, TRUE)",
            code,
            cid,
        )

    async def add_groups(
        target: str, groups: list[list[tuple[str, str, str | None]]]
    ) -> None:
        tid = cids[target]
        for members in groups:
            gid = await pool.fetchval(
                "INSERT INTO prerequisite_groups (course_id) VALUES ($1) RETURNING group_id",
                tid,
            )
            for req_code, kind, min_g in members:
                await pool.execute(
                    "INSERT INTO course_prerequisites "
                    "(group_id, course_id, requires_course_id, type, min_grade) "
                    "VALUES ($1, $2, $3, $4, $5)",
                    gid,
                    tid,
                    cids[req_code],
                    kind,
                    min_g,
                )

    # CSCI 102 requires CSCI 101 with min_grade B
    await add_groups("CSCI 102", [[("CSCI 101", "prerequisite", "B")]])
    # CSCI 201 requires CSCI 101 AND MATH 121 (two AND groups)
    await add_groups(
        "CSCI 201",
        [
            [("CSCI 101", "prerequisite", None)],
            [("MATH 121", "prerequisite", None)],
        ],
    )
    # CSCI 310 requires CSCI 201
    await add_groups("CSCI 310", [[("CSCI 201", "prerequisite", None)]])
    # CSCI 320 requires CSCI 101 OR PHYS 101 (one OR group) with min_grade B-
    await add_groups(
        "CSCI 320",
        [
            [
                ("CSCI 101", "prerequisite", "B-"),
                ("PHYS 101", "prerequisite", "B-"),
            ]
        ],
    )
    # CSCI 350 requires CSCI 101 (prereq) AND CSCI 351 (corequisite)
    await add_groups(
        "CSCI 350",
        [
            [("CSCI 101", "prerequisite", None)],
            [("CSCI 351", "corequisite", None)],
        ],
    )
    # CSCI 410 requires CSCI 310 (unmet because CSCI 201 is only in-progress)
    await add_groups("CSCI 410", [[("CSCI 310", "prerequisite", None)]])

    # Non-course conditions:
    # CSCI 490 requires Senior standing (96 credits) -> unmet for 12-credit student
    await pool.execute(
        "INSERT INTO course_prerequisite_conditions (course_id, min_standing) "
        "VALUES ($1, 'Senior')",
        cids["CSCI 490"],
    )
    # CSCI 499 requires advisor_approval -> conditional (APPROVAL)
    await pool.execute(
        "INSERT INTO course_prerequisite_conditions "
        "(course_id, non_course_alternative, non_course_text) "
        "VALUES ($1, 'advisor_approval', 'Requires advisor approval')",
        cids["CSCI 499"],
    )
    # ENGL 001 has placement_test condition -> conditional (PLACEMENT)
    await pool.execute(
        "INSERT INTO course_prerequisite_conditions "
        "(course_id, non_course_alternative, non_course_text) "
        "VALUES ($1, 'placement_test', 'English placement exam')",
        cids["ENGL 001"],
    )

    # Degree plan for program "CS"
    prog_id = await pool.fetchval(
        "INSERT INTO programs (code, name) VALUES ('CS', 'Computer Science') "
        "RETURNING program_id"
    )
    plan_id = await pool.fetchval(
        "INSERT INTO degree_plans (program_id, track, catalog_year, total_credits) "
        "VALUES ($1, 'general', '2025', 129) RETURNING plan_id",
        prog_id,
    )
    req_core = await pool.fetchval(
        "INSERT INTO degree_requirements "
        "(plan_id, category, name, rule_type, min_credits) "
        "VALUES ($1, 'core', 'CS Core', 'all_of', 30) RETURNING requirement_id",
        plan_id,
    )
    for code in (
        "CSCI 101",
        "CSCI 102",
        "CSCI 201",
        "CSCI 205",
        "CSCI 310",
        "CSCI 320",
        "CSCI 350",
        "CSCI 351",
        "MATH 121",
        "PHYS 101",
        "ENGL 101",
    ):
        await pool.execute(
            "INSERT INTO degree_requirement_courses (requirement_id, course_id, placement_gated) "
            "VALUES ($1, $2, FALSE)",
            req_core,
            cids[code],
        )
    await pool.execute(
        "INSERT INTO degree_requirement_courses (requirement_id, course_id, placement_gated) "
        "VALUES ($1, $2, TRUE)",
        req_core,
        cids["ENGL 001"],
    )
    # Pattern rule for CSCI 400-level electives
    req_elec = await pool.fetchval(
        "INSERT INTO degree_requirements "
        "(plan_id, category, name, rule_type, min_credits) "
        "VALUES ($1, 'elective', 'CS 400 Electives', 'any_course', 6) RETURNING requirement_id",
        plan_id,
    )
    await pool.execute(
        "INSERT INTO degree_requirement_patterns "
        "(requirement_id, subject_prefix, min_level, max_level) "
        "VALUES ($1, 'CSCI', 400, 499)",
        req_elec,
    )

    # Terms
    for year, season in (
        (2023, "FALL"),
        (2024, "SPRG"),
        (2024, "FALL"),
        (2025, "SPRG"),
    ):
        t = term_for(year, season)
        await pool.execute(
            "INSERT INTO terms (term_id, academic_year, season, term_order) "
            "VALUES ($1, $2, $3, $4)",
            t.term_id,
            t.academic_year,
            t.season,
            t.term_order,
        )

    # Student 000000101 (BIGINT 101, leading zeros at API boundary): CS25 curriculum
    await pool.execute(
        "INSERT INTO students (student_id, full_name, curriculum, program, department) "
        "VALUES (101, 'Student One', 'CS25', 'CS', 'CS')"
    )
    enrollments_101 = [
        # 2023FALL: CSCI 101 F (later repeated), CSCI 101 0-cr LAB A, MATH 121 A, ENGL 101 TR, CSCI 205 F (never passed -> retake!)
        ("2023FALL", "CSCI 101", "LECT", 3, "F"),
        ("2023FALL", "CSCI 101", "LAB", 0, "A"),
        ("2023FALL", "MATH 121", "LECT", 3, "A"),
        ("2023FALL", "ENGL 101", "LECT", 3, "TR"),
        ("2023FALL", "CSCI 205", "LECT", 3, "F"),
        # 2024SPRG: CSCI 101 B (replaces F), PHYS 101 C
        ("2024SPRG", "CSCI 101", "LECT", 3, "B"),
        ("2024SPRG", "PHYS 101", "LECT", 3, "C"),
        # 2024FALL: PHYS 101 W (does NOT replace C), ETHC 001 0-cr P
        ("2024FALL", "PHYS 101", "LECT", 3, "W"),
        ("2024FALL", "ETHC 001", "LECT", 0, "P"),
        # 2025SPRG: CSCI 201 in-progress LECT (3 cr) + LAB (0 cr)
        ("2025SPRG", "CSCI 201", "LECT", 3, None),
        ("2025SPRG", "CSCI 201", "LAB", 0, None),
    ]
    for term_id, code, sub, cr, grade in enrollments_101:
        await pool.execute(
            "INSERT INTO enrollments "
            "(student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
            "VALUES (101, $1, $2, $3, $4, '01', $5, $6)",
            term_id,
            cids[code],
            code,
            sub,
            Decimal(cr),
            grade,
        )

    # Student 000000102: probation student on CS-OLD curriculum (GPA 1.00, 3 credits)
    await pool.execute(
        "INSERT INTO students (student_id, full_name, curriculum, program) "
        "VALUES (102, 'Probation Student', 'CS-OLD', 'BMD')"
    )
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (102, '2024FALL', $1, 'CSCI 101', 'LECT', '01', 3, 'D')",
        cids["CSCI 101"],
    )

    # Student 000000103: CS-OLD senior with >= 106 credits (105 TR + 3 A = 108 credits)
    await pool.execute(
        "INSERT INTO students (student_id, full_name, curriculum, program) "
        "VALUES (103, 'Senior CS Old Student', 'CS-OLD', 'CS')"
    )
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (103, '2023FALL', $1, 'ENGL 101', 'LECT', '01', 105, 'TR'), "
        "       (103, '2024FALL', $2, 'CSCI 101', 'LECT', '01', 3, 'A')",
        cids["ENGL 101"],
        cids["CSCI 101"],
    )

    # Student 000000104: only transfer + in-progress courses -> GPA is null
    await pool.execute(
        "INSERT INTO students (student_id, full_name, curriculum, program) "
        "VALUES (104, 'New Transfer Student', 'CS25', 'CS')"
    )
    await pool.execute(
        "INSERT INTO enrollments "
        "(student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (104, '2024FALL', $1, 'ENGL 101', 'LECT', '01', 3, 'TR'), "
        "       (104, '2025SPRG', $2, 'CSCI 101', 'LECT', '01', 3, NULL)",
        cids["ENGL 101"],
        cids["CSCI 101"],
    )

    return cids


def _make_app(pool: asyncpg.Pool, *, auth_mode: str = "dev"):
    app = create_app()
    test_settings = settings.model_copy(update={"AUTH_MODE": auth_mode})
    app.dependency_overrides[get_db] = lambda: pool
    app.dependency_overrides[get_settings] = lambda: test_settings
    return app


# --------------------------------------------------------------------------- #
# API tests: authentication & student identity
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_endpoints_reject_unauthenticated_when_auth_mode_none(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_catalog_and_students(db_pool)
    app = _make_app(db_pool, auth_mode="none")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for path in (
            "/api/v1/students/me/dashboard",
            "/api/v1/students/me/eligible-courses",
        ):
            resp = await client.get(path, headers={"X-Student-Id": "000000101"})
            assert resp.status_code == 401
            assert resp.json()["error"]["code"] == "unauthenticated"


@pytest.mark.asyncio
async def test_endpoints_validate_9_digit_student_id_header_in_dev_mode(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_catalog_and_students(db_pool)
    app = _make_app(db_pool, auth_mode="dev")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Missing header (even with query parameter student_id) -> 401
        r_missing = await client.get(
            "/api/v1/students/me/dashboard?student_id=000000101"
        )
        assert r_missing.status_code == 401
        assert r_missing.json()["error"]["code"] == "unauthenticated"

        # Invalid formats -> 401
        for bad_id in ("101", "12345678", "1234567890", "00000010A"):
            r_bad = await client.get(
                "/api/v1/students/me/dashboard",
                headers={"X-Student-Id": bad_id},
            )
            assert r_bad.status_code == 401
            assert r_bad.json()["error"]["code"] == "unauthenticated"


# --------------------------------------------------------------------------- #
# API tests: GET /api/v1/students/me/dashboard
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_dashboard_multi_term_repeat_withdrawal_transfer_in_progress(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_catalog_and_students(db_pool)
    app = _make_app(db_pool, auth_mode="dev")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "000000101"},
        )
        assert resp.status_code == 200
        body = resp.json()

        # Never echo student_id anywhere in response
        assert "student_id" not in body
        assert "student_id" not in body["student"]
        assert "000000101" not in resp.text

        assert body["student"] == {"curriculum": "CS25", "department": "CS"}

        # Hand-verified GPA:
        # MATH 121 (3 cr * 4.0 = 12) + CSCI 101 repeat B (3 cr * 3.0 = 9)
        # + PHYS 101 C not replaced by W (3 cr * 2.0 = 6) + CSCI 205 F (3 cr * 0.0 = 0)
        # = 27.0 quality points / 12.0 GPA credits = 2.25
        expected_gpa = round((3 * 4.0 + 3 * 3.0 + 3 * 2.0 + 3 * 0.0) / 12.0, 2)
        assert expected_gpa == 2.25
        assert body["summary"]["cumulative_gpa"] == expected_gpa
        # Hand-verified earned credits:
        # MATH 121 (3) + ENGL 101 TR (3) + CSCI 101 B (3) + PHYS 101 C (3) + ETHC 001 P (0) = 12.0
        assert body["summary"]["credits_earned"] == 12.0
        # Completed non-transfer attempted credits:
        # 2023FALL (CSCI 101 3 + MATH 121 3 + CSCI 205 3 = 9; ENGL 101 TR excluded)
        # + 2024SPRG (CSCI 101 3 + PHYS 101 3 = 6) + 2024FALL (PHYS 101 W 3 + ETHC 001 0 = 3) = 18.0
        # 2025SPRG in-progress (3.0) is excluded from credits_attempted
        assert body["summary"]["credits_attempted"] == 18.0
        # In-progress credits: CSCI 201 LECT (3.0); 0-credit LAB adds 0
        assert body["summary"]["credits_in_progress"] == 3.0
        assert body["summary"]["gpa_basis"] == "provisional"

        assert body["current_term"] == "2025SPRG"
        assert [t["term_id"] for t in body["terms"]] == [
            "2023FALL",
            "2024SPRG",
            "2024FALL",
            "2025SPRG",
        ]
        assert [t["status"] for t in body["terms"]] == [
            "complete",
            "complete",
            "complete",
            "in_progress",
        ]
        assert body["terms"][-1]["credits_attempted"] == 0.0
        assert body["terms"][-1]["credits_in_progress"] == 3.0
        assert body["terms"][-1]["term_gpa"] is None

        # Grade distribution: one count per (term_id, course_id) graded attempt
        # 2023FALL: CSCI 101 F (LECT beats 0-cr LAB A), MATH 121 A, ENGL 101 TR, CSCI 205 F
        # 2024SPRG: CSCI 101 B, PHYS 101 C
        # 2024FALL: PHYS 101 W, ETHC 001 P
        assert body["grade_distribution"] == {
            "A": 1,
            "B": 1,
            "C": 1,
            "F": 2,
            "P": 1,
            "TR": 1,
            "W": 1,
        }

        # Current courses: CSCI 201 LECT (3) + LAB (0) collapsed into one entry
        assert body["current_courses"] == [
            {
                "course_code": "CSCI 201",
                "title": "Data Structures and Algorithms",
                "credits": 3.0,
                "term_id": "2025SPRG",
            }
        ]

        # Degree progress: CS25 matches seeded 2025 CS plan; ENGL 001 is placement_gated -> core is 'review'
        dp = body["degree_progress"]
        assert dp["available"] is True
        assert dp["program_code"] == "CS"
        assert dp["catalog_year"] == "2025"
        assert dp["total_required_credits"] == 129.0
        cat_by_name = {c["category"]: c for c in dp["categories"]}
        assert cat_by_name["core"]["status"] == "review"
        assert cat_by_name["core"]["required_credits"] == 30.0
        assert cat_by_name["core"]["earned_credits"] == 12.0
        assert cat_by_name["elective"]["status"] == "unmet"

        assert body["standing"] == {
            "status": "good_standing",
            "rule_reference": STANDING_RULE_REFERENCE,
        }
        assert body["internship_eligibility"]["eligible"] is None
        assert (
            body["internship_eligibility"]["reasons"][0]["code"]
            == "rule_not_determined"
        )
        assert body["data_source"] == "demo_anonymized"
        assert body["demo_mode"] is True
        assert body["data_as_of"] is not None
        assert body["generated_at"] is not None


@pytest.mark.asyncio
async def test_dashboard_probation_senior_internship_null_gpa_and_404(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_catalog_and_students(db_pool)
    app = _make_app(db_pool, auth_mode="dev")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Student 000000102: probation (GPA 1.00 < 2.00), CS-OLD -> degree_progress unavailable
        r_prob = await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "000000102"},
        )
        assert r_prob.status_code == 200
        b_prob = r_prob.json()
        assert b_prob["summary"]["cumulative_gpa"] == 1.0
        assert b_prob["standing"]["status"] == "probation"
        assert b_prob["degree_progress"]["available"] is False
        assert b_prob["degree_progress"]["reason"] is not None
        assert b_prob["internship_eligibility"]["eligible"] is False
        assert (
            b_prob["internship_eligibility"]["reasons"][0]["code"]
            == "insufficient_credits"
        )

        # Student 000000103: CS-OLD with 108 earned credits -> eligible
        r_sen = await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "000000103"},
        )
        assert r_sen.status_code == 200
        b_sen = r_sen.json()
        assert b_sen["summary"]["credits_earned"] == 108.0
        assert b_sen["degree_progress"]["available"] is False
        assert b_sen["internship_eligibility"]["eligible"] is True
        assert (
            b_sen["internship_eligibility"]["rule_reference"]
            == CS_OLD_BYLAWS_INTERNSHIP_REFERENCE
        )

        # Student 000000104: only TR and in-progress -> null GPA & null standing
        r_null = await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "000000104"},
        )
        assert r_null.status_code == 200
        b_null = r_null.json()
        assert b_null["summary"]["cumulative_gpa"] is None
        assert b_null["summary"]["credits_earned"] == 3.0
        assert b_null["summary"]["credits_in_progress"] == 3.0
        assert b_null["standing"]["status"] is None

        # Unknown student -> 404 student_not_found
        r_404 = await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "999999999"},
        )
        assert r_404.status_code == 404
        assert r_404.json()["error"]["code"] == "student_not_found"


@pytest.mark.asyncio
async def test_dashboard_ai_bi_no_plan_zero_enrollments_and_only_in_progress(
    db_pool: asyncpg.Pool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cids = await _seed_catalog_and_students(db_pool)

    # AI student (even with CS plan seeded, must NEVER use CS plan)
    await db_pool.execute(
        "INSERT INTO students (student_id, full_name, curriculum, program, department) "
        "VALUES (105, 'AI Student', 'Artificial Intelligence', 'AI', 'Computer Science')"
    )
    await db_pool.execute(
        "INSERT INTO enrollments (student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (105, '2025SPRG', $1, 'CSCI 101', 'LECT', '01', 3, 'A')",
        cids["CSCI 101"],
    )

    # Student with zero enrollments
    await db_pool.execute(
        "INSERT INTO students (student_id, full_name, curriculum, program, department) "
        "VALUES (106, 'Empty Student', 'CS25', 'CS', 'CS')"
    )

    # Student with ONLY an in-progress term (including a 0-credit course)
    await db_pool.execute(
        "INSERT INTO students (student_id, full_name, curriculum, program, department) "
        "VALUES (107, 'Freshman Student', 'Biomedical Informatics', 'BMD', 'Biomedical Informatics')"
    )
    await db_pool.execute(
        "INSERT INTO enrollments (student_id, term_id, course_id, course_code, sub_type, section, credits, grade) "
        "VALUES (107, '2025SPRG', $1, 'CSCI 101', 'LECT', '01', 3, NULL), "
        "       (107, '2025SPRG', $2, 'ETHC 001', 'LECT', '01', 0, NULL)",
        cids["CSCI 101"],
        cids["ETHC 001"],
    )

    caplog.set_level(logging.DEBUG)
    app = _make_app(db_pool, auth_mode="dev")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        # AI student: degree_progress.available is False
        r_ai = await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "000000105"},
        )
        assert r_ai.status_code == 200
        b_ai = r_ai.json()
        assert b_ai["degree_progress"]["available"] is False
        assert b_ai["degree_progress"]["categories"] == []

        # Zero enrollments: empty lists, null GPA, not an error
        r_empty = await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "000000106"},
        )
        assert r_empty.status_code == 200
        b_empty = r_empty.json()
        assert b_empty["current_term"] is None
        assert b_empty["terms"] == []
        assert b_empty["current_courses"] == []
        assert b_empty["grade_distribution"] == {}
        assert b_empty["summary"]["cumulative_gpa"] is None
        assert b_empty["summary"]["credits_earned"] == 0.0
        assert b_empty["standing"]["status"] is None

        # Only in-progress term: BI student gets available=False, 0-cr course shown
        r_ip = await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "000000107"},
        )
        assert r_ip.status_code == 200
        b_ip = r_ip.json()
        assert b_ip["degree_progress"]["available"] is False
        assert b_ip["summary"]["cumulative_gpa"] is None
        assert b_ip["summary"]["credits_attempted"] == 0.0
        assert b_ip["summary"]["credits_in_progress"] == 3.0
        assert b_ip["grade_distribution"] == {}
        assert len(b_ip["terms"]) == 1
        assert b_ip["terms"][0]["status"] == "in_progress"
        assert [(c["course_code"], c["credits"]) for c in b_ip["current_courses"]] == [
            ("CSCI 101", 3.0),
            ("ETHC 001", 0.0),
        ]

        # 404 path also logs masked ID only
        await client.get(
            "/api/v1/students/me/dashboard",
            headers={"X-Student-Id": "999999999"},
        )

    assert "******105" in caplog.text
    for sid in ("000000105", "000000106", "000000107", "999999999"):
        assert sid not in caplog.text


@pytest.mark.asyncio
async def test_dashboard_constant_query_count(db_pool: asyncpg.Pool) -> None:
    from app.db.student_records_repository import PostgresStudentRecordsRepository

    await _seed_catalog_and_students(db_pool)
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

        async def fetchval(self, sql: str, *args: Any) -> Any:
            calls.append("fetchval")
            return await self._conn.fetchval(sql, *args)

    async with db_pool.acquire() as conn:
        snap_102 = await PostgresStudentRecordsRepository(
            CountingConn(conn)
        ).get_dashboard_snapshot("000000102")
    assert snap_102 is not None
    # Unsupported program short-circuits plan lookup: summary + terms + rows = 3
    assert len(calls) == 3

    calls.clear()
    async with db_pool.acquire() as conn:
        snap_103 = await PostgresStudentRecordsRepository(
            CountingConn(conn)
        ).get_dashboard_snapshot("000000103")
    assert snap_103 is not None
    # Constant query count when plan lookup runs and no old-bylaws plan matches: 4
    assert len(calls) == 4


def test_dashboard_example_and_openapi_docs_match_schema() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    example_path = repo_root / "docs" / "dashboard_example.json"
    openapi_path = repo_root / "docs" / "dashboard_openapi.json"
    if not example_path.exists() or not openapi_path.exists():
        pytest.skip("docs/ directory not mounted inside backend-only container")

    example_data = json.loads(example_path.read_text(encoding="utf-8"))
    validated = DashboardResponse.model_validate(example_data)
    assert validated.summary.gpa_basis == "provisional"
    assert "student_id" not in example_data
    assert "student_id" not in example_data["student"]

    committed_openapi = json.loads(openapi_path.read_text(encoding="utf-8"))
    live_openapi = build_dashboard_openapi(create_app().openapi())
    assert committed_openapi == live_openapi


# --------------------------------------------------------------------------- #
# API tests: GET /api/v1/students/me/eligible-courses
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_eligible_courses_full_evaluation_and_filters(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_catalog_and_students(db_pool)
    app = _make_app(db_pool, auth_mode="dev")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/students/me/eligible-courses",
            headers={"X-Student-Id": "000000101"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["plan_available"] is True

        eligible_by_code = {item["course_code"]: item for item in body["eligible"]}
        cond_by_code = {item["course_code"]: item for item in body["conditional"]}

        # Passed courses (CSCI 101, MATH 121, ENGL 101, PHYS 101, ETHC 001) and
        # in-progress courses (CSCI 201) MUST be excluded
        for excluded in (
            "CSCI 101",
            "MATH 121",
            "ENGL 101",
            "PHYS 101",
            "ETHC 001",
            "CSCI 201",
        ):
            assert excluded not in eligible_by_code
            assert excluded not in cond_by_code

        # Unmet prerequisites (CSCI 310 requires CSCI 201 which is only in-progress;
        # CSCI 410 requires CSCI 310; CSCI 490 requires Senior standing) MUST be excluded
        for unmet in ("CSCI 310", "CSCI 410", "CSCI 490"):
            assert unmet not in eligible_by_code
            assert unmet not in cond_by_code

        # CSCI 102 (prereq CSCI 101 min_grade B; student has B) -> eligible
        assert "CSCI 102" in eligible_by_code
        assert eligible_by_code["CSCI 102"]["in_degree_plan"] is True
        assert eligible_by_code["CSCI 102"]["retake"] is False

        # CSCI 320 (OR group: CSCI 101 >= B- OR PHYS 101 >= B-; student has CSCI 101 B and PHYS 101 C) -> eligible
        assert "CSCI 320" in eligible_by_code

        # CSCI 205 (failed in 2023FALL with F and never passed) -> eligible with retake=True
        assert "CSCI 205" in eligible_by_code
        assert eligible_by_code["CSCI 205"]["retake"] is True

        # CSCI 350 (prereq CSCI 101 met; coreq CSCI 351 not yet taken) -> eligible with corequisites_needed=["CSCI 351"]
        assert "CSCI 350" in eligible_by_code
        assert eligible_by_code["CSCI 350"]["corequisites_needed"] == ["CSCI 351"]

        # HIST 201 (outside degree plan) and STUB 999 (stub course -> title is null)
        assert eligible_by_code["HIST 201"]["in_degree_plan"] is False
        assert eligible_by_code["STUB 999"]["title"] is None
        assert eligible_by_code["STUB 999"]["in_degree_plan"] is False

        # Conditional courses: ENGL 001 (PLACEMENT) and CSCI 499 (APPROVAL, matches 400-level pattern -> in_degree_plan=True)
        assert "ENGL 001" not in eligible_by_code
        assert "CSCI 499" not in eligible_by_code
        assert cond_by_code["ENGL 001"]["reasons"] == ["PLACEMENT"]
        assert cond_by_code["ENGL 001"]["in_degree_plan"] is True
        assert cond_by_code["CSCI 499"]["reasons"] == ["APPROVAL"]
        assert cond_by_code["CSCI 499"]["in_degree_plan"] is True

        # Query filter: include_conditional=false & in_plan_only=true
        r_filtered = await client.get(
            "/api/v1/students/me/eligible-courses?include_conditional=false&in_plan_only=true",
            headers={"X-Student-Id": "000000101"},
        )
        assert r_filtered.status_code == 200
        b_filtered = r_filtered.json()
        assert b_filtered["conditional"] == []
        assert all(item["in_degree_plan"] is True for item in b_filtered["eligible"])
        filtered_codes = {item["course_code"] for item in b_filtered["eligible"]}
        assert "HIST 201" not in filtered_codes
        assert "STUB 999" not in filtered_codes


@pytest.mark.asyncio
async def test_eligible_courses_plan_unavailable_and_min_grade_rejection(
    db_pool: asyncpg.Pool,
) -> None:
    await _seed_catalog_and_students(db_pool)
    app = _make_app(db_pool, auth_mode="dev")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Student 000000102 has curriculum='CS-OLD', program='BMD' (no BMD plan loaded)
        # and completed CSCI 101 with grade 'D' (fails CSCI 102's min_grade 'B' and CSCI 320's min_grade 'B-').
        resp = await client.get(
            "/api/v1/students/me/eligible-courses",
            headers={"X-Student-Id": "000000102"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["plan_available"] is False
        assert all(item["in_degree_plan"] is None for item in body["eligible"])
        assert all(item["in_degree_plan"] is None for item in body["conditional"])

        codes = {item["course_code"] for item in body["eligible"]}
        # Grade D on CSCI 101 does NOT unlock CSCI 102 (needs B) or CSCI 320 (needs B-)
        assert "CSCI 102" not in codes
        assert "CSCI 320" not in codes
        # Grade D on CSCI 101 DOES unlock CSCI 350 (no min_grade on CSCI 101, plus coreq CSCI 351)
        assert "CSCI 350" in codes


@pytest.mark.asyncio
async def test_eligible_courses_constant_query_count_as_catalog_grows(
    db_pool: asyncpg.Pool,
) -> None:
    """Verify query count is O(1) and does not grow with the number of catalog courses."""
    await _seed_catalog_and_students(db_pool)

    async def count_queries_for_request() -> int:
        query_count = 0
        orig_fetch = asyncpg.Connection.fetch
        orig_fetchrow = asyncpg.Connection.fetchrow

        async def wrapped_fetch(self, query, *args, **kwargs):
            nonlocal query_count
            query_count += 1
            return await orig_fetch(self, query, *args, **kwargs)

        async def wrapped_fetchrow(self, query, *args, **kwargs):
            nonlocal query_count
            query_count += 1
            return await orig_fetchrow(self, query, *args, **kwargs)

        asyncpg.Connection.fetch = wrapped_fetch
        asyncpg.Connection.fetchrow = wrapped_fetchrow
        try:
            app = _make_app(db_pool, auth_mode="dev")
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                r = await client.get(
                    "/api/v1/students/me/eligible-courses",
                    headers={"X-Student-Id": "000000101"},
                )
                assert r.status_code == 200
        finally:
            asyncpg.Connection.fetch = orig_fetch
            asyncpg.Connection.fetchrow = orig_fetchrow
        return query_count

    small_catalog_queries = await count_queries_for_request()

    # Add 150 more courses with prerequisites to the catalog
    for i in range(150):
        code = f"ELEC {500 + i}"
        cid = await db_pool.fetchval(
            "INSERT INTO courses (canonical_code, title, default_credits) "
            "VALUES ($1, $2, 3) RETURNING course_id",
            code,
            f"Elective {i}",
        )
        await db_pool.execute(
            "INSERT INTO course_codes (code, course_id, is_primary) VALUES ($1, $2, TRUE)",
            code,
            cid,
        )

    large_catalog_queries = await count_queries_for_request()
    assert small_catalog_queries == large_catalog_queries
    assert large_catalog_queries <= 9
