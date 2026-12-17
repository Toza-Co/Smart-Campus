"""Determinism, edge-case and database tests for the demo data seed.

The pure tests need no database. The integration tests use a ``*_test`` database
(see ``backend/conftest.py``), run the loader twice, and compare row versions so
a second run must be a true no-op.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import asyncpg
import pytest_asyncio

from app.core.config import settings
from app.ingestion.load_student_records import term_for
from app.ingestion.store import create_pool, migrate_database
from app.seeds.demo_data import (
    DEMO_COURSE_BY_CODE,
    DEMO_COURSES,
    DEMO_EMAIL_DOMAIN,
    DEMO_STUDENT_ID_MAX,
    DEMO_STUDENT_ID_MIN,
    DEMO_STUDENT_SPECS,
    DemoDataset,
    build_demo_dataset,
    demo_catalog,
    demo_email,
)
from app.seeds.seed_demo import seed_database
from app.services.prereq_eligibility import (
    check_eligibility,
    load_completed,
    load_completed_credits,
    load_course_id,
    load_rule,
)

CENT = Decimal("0.01")

_DOCS_PATH = Path(__file__).resolve().parents[2] / "docs" / "demo_data.md"

_TRUNCATE_SQL = """
TRUNCATE message_feedback, chat_messages, chat_sessions, users,
         term_summaries, enrollments, students, terms,
         course_prerequisite_conditions, course_prerequisites,
         prerequisite_groups, courses
RESTART IDENTITY CASCADE
"""

_SNAPSHOT_ORDER = {
    "students": "student_id",
    "terms": "term_id",
    "enrollments": "enrollment_id",
    "term_summaries": "student_id, term_id",
    "users": "id",
    "chat_sessions": "id",
    "chat_messages": "id",
    "message_feedback": "message_id",
    "courses": "course_id",
    "course_codes": "code",
    "prerequisite_groups": "group_id",
    "course_prerequisites": "group_id, requires_course_id",
}

_STUDENT_BY_KEY = {spec.key: spec for spec in DEMO_STUDENT_SPECS}


def _attempts(
    dataset: DemoDataset, student_id: int, course_code: str
) -> list[tuple[str | None, str]]:
    """Return ``(grade, term_id)`` for one student/course in term order."""
    rows = [
        (e.grade, e.term_id)
        for e in dataset.enrollments
        if e.student_id == student_id and e.course_code == course_code
    ]
    return sorted(rows, key=lambda row: row[1])


def _is_passing(grade: str | None) -> bool:
    return grade is not None and grade not in {"F", "WF", "W", "WP", "I", "INC"}


# --------------------------------------------------------------------------- #
# Pure dataset tests
# --------------------------------------------------------------------------- #
def test_build_demo_dataset_is_deterministic() -> None:
    assert build_demo_dataset() == build_demo_dataset()


def test_dataset_volume_matches_the_demo_scale() -> None:
    dataset = build_demo_dataset()
    # 48 original students + 8 degree-audit students (Task 7.11, ids ...049-056).
    assert len(dataset.students) == 56
    assert len(dataset.users) == 66
    assert sum(1 for user in dataset.users if user.role == "student") == 56
    assert sum(1 for user in dataset.users if user.role != "student") == 10
    assert len(dataset.terms) == 9
    assert len(dataset.enrollments) == 1434
    assert len(dataset.term_summaries) == 382
    assert len(dataset.chat_sessions) == 10
    assert len(dataset.chat_messages) == 38
    assert len(dataset.message_feedback) == 6
    # 45 original courses + 22 SE-track plan courses for the audit students.
    assert len(DEMO_COURSES) == 67


def test_normal_students_have_clean_transcripts() -> None:
    normal = [spec for spec in DEMO_STUDENT_SPECS if spec.normal]
    assert len(normal) == 20
    assert {spec.student_id for spec in normal} == set(range(990000029, 990000049))
    special_grades = {"F", "WF", "W", "WP", "P", "TR", "I", "INC"}
    for spec in normal:
        assert spec.expected_prereq_violations == ()
        codes = [attempt.code for term in spec.terms for attempt in term.attempts]
        assert len(codes) == len(set(codes)), f"{spec.key} has a retake"
        for term in spec.terms:
            for attempt in term.attempts:
                assert attempt.grade not in special_grades, (
                    spec.key,
                    attempt.code,
                    attempt.grade,
                )


def test_ids_and_emails_are_synthetic_and_unique() -> None:
    dataset = build_demo_dataset()
    expected_ids = {spec.student_id for spec in DEMO_STUDENT_SPECS}
    assert {student.student_id for student in dataset.students} == expected_ids
    assert all(
        DEMO_STUDENT_ID_MIN <= student.student_id <= DEMO_STUDENT_ID_MAX
        for student in dataset.students
    )
    assert all(user.email.endswith(f"@{DEMO_EMAIL_DOMAIN}") for user in dataset.users)
    assert len({user.email for user in dataset.users}) == len(dataset.users)
    assert len({user.id for user in dataset.users}) == len(dataset.users)
    assert len({session.id for session in dataset.chat_sessions}) == len(
        dataset.chat_sessions
    )
    assert len({message.id for message in dataset.chat_messages}) == len(
        dataset.chat_messages
    )


def test_catalog_contains_every_prerequisite() -> None:
    catalog = demo_catalog()
    assert set(catalog) == set(DEMO_COURSE_BY_CODE)
    for course in DEMO_COURSES:
        for code in course.prerequisites:
            assert code in catalog, f"{course.code} needs missing {code}"


def test_named_students_cover_required_edge_cases() -> None:
    dataset = build_demo_dataset()
    maya = _STUDENT_BY_KEY["maya_khaled"].student_id
    omar = _STUDENT_BY_KEY["omar_farouk"].student_id
    sara = _STUDENT_BY_KEY["sara_mansour"].student_id
    karim = _STUDENT_BY_KEY["karim_nabil"].student_id

    # Repeated failed course: F then a later passing attempt.
    assert [grade for grade, _term in _attempts(dataset, maya, "CSC 204")] == [
        "F",
        "C+",
    ]

    # Transfer credit: earned but excluded from attempted credits and GPA.
    transfer_term = term_for(2024, "FALL").term_id
    transfer_summary = next(
        s
        for s in dataset.term_summaries
        if s.student_id == omar and s.term_id == transfer_term
    )
    assert transfer_summary.transfer_credits == Decimal("9.00")
    assert transfer_summary.attempted_credits == Decimal("0.00")
    assert transfer_summary.earned_credits == Decimal("9.00")
    assert transfer_summary.term_gpa is None

    # Missing prerequisite: CSC 331 without MATH 202.
    sara_attempts = {e.course_code for e in dataset.enrollments if e.student_id == sara}
    assert "CSC 331" in sara_attempts
    assert "MATH 202" not in sara_attempts
    assert _STUDENT_BY_KEY["sara_mansour"].expected_prereq_violations == ("CSC 331",)

    # Ready to graduate: 130+ earned credits.
    final_karim = next(
        s
        for s in dataset.term_summaries
        if s.student_id == karim and s.term_id == term_for(2026, "SPRG").term_id
    )
    assert final_karim.cum_earned_credits >= Decimal("130.00")


def test_only_sara_has_a_prerequisite_violation() -> None:
    """Every planned attempt except Sara's CSC 331 follows the demo catalog."""
    dataset = build_demo_dataset()
    violations: set[tuple[int, str]] = set()
    completed: dict[int, set[str]] = {}
    for enrollment in sorted(
        dataset.enrollments, key=lambda e: (e.student_id, e.sequence)
    ):
        done = completed.setdefault(enrollment.student_id, set())
        course = DEMO_COURSE_BY_CODE[enrollment.course_code]
        missing = [code for code in course.prerequisites if code not in done]
        if missing:
            violations.add((enrollment.student_id, enrollment.course_code))
        if _is_passing(enrollment.grade):
            done.add(enrollment.course_code)

    assert violations == {
        (spec.student_id, code)
        for spec in DEMO_STUDENT_SPECS
        for code in spec.expected_prereq_violations
    }


def test_term_summaries_are_arithmetically_consistent() -> None:
    dataset = build_demo_dataset()
    for summary in dataset.term_summaries:
        if summary.gpa_credits > 0:
            expected = (summary.quality_points / summary.gpa_credits).quantize(
                CENT, rounding=ROUND_HALF_UP
            )
            assert summary.term_gpa == expected
        else:
            assert summary.term_gpa is None
        if summary.cum_gpa_credits > 0:
            expected = (summary.cum_quality_points / summary.cum_gpa_credits).quantize(
                CENT, rounding=ROUND_HALF_UP
            )
            assert summary.cum_gpa == expected
        else:
            assert summary.cum_gpa is None
        assert summary.total_credits == summary.earned_credits
        assert summary.cum_total_credits == summary.cum_earned_credits
        assert summary.transfer_credits <= summary.earned_credits
        assert summary.cum_transfer_credits <= summary.cum_earned_credits


def test_chat_dataset_is_consistent() -> None:
    dataset = build_demo_dataset()
    assert len(dataset.chat_sessions) == 10
    assert len(dataset.chat_messages) == 38
    assert len(dataset.message_feedback) == 6
    assert {session.domain for session in dataset.chat_sessions} <= {
        "advising",
        "internships",
        "general",
    }

    message_by_id = {message.id: message for message in dataset.chat_messages}
    assert dataset.message_feedback
    for feedback in dataset.message_feedback:
        message = message_by_id[feedback.message_id]
        assert message.role == "assistant"
        assert feedback.rating in {-1, 1}

    for session in dataset.chat_sessions:
        messages = [
            message
            for message in dataset.chat_messages
            if message.session_id == session.id
        ]
        assert messages
        assert session.last_message_at == max(
            message.created_at for message in messages
        )


def test_all_named_students_are_documented() -> None:
    docs = _DOCS_PATH.read_text(encoding="utf-8")
    for spec in DEMO_STUDENT_SPECS:
        assert spec.full_name in docs
        assert demo_email(spec.key) in docs


def test_seed_never_writes_knowledge_vectors() -> None:
    seed_dir = Path(__file__).resolve().parents[1] / "app" / "seeds"
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in seed_dir.glob("*.py")
    )
    assert "INSERT INTO campus_knowledge" not in source
    assert "KnowledgeStore" not in source


# --------------------------------------------------------------------------- #
# Database integration tests
# --------------------------------------------------------------------------- #
@pytest_asyncio.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    connection = await create_pool(settings.DATABASE_URL)
    try:
        await connection.execute(_TRUNCATE_SQL)
        yield connection
    finally:
        await connection.execute(_TRUNCATE_SQL)
        await connection.close()


async def _snapshot(pool: asyncpg.Pool) -> dict[str, list[tuple[object, ...]]]:
    """Snapshot every seed-owned table, including PostgreSQL row versions."""
    result: dict[str, list[tuple[object, ...]]] = {}
    for table, order in _SNAPSHOT_ORDER.items():
        rows = await pool.fetch(
            f"SELECT xmin::text AS _xmin, * FROM {table} ORDER BY {order}"
        )
        result[table] = [tuple(row.values()) for row in rows]
    return result


async def test_db_seed_is_idempotent(pool: asyncpg.Pool) -> None:
    first = await seed_database(pool)
    assert first.counts["students"] == len(DEMO_STUDENT_SPECS)
    assert first.counts["chat_sessions"] == 10
    assert first.created_courses
    catalog_created_at = await pool.fetchval(
        "SELECT created_at FROM course_codes WHERE code = 'CSC 102'"
    )
    assert catalog_created_at == datetime(2022, 8, 1, tzinfo=timezone.utc)

    before = await _snapshot(pool)
    second = await seed_database(pool)
    after = await _snapshot(pool)

    assert before == after
    assert second.created_courses == ()
    assert second.attached_courses == ()
    assert second.added_prerequisites == ()
    assert not any(second.deleted.values())
    assert second.before == second.after


async def test_db_term_summaries_match_the_database_view(
    pool: asyncpg.Pool,
) -> None:
    report = await seed_database(pool)
    rows = await pool.fetch(
        """
        SELECT ts.student_id, ts.term_id,
               ts.attempted_credits, ts.earned_credits, ts.total_credits,
               ts.gpa_credits, ts.transfer_credits, ts.quality_points,
               ts.term_gpa, ts.cum_attempted_credits, ts.cum_earned_credits,
               ts.cum_total_credits, ts.cum_gpa_credits,
               ts.cum_transfer_credits, ts.cum_quality_points, ts.cum_gpa,
               v.attempted, v.earned, v.gpa_credits AS view_gpa_credits,
               v.qp, v.transfer, v.term_gpa AS view_term_gpa,
               v.cum_attempted, v.cum_earned,
               v.cum_gpa_credits AS view_cum_gpa_credits,
               v.cum_qp, v.cum_transfer, v.cum_gpa AS view_cum_gpa
        FROM term_summaries ts
        JOIN v_term_gpa v USING (student_id, term_id)
        WHERE ts.student_id BETWEEN $1 AND $2
        ORDER BY ts.student_id, ts.term_id
        """,
        DEMO_STUDENT_ID_MIN,
        DEMO_STUDENT_ID_MAX,
    )
    assert len(rows) == report.counts["term_summaries"]
    for row in rows:
        assert row["attempted_credits"] == row["attempted"]
        assert row["earned_credits"] == row["earned"]
        assert row["total_credits"] == row["earned_credits"]
        assert row["gpa_credits"] == row["view_gpa_credits"]
        assert row["quality_points"] == row["qp"]
        assert row["transfer_credits"] == row["transfer"]
        assert row["term_gpa"] == row["view_term_gpa"]
        assert row["cum_attempted_credits"] == row["cum_attempted"]
        assert row["cum_earned_credits"] == row["cum_earned"]
        assert row["cum_total_credits"] == row["cum_earned_credits"]
        assert row["cum_gpa_credits"] == row["view_cum_gpa_credits"]
        assert row["cum_quality_points"] == row["cum_qp"]
        assert row["cum_transfer_credits"] == row["cum_transfer"]
        assert row["cum_gpa"] == row["view_cum_gpa"]

    missing = await pool.fetchval(
        """
        SELECT count(*)
        FROM term_summaries ts
        LEFT JOIN v_term_gpa v USING (student_id, term_id)
        WHERE ts.student_id BETWEEN $1 AND $2
          AND v.student_id IS NULL
        """,
        DEMO_STUDENT_ID_MIN,
        DEMO_STUDENT_ID_MAX,
    )
    assert missing == 0


async def test_db_repeated_course_and_transfer_credit(
    pool: asyncpg.Pool,
) -> None:
    await seed_database(pool)
    maya = _STUDENT_BY_KEY["maya_khaled"].student_id
    omar = _STUDENT_BY_KEY["omar_farouk"].student_id

    attempts = await pool.fetch(
        """
        SELECT t.term_id, e.grade, v.counts_for_gpa
        FROM enrollments e
        JOIN terms t ON t.term_id = e.term_id
        JOIN v_transcript v ON v.enrollment_id = e.enrollment_id
        WHERE e.student_id = $1 AND e.course_code = 'CSC 204'
        ORDER BY t.term_order
        """,
        maya,
    )
    assert [row["grade"] for row in attempts] == ["F", "C+"]
    assert [row["counts_for_gpa"] for row in attempts] == [False, True]

    transfer = await pool.fetchrow(
        "SELECT * FROM term_summaries WHERE student_id = $1 AND term_id = $2",
        omar,
        term_for(2024, "FALL").term_id,
    )
    assert transfer["transfer_credits"] == Decimal("9.00")
    assert transfer["attempted_credits"] == Decimal("0.00")
    assert transfer["term_gpa"] is None


async def test_db_missing_prerequisite_and_ready_to_graduate(
    pool: asyncpg.Pool,
) -> None:
    await seed_database(pool)
    sara = _STUDENT_BY_KEY["sara_mansour"].student_id
    karim = _STUDENT_BY_KEY["karim_nabil"].student_id

    math_202 = await load_course_id(pool, "MATH 202")
    assert math_202 is not None
    sara_completed = await load_completed(pool, sara)
    assert math_202 not in sara_completed

    rule = await load_rule(pool, "CSC 331")
    assert rule.edges
    eligibility = await check_eligibility(pool, "CSC 331", sara)
    assert not eligibility.eligible

    karim_completed = await load_completed(pool, karim)
    assert await load_completed_credits(pool, karim) >= Decimal("130.00")
    code_to_id = {
        row["code"]: row["course_id"]
        for row in await pool.fetch("SELECT code, course_id FROM course_codes")
    }
    for definition in DEMO_COURSES:
        if code_to_id[definition.code] not in karim_completed:
            continue
        for prerequisite in definition.prerequisites:
            assert (
                code_to_id[prerequisite] in karim_completed
            ), f"Karim completed {definition.code} without {prerequisite}"


async def test_db_existing_catalog_row_is_reused(pool: asyncpg.Pool) -> None:
    course_id = await pool.fetchval(
        "INSERT INTO courses (canonical_code, title, default_credits) "
        "VALUES ('CSC 101', 'Existing Introduction', 5.00) "
        "RETURNING course_id"
    )
    await pool.execute(
        "INSERT INTO course_codes (code, course_id, is_primary) "
        "VALUES ('CSC 101', $1, TRUE)",
        course_id,
    )

    await seed_database(pool)

    course = await pool.fetchrow(
        "SELECT title, default_credits FROM courses WHERE course_id = $1",
        course_id,
    )
    assert course["title"] == "Existing Introduction"
    assert course["default_credits"] == Decimal("5.00")
    layla = _STUDENT_BY_KEY["layla_hassan"].student_id
    credits = await pool.fetchval(
        "SELECT credits FROM enrollments "
        "WHERE student_id = $1 AND course_code = 'CSC 101'",
        layla,
    )
    assert credits == Decimal("5.00")


async def test_db_existing_prerequisite_groups_are_not_extended(
    pool: asyncpg.Pool,
) -> None:
    csc_101 = await pool.fetchval(
        "INSERT INTO courses (canonical_code, title, default_credits) "
        "VALUES ('CSC 101', 'Introduction to Computational Thinking', 3.00) "
        "RETURNING course_id"
    )
    await pool.execute(
        "INSERT INTO course_codes (code, course_id, is_primary) "
        "VALUES ('CSC 101', $1, TRUE)",
        csc_101,
    )
    csc_331 = await pool.fetchval(
        "INSERT INTO courses (canonical_code, title, default_credits) "
        "VALUES ('CSC 331', 'Introduction to Data Science', 3.00) "
        "RETURNING course_id"
    )
    await pool.execute(
        "INSERT INTO course_codes (code, course_id, is_primary) "
        "VALUES ('CSC 331', $1, TRUE)",
        csc_331,
    )
    group_id = await pool.fetchval(
        "INSERT INTO prerequisite_groups (course_id) VALUES ($1) RETURNING group_id",
        csc_331,
    )
    await pool.execute(
        "INSERT INTO course_prerequisites "
        "(group_id, course_id, requires_course_id, type) "
        "VALUES ($1, $2, $3, 'prerequisite')",
        group_id,
        csc_331,
        csc_101,
    )

    report = await seed_database(pool)
    assert "CSC 331" not in report.added_prerequisites

    requires = await pool.fetch(
        "SELECT requires_course_id FROM course_prerequisites "
        "WHERE course_id = $1 ORDER BY requires_course_id",
        csc_331,
    )
    assert [row["requires_course_id"] for row in requires] == [csc_101]
