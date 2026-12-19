"""Idempotent loader for the deterministic synthetic demo dataset.

WHAT IT DOES
------------
``python -m app.seeds.seed_demo`` writes the pure dataset from
:mod:`app.seeds.demo_data` into PostgreSQL:

* reuse an existing catalog row for each demo course, or create only the
  missing course/code rows;
* add the demo prerequisite groups only when a course has no groups yet;
* upsert the 48 named students, their terms, every attempt, and the
  recomputed ``term_summaries``;
* upsert the demo users, ten chat sessions, their messages and feedback;
* delete only stale rows owned by the reserved demo ids / email domain.

SAFETY
------
All generated students use ids ``990000001``-``990000099`` and email addresses
ending in ``@demo.smartcampus.test``. The loader never writes
``campus_knowledge``: baseline retrieval vectors come from real ingestion
(Task 2.9). Parking data is intentionally out of scope.

IDEMPOTENCY
-----------
Every seed row has a deterministic key (student id, enrollment key, or UUID5).
Timestamps are fixed constants, never ``now()``. Upserts use a changed-row
predicate, so running the command twice leaves the second run with no writes.
Run ``--dry-run`` to inspect the pure dataset without touching a database.

USAGE (from ``backend/``)
-------------------------
    python -m app.seeds.seed_demo --dry-run
    python -m app.seeds.seed_demo

EXIT CODES
----------
    0 success, 1 validation or database failure
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Sequence

from app.core.config import settings
from app.ingestion.store import create_pool, migrate_database
from app.seeds.demo_data import (
    DEMO_COURSES,
    DEMO_EMAIL_DOMAIN,
    DEMO_SEED,
    DEMO_STUDENT_ID_MAX,
    DEMO_STUDENT_ID_MIN,
    DEMO_STUDENT_SPECS,
    CatalogCourse,
    ChatMessageRecord,
    ChatSessionRecord,
    DemoDataset,
    EnrollmentRecord,
    FeedbackRecord,
    GradeInfo,
    StudentRecord,
    TermRecord,
    TermSummaryRecord,
    UserRecord,
    build_demo_dataset,
)

logger = logging.getLogger("smartcampus.seed_demo")

EXIT_OK = 0
EXIT_FAILURE = 1

_DEMO_DOMAIN_PATTERN = f"%@{DEMO_EMAIL_DOMAIN}"
_DEMO_CODES = tuple(course.code for course in DEMO_COURSES)

_CATALOG_LOOKUP_SQL = """
SELECT cc.code AS code, c.course_id, c.canonical_code, c.title, c.default_credits
FROM course_codes cc
JOIN courses c ON c.course_id = cc.course_id
WHERE cc.code = ANY($1::text[])
"""

_CANONICAL_LOOKUP_SQL = """
SELECT course_id, canonical_code, title, default_credits
FROM courses
WHERE canonical_code = $1
"""

_HAS_PRIMARY_SQL = """
SELECT EXISTS (
    SELECT 1 FROM course_codes WHERE course_id = $1 AND is_primary
)
"""

_INSERT_COURSE_SQL = """
INSERT INTO courses (canonical_code, title, default_credits, is_stub)
VALUES ($1, $2, $3, FALSE)
RETURNING course_id
"""

_ATTACH_CODE_SQL = """
INSERT INTO course_codes (code, course_id, is_primary, program_code, created_at)
VALUES ($1, $2, $3, NULL, '2022-08-01T00:00:00+00:00'::timestamptz)
ON CONFLICT (code) DO NOTHING
"""

_GRADE_SCALE_SQL = """
SELECT grade, quality_points, counts_in_gpa, is_passing
FROM grade_scale
"""

_HAS_GROUPS_SQL = """
SELECT EXISTS (
    SELECT 1 FROM prerequisite_groups WHERE course_id = $1
)
"""

_INSERT_GROUP_SQL = """
INSERT INTO prerequisite_groups (course_id, note, source_file)
VALUES ($1, $2, $3)
RETURNING group_id
"""

_INSERT_EDGE_SQL = """
INSERT INTO course_prerequisites
    (group_id, course_id, requires_course_id, type, min_grade)
VALUES ($1, $2, $3, 'prerequisite', NULL)
ON CONFLICT DO NOTHING
"""

_UPSERT_TERMS_SQL = """
INSERT INTO terms (term_id, academic_year, season, term_order)
VALUES ($1, $2, $3, $4)
ON CONFLICT (term_id) DO UPDATE SET
    academic_year = EXCLUDED.academic_year,
    season = EXCLUDED.season,
    term_order = EXCLUDED.term_order
WHERE (terms.academic_year, terms.season, terms.term_order)
    IS DISTINCT FROM
      (EXCLUDED.academic_year, EXCLUDED.season, EXCLUDED.term_order)
"""

_UPSERT_STUDENTS_SQL = """
INSERT INTO students
    (student_id, full_name, previous_school, program, major, degree_awarded,
     curriculum, department, created_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
ON CONFLICT (student_id) DO UPDATE SET
    full_name = EXCLUDED.full_name,
    previous_school = EXCLUDED.previous_school,
    program = EXCLUDED.program,
    major = EXCLUDED.major,
    degree_awarded = EXCLUDED.degree_awarded,
    curriculum = EXCLUDED.curriculum,
    department = EXCLUDED.department,
    created_at = EXCLUDED.created_at
WHERE (students.full_name, students.previous_school, students.program,
       students.major, students.degree_awarded, students.curriculum,
       students.department, students.created_at)
    IS DISTINCT FROM
      (EXCLUDED.full_name, EXCLUDED.previous_school, EXCLUDED.program,
       EXCLUDED.major, EXCLUDED.degree_awarded, EXCLUDED.curriculum,
       EXCLUDED.department, EXCLUDED.created_at)
"""

_UPSERT_USERS_SQL = """
INSERT INTO users (id, email, role, faculty, created_at, student_id)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (id) DO UPDATE SET
    email = EXCLUDED.email,
    role = EXCLUDED.role,
    faculty = EXCLUDED.faculty,
    created_at = EXCLUDED.created_at,
    student_id = EXCLUDED.student_id
WHERE (users.email, users.role, users.faculty, users.created_at, users.student_id)
    IS DISTINCT FROM
      (EXCLUDED.email, EXCLUDED.role, EXCLUDED.faculty, EXCLUDED.created_at,
       EXCLUDED.student_id)
"""

_UPSERT_SESSIONS_SQL = """
INSERT INTO chat_sessions
    (id, user_id, domain, created_at, last_message_at)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (id) DO UPDATE SET
    user_id = EXCLUDED.user_id,
    domain = EXCLUDED.domain,
    created_at = EXCLUDED.created_at,
    last_message_at = EXCLUDED.last_message_at
WHERE (chat_sessions.user_id, chat_sessions.domain, chat_sessions.created_at,
       chat_sessions.last_message_at)
    IS DISTINCT FROM
      (EXCLUDED.user_id, EXCLUDED.domain, EXCLUDED.created_at,
       EXCLUDED.last_message_at)
"""

_UPSERT_MESSAGES_SQL = """
INSERT INTO chat_messages
    (id, session_id, role, content, citations, prompt_version, token_count,
     latency_ms, created_at)
VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8, $9)
ON CONFLICT (id) DO UPDATE SET
    session_id = EXCLUDED.session_id,
    role = EXCLUDED.role,
    content = EXCLUDED.content,
    citations = EXCLUDED.citations,
    prompt_version = EXCLUDED.prompt_version,
    token_count = EXCLUDED.token_count,
    latency_ms = EXCLUDED.latency_ms,
    created_at = EXCLUDED.created_at
WHERE (chat_messages.session_id, chat_messages.role, chat_messages.content,
       chat_messages.citations, chat_messages.prompt_version,
       chat_messages.token_count, chat_messages.latency_ms,
       chat_messages.created_at)
    IS DISTINCT FROM
      (EXCLUDED.session_id, EXCLUDED.role, EXCLUDED.content,
       EXCLUDED.citations, EXCLUDED.prompt_version, EXCLUDED.token_count,
       EXCLUDED.latency_ms, EXCLUDED.created_at)
"""

_UPSERT_FEEDBACK_SQL = """
INSERT INTO message_feedback (message_id, rating, comment, created_at)
VALUES ($1, $2, $3, $4)
ON CONFLICT (message_id) DO UPDATE SET
    rating = EXCLUDED.rating,
    comment = EXCLUDED.comment,
    created_at = EXCLUDED.created_at
WHERE (message_feedback.rating, message_feedback.comment,
       message_feedback.created_at)
    IS DISTINCT FROM
      (EXCLUDED.rating, EXCLUDED.comment, EXCLUDED.created_at)
"""

_UPSERT_ENROLLMENTS_SQL = """
INSERT INTO enrollments
    (student_id, term_id, course_id, course_code, sub_type, section,
     curriculum, department, credits, grade, credits_earned, quality_points)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, NULL, NULL)
ON CONFLICT ON CONSTRAINT uq_enrollment_attempt DO UPDATE SET
    course_code = EXCLUDED.course_code,
    curriculum = EXCLUDED.curriculum,
    department = EXCLUDED.department,
    credits = EXCLUDED.credits,
    grade = EXCLUDED.grade,
    credits_earned = EXCLUDED.credits_earned,
    quality_points = EXCLUDED.quality_points
WHERE (enrollments.course_code, enrollments.curriculum,
       enrollments.department, enrollments.credits, enrollments.grade,
       enrollments.credits_earned, enrollments.quality_points)
    IS DISTINCT FROM
      (EXCLUDED.course_code, EXCLUDED.curriculum, EXCLUDED.department,
       EXCLUDED.credits, EXCLUDED.grade, EXCLUDED.credits_earned,
       EXCLUDED.quality_points)
"""

_UPSERT_SUMMARIES_SQL = """
INSERT INTO term_summaries
    (student_id, term_id, attempted_credits, earned_credits, total_credits,
     gpa_credits, transfer_credits, quality_points, term_gpa,
     cum_attempted_credits, cum_earned_credits, cum_total_credits,
     cum_gpa_credits, cum_transfer_credits, cum_quality_points, cum_gpa)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,
        $15, $16)
ON CONFLICT (student_id, term_id) DO UPDATE SET
    attempted_credits = EXCLUDED.attempted_credits,
    earned_credits = EXCLUDED.earned_credits,
    total_credits = EXCLUDED.total_credits,
    gpa_credits = EXCLUDED.gpa_credits,
    transfer_credits = EXCLUDED.transfer_credits,
    quality_points = EXCLUDED.quality_points,
    term_gpa = EXCLUDED.term_gpa,
    cum_attempted_credits = EXCLUDED.cum_attempted_credits,
    cum_earned_credits = EXCLUDED.cum_earned_credits,
    cum_total_credits = EXCLUDED.cum_total_credits,
    cum_gpa_credits = EXCLUDED.cum_gpa_credits,
    cum_transfer_credits = EXCLUDED.cum_transfer_credits,
    cum_quality_points = EXCLUDED.cum_quality_points,
    cum_gpa = EXCLUDED.cum_gpa
WHERE (term_summaries.attempted_credits, term_summaries.earned_credits,
       term_summaries.total_credits, term_summaries.gpa_credits,
       term_summaries.transfer_credits, term_summaries.quality_points,
       term_summaries.term_gpa, term_summaries.cum_attempted_credits,
       term_summaries.cum_earned_credits, term_summaries.cum_total_credits,
       term_summaries.cum_gpa_credits, term_summaries.cum_transfer_credits,
       term_summaries.cum_quality_points, term_summaries.cum_gpa)
    IS DISTINCT FROM
      (EXCLUDED.attempted_credits, EXCLUDED.earned_credits,
       EXCLUDED.total_credits, EXCLUDED.gpa_credits,
       EXCLUDED.transfer_credits, EXCLUDED.quality_points,
       EXCLUDED.term_gpa, EXCLUDED.cum_attempted_credits,
       EXCLUDED.cum_earned_credits, EXCLUDED.cum_total_credits,
       EXCLUDED.cum_gpa_credits, EXCLUDED.cum_transfer_credits,
       EXCLUDED.cum_quality_points, EXCLUDED.cum_gpa)
"""


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
@dataclass
class SeedReport:
    """What one loader run saw and wrote."""

    counts: dict[str, int]
    created_courses: tuple[str, ...] = ()
    attached_courses: tuple[str, ...] = ()
    added_prerequisites: tuple[str, ...] = ()
    deleted: dict[str, int] = field(default_factory=dict)
    before: dict[str, int] = field(default_factory=dict)
    after: dict[str, int] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Catalog and prerequisite setup
# --------------------------------------------------------------------------- #
async def ensure_demo_catalog(
    conn: Any,
) -> tuple[dict[str, CatalogCourse], list[str], list[str]]:
    """Return the demo catalog, creating only course rows that are missing.

    Existing rows win: their title and ``default_credits`` are used, so the
    generated transcripts respect the real catalog. When a course exists but
    the demo code is not attached yet, the code is added without changing the
    course's primary code.
    """
    rows = await conn.fetch(_CATALOG_LOOKUP_SQL, list(_DEMO_CODES))
    found = {row["code"]: row for row in rows}
    catalog: dict[str, CatalogCourse] = {}
    created: list[str] = []
    attached: list[str] = []

    for definition in DEMO_COURSES:
        row = found.get(definition.code)
        if row is not None:
            catalog[definition.code] = CatalogCourse(
                course_id=row["course_id"],
                code=definition.code,
                title=row["title"],
                credits=Decimal(row["default_credits"]),
            )
            continue

        existing = await conn.fetchrow(_CANONICAL_LOOKUP_SQL, definition.code)
        if existing is None:
            course_id = await conn.fetchval(
                _INSERT_COURSE_SQL,
                definition.code,
                definition.title,
                definition.credits,
            )
            await conn.execute(_ATTACH_CODE_SQL, definition.code, course_id, True)
            created.append(definition.code)
            catalog[definition.code] = CatalogCourse(
                course_id=course_id,
                code=definition.code,
                title=definition.title,
                credits=definition.credits,
            )
            continue

        course_id = existing["course_id"]
        has_primary = await conn.fetchval(_HAS_PRIMARY_SQL, course_id)
        if not has_primary:
            await conn.execute(
                _ATTACH_CODE_SQL, existing["canonical_code"], course_id, True
            )
            if existing["canonical_code"] != definition.code:
                await conn.execute(_ATTACH_CODE_SQL, definition.code, course_id, False)
                attached.append(definition.code)
        else:
            await conn.execute(_ATTACH_CODE_SQL, definition.code, course_id, False)
            attached.append(definition.code)

        catalog[definition.code] = CatalogCourse(
            course_id=course_id,
            code=definition.code,
            title=existing["title"],
            credits=Decimal(existing["default_credits"]),
        )

    return catalog, created, attached


async def load_grade_scale(conn: Any) -> dict[str, GradeInfo]:
    """Read the live grade policy so Python summaries mirror the database."""
    rows = await conn.fetch(_GRADE_SCALE_SQL)
    return {
        row["grade"]: GradeInfo(
            quality_points=row["quality_points"],
            counts_in_gpa=bool(row["counts_in_gpa"]),
            is_passing=bool(row["is_passing"]),
        )
        for row in rows
    }


async def ensure_demo_prerequisites(
    conn: Any, catalog: Mapping[str, CatalogCourse]
) -> list[str]:
    """Add demo prerequisite groups only to courses that have none.

    Existing catalog rules are authoritative and are never extended or
    replaced. Returning the codes that were changed makes the CLI report
    explicit.
    """
    added: list[str] = []
    for definition in DEMO_COURSES:
        if not definition.prerequisites:
            continue
        target = catalog[definition.code]
        has_groups = await conn.fetchval(_HAS_GROUPS_SQL, target.course_id)
        if has_groups:
            continue
        group_id = await conn.fetchval(
            _INSERT_GROUP_SQL,
            target.course_id,
            "seeded demo prerequisite",
            "app/seeds/demo_data.py",
        )
        edges = [
            (group_id, target.course_id, catalog[code].course_id)
            for code in definition.prerequisites
        ]
        await conn.executemany(_INSERT_EDGE_SQL, edges)
        added.append(definition.code)
    return added


# --------------------------------------------------------------------------- #
# Upserts
# --------------------------------------------------------------------------- #
async def _upsert_terms(conn: Any, terms: Sequence[TermRecord]) -> None:
    await conn.executemany(
        _UPSERT_TERMS_SQL,
        [(t.term_id, t.academic_year, t.season, t.term_order) for t in terms],
    )


async def _upsert_students(conn: Any, students: Sequence[StudentRecord]) -> None:
    await conn.executemany(
        _UPSERT_STUDENTS_SQL,
        [
            (
                s.student_id,
                s.full_name,
                s.previous_school,
                s.program,
                s.major,
                s.degree_awarded,
                s.curriculum,
                s.department,
                s.created_at,
            )
            for s in students
        ],
    )


async def _upsert_users(conn: Any, users: Sequence[UserRecord]) -> None:
    await conn.executemany(
        _UPSERT_USERS_SQL,
        [(u.id, u.email, u.role, u.faculty, u.created_at, u.student_id) for u in users],
    )


async def _upsert_sessions(
    conn: Any,
    sessions: Sequence[ChatSessionRecord],
    user_ids: Mapping[str, Any],
) -> None:
    await conn.executemany(
        _UPSERT_SESSIONS_SQL,
        [
            (
                s.id,
                user_ids[s.user_email],
                s.domain,
                s.created_at,
                s.last_message_at,
            )
            for s in sessions
        ],
    )


async def _upsert_messages(conn: Any, messages: Sequence[ChatMessageRecord]) -> None:
    rows = []
    for message in messages:
        rows.append(
            (
                message.id,
                message.session_id,
                message.role,
                message.content,
                json.dumps(message.citations, separators=(",", ":")),
                message.prompt_version,
                message.token_count,
                message.latency_ms,
                message.created_at,
            )
        )
    await conn.executemany(_UPSERT_MESSAGES_SQL, rows)


async def _upsert_feedback(conn: Any, feedback: Sequence[FeedbackRecord]) -> None:
    await conn.executemany(
        _UPSERT_FEEDBACK_SQL,
        [(f.message_id, f.rating, f.comment, f.created_at) for f in feedback],
    )


async def _upsert_enrollments(
    conn: Any, enrollments: Sequence[EnrollmentRecord]
) -> None:
    await conn.executemany(
        _UPSERT_ENROLLMENTS_SQL,
        [
            (
                e.student_id,
                e.term_id,
                e.course_id,
                e.course_code,
                e.sub_type,
                e.section,
                e.curriculum,
                e.department,
                e.credits,
                e.grade,
            )
            for e in enrollments
        ],
    )


async def _upsert_summaries(conn: Any, summaries: Sequence[TermSummaryRecord]) -> None:
    await conn.executemany(
        _UPSERT_SUMMARIES_SQL,
        [
            (
                s.student_id,
                s.term_id,
                s.attempted_credits,
                s.earned_credits,
                s.total_credits,
                s.gpa_credits,
                s.transfer_credits,
                s.quality_points,
                s.term_gpa,
                s.cum_attempted_credits,
                s.cum_earned_credits,
                s.cum_total_credits,
                s.cum_gpa_credits,
                s.cum_transfer_credits,
                s.cum_quality_points,
                s.cum_gpa,
            )
            for s in summaries
        ],
    )


# --------------------------------------------------------------------------- #
# Stale-row pruning
# --------------------------------------------------------------------------- #
def _status_count(status: str) -> int:
    """Extract the affected row count from an asyncpg command status."""
    try:
        return int(status.rsplit(" ", 1)[-1])
    except (IndexError, ValueError):
        return 0


async def _delete_ids(
    conn: Any, table: str, column: str, ids: Sequence[Any], cast: str
) -> int:
    if not ids:
        return 0
    status = await conn.execute(
        f"DELETE FROM {table} WHERE {column} = ANY($1::{cast}[])", list(ids)
    )
    return _status_count(status)


async def _prune_stale(conn: Any, dataset: DemoDataset) -> dict[str, int]:
    """Delete rows that earlier versions of this seed created and no longer use.

    Only reserved demo students and the demo email domain are touched. Terms
    and courses are shared catalog data, so they are never deleted here.
    """
    deleted: dict[str, int] = {}

    student_ids = [s.student_id for s in dataset.students]
    status = await conn.execute(
        "DELETE FROM students "
        "WHERE student_id BETWEEN $1 AND $2 "
        "AND NOT (student_id = ANY($3::bigint[]))",
        DEMO_STUDENT_ID_MIN,
        DEMO_STUDENT_ID_MAX,
        student_ids,
    )
    deleted["students"] = _status_count(status)

    enrollment_keys = {
        (e.student_id, e.term_id, e.course_id, e.sub_type, e.section)
        for e in dataset.enrollments
    }
    row = await conn.fetch(
        "SELECT enrollment_id, student_id, term_id, course_id, sub_type, section "
        "FROM enrollments WHERE student_id = ANY($1::bigint[])",
        student_ids,
    )
    stale_enrollments = [
        r["enrollment_id"]
        for r in row
        if (
            r["student_id"],
            r["term_id"],
            r["course_id"],
            r["sub_type"],
            r["section"],
        )
        not in enrollment_keys
    ]
    deleted["enrollments"] = await _delete_ids(
        conn, "enrollments", "enrollment_id", stale_enrollments, "bigint"
    )

    summary_keys = {(s.student_id, s.term_id) for s in dataset.term_summaries}
    rows = await conn.fetch(
        "SELECT student_id, term_id FROM term_summaries "
        "WHERE student_id = ANY($1::bigint[])",
        student_ids,
    )
    stale_summaries = [
        (r["student_id"], r["term_id"])
        for r in rows
        if (r["student_id"], r["term_id"]) not in summary_keys
    ]
    if stale_summaries:
        await conn.executemany(
            "DELETE FROM term_summaries WHERE student_id = $1 AND term_id = $2",
            stale_summaries,
        )
    deleted["term_summaries"] = len(stale_summaries)

    desired_emails = {u.email for u in dataset.users}
    rows = await conn.fetch(
        "SELECT id, email FROM users WHERE email LIKE $1", _DEMO_DOMAIN_PATTERN
    )
    stale_users = [r["id"] for r in rows if r["email"] not in desired_emails]
    deleted["users"] = await _delete_ids(conn, "users", "id", stale_users, "uuid")

    desired_sessions = {s.id for s in dataset.chat_sessions}
    rows = await conn.fetch(
        "SELECT s.id FROM chat_sessions s "
        "JOIN users u ON u.id = s.user_id "
        "WHERE u.email LIKE $1",
        _DEMO_DOMAIN_PATTERN,
    )
    stale_sessions = [r["id"] for r in rows if r["id"] not in desired_sessions]
    deleted["chat_sessions"] = await _delete_ids(
        conn, "chat_sessions", "id", stale_sessions, "uuid"
    )

    desired_messages = {m.id for m in dataset.chat_messages}
    rows = await conn.fetch(
        "SELECT id FROM chat_messages " "WHERE session_id = ANY($1::uuid[])",
        sorted(desired_sessions),
    )
    stale_messages = [r["id"] for r in rows if r["id"] not in desired_messages]
    deleted["chat_messages"] = await _delete_ids(
        conn, "chat_messages", "id", stale_messages, "uuid"
    )

    desired_feedback = {f.message_id for f in dataset.message_feedback}
    rows = await conn.fetch(
        "SELECT message_id FROM message_feedback " "WHERE message_id = ANY($1::uuid[])",
        sorted(desired_messages),
    )
    stale_feedback = [
        r["message_id"] for r in rows if r["message_id"] not in desired_feedback
    ]
    deleted["message_feedback"] = await _delete_ids(
        conn, "message_feedback", "message_id", stale_feedback, "uuid"
    )

    return deleted


# --------------------------------------------------------------------------- #
# Seed counters
# --------------------------------------------------------------------------- #
async def _seed_counts(conn: Any) -> dict[str, int]:
    """Count only rows owned by this seed, for the CLI report and tests."""
    students = await conn.fetchval(
        "SELECT count(*) FROM students WHERE student_id BETWEEN $1 AND $2",
        DEMO_STUDENT_ID_MIN,
        DEMO_STUDENT_ID_MAX,
    )
    enrollments = await conn.fetchval(
        "SELECT count(*) FROM enrollments " "WHERE student_id BETWEEN $1 AND $2",
        DEMO_STUDENT_ID_MIN,
        DEMO_STUDENT_ID_MAX,
    )
    summaries = await conn.fetchval(
        "SELECT count(*) FROM term_summaries " "WHERE student_id BETWEEN $1 AND $2",
        DEMO_STUDENT_ID_MIN,
        DEMO_STUDENT_ID_MAX,
    )
    users = await conn.fetchval(
        "SELECT count(*) FROM users WHERE email LIKE $1",
        _DEMO_DOMAIN_PATTERN,
    )
    sessions = await conn.fetchval(
        "SELECT count(*) FROM chat_sessions s "
        "JOIN users u ON u.id = s.user_id "
        "WHERE u.email LIKE $1",
        _DEMO_DOMAIN_PATTERN,
    )
    messages = await conn.fetchval(
        "SELECT count(*) FROM chat_messages m "
        "JOIN chat_sessions s ON s.id = m.session_id "
        "JOIN users u ON u.id = s.user_id "
        "WHERE u.email LIKE $1",
        _DEMO_DOMAIN_PATTERN,
    )
    feedback = await conn.fetchval(
        "SELECT count(*) FROM message_feedback f "
        "JOIN chat_messages m ON m.id = f.message_id "
        "JOIN chat_sessions s ON s.id = m.session_id "
        "JOIN users u ON u.id = s.user_id "
        "WHERE u.email LIKE $1",
        _DEMO_DOMAIN_PATTERN,
    )
    return {
        "students": int(students),
        "enrollments": int(enrollments),
        "term_summaries": int(summaries),
        "users": int(users),
        "chat_sessions": int(sessions),
        "chat_messages": int(messages),
        "message_feedback": int(feedback),
    }


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
async def seed_database(pool: Any) -> SeedReport:
    """Write the complete demo dataset in one transaction.

    The database catalog and grade scale are read first, so generated credits
    and GPA figures use the live policy rather than the built-in defaults.
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            catalog, created, attached = await ensure_demo_catalog(conn)
            grade_scale = await load_grade_scale(conn)
            if not grade_scale:
                raise ValueError(
                    "grade_scale is empty; apply the repeatable R001 script first"
                )

            dataset = build_demo_dataset(catalog, grade_scale)
            added_prerequisites = await ensure_demo_prerequisites(conn, catalog)
            before = await _seed_counts(conn)

            await _upsert_terms(conn, dataset.terms)
            await _upsert_students(conn, dataset.students)
            await _upsert_users(conn, dataset.users)
            user_ids = {u.email: u.id for u in dataset.users}
            await _upsert_sessions(conn, dataset.chat_sessions, user_ids)
            await _upsert_messages(conn, dataset.chat_messages)
            await _upsert_feedback(conn, dataset.message_feedback)
            await _upsert_enrollments(conn, dataset.enrollments)
            await _upsert_summaries(conn, dataset.term_summaries)

            deleted = await _prune_stale(conn, dataset)
            after = await _seed_counts(conn)

    counts = {
        "students": len(dataset.students),
        "terms": len(dataset.terms),
        "enrollments": len(dataset.enrollments),
        "term_summaries": len(dataset.term_summaries),
        "users": len(dataset.users),
        "chat_sessions": len(dataset.chat_sessions),
        "chat_messages": len(dataset.chat_messages),
        "message_feedback": len(dataset.message_feedback),
    }
    return SeedReport(
        counts=counts,
        created_courses=tuple(created),
        attached_courses=tuple(attached),
        added_prerequisites=tuple(added_prerequisites),
        deleted=deleted,
        before=before,
        after=after,
    )


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.seeds.seed_demo",
        description="Write deterministic synthetic demo data to PostgreSQL.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build and print the pure dataset without touching a database.",
    )
    return parser


def _print_dataset(dataset: DemoDataset, *, dry_run: bool) -> None:
    title = "DEMO DATA (DRY RUN)" if dry_run else "DEMO DATA"
    print(f"\n=== {title} ===")
    print(f"  seed                 : {DEMO_SEED}")
    print(f"  student id range     : {DEMO_STUDENT_ID_MIN}-{DEMO_STUDENT_ID_MAX}")
    print(f"  email domain         : {DEMO_EMAIL_DOMAIN}")
    print(f"  students             : {len(dataset.students)}")
    print(f"  terms                : {len(dataset.terms)}")
    print(f"  enrollment rows      : {len(dataset.enrollments)}")
    print(f"  term summaries       : {len(dataset.term_summaries)}")
    print(f"  users                : {len(dataset.users)}")
    print(f"  chat sessions        : {len(dataset.chat_sessions)}")
    print(f"  chat messages        : {len(dataset.chat_messages)}")
    print(f"  feedback rows        : {len(dataset.message_feedback)}")
    print("  named students:")
    specs = {spec.student_id: spec for spec in DEMO_STUDENT_SPECS}
    for student in dataset.students:
        spec = specs[student.student_id]
        print(
            f"    {student.student_id}  {student.full_name:<16}  "
            f"{spec.key:<16}  {spec.edge_case}"
        )
    if dry_run:
        print(
            "  note                 : dry run used the built-in demo catalog "
            "and the standard 4.0 grade scale"
        )


def _print_report(report: SeedReport) -> None:
    print("  wrote / ensured:")
    for name, count in report.counts.items():
        print(f"    {name:<20} {count}")
    if report.created_courses:
        print(
            f"  created courses      : {len(report.created_courses)} "
            f"({', '.join(report.created_courses)})"
        )
    if report.attached_courses:
        print(
            f"  attached codes       : {len(report.attached_courses)} "
            f"({', '.join(report.attached_courses)})"
        )
    if report.added_prerequisites:
        print(
            f"  prerequisites added  : {len(report.added_prerequisites)} "
            f"({', '.join(report.added_prerequisites)})"
        )
    removed = {name: n for name, n in report.deleted.items() if n}
    if removed:
        print(f"  stale rows removed   : {removed}")
    else:
        print("  stale rows removed   : none")


async def _run(args: argparse.Namespace) -> int:
    if args.dry_run:
        _print_dataset(build_demo_dataset(), dry_run=True)
        return EXIT_OK

    assert settings.DATABASE_URL is not None
    await migrate_database(settings.DATABASE_URL)
    pool = await create_pool(settings.DATABASE_URL)
    try:
        report = await seed_database(pool)
    finally:
        await pool.close()

    _print_dataset(build_demo_dataset(), dry_run=False)
    _print_report(report)
    return EXIT_OK


def run_cli(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except ValueError as exc:
        logger.error("%s", exc)
        return EXIT_FAILURE


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(run_cli())
