"""API tests for the advising router.

The router is a thin mapping layer: it checks that the student exists, calls the
service, and converts domain objects to JSON or errors to the unified envelope.
The services themselves are covered by ``tests/test_degree_audit.py`` and
``tests/test_student_views.py``, so these tests replace them with small stubs
and use a recording fake connection for the existence check.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps.identity import require_admin
from app.api.v1 import advising
from app.db.session import get_db
from app.main import create_app
from app.services.degree_audit import (
    CourseUse,
    DegreeAudit,
    RequirementResult,
)
from app.services.prereq_eligibility import Eligibility, UnknownCourseError


class FakeConnection:
    """Only the student-existence query reaches the connection."""

    def __init__(self, *, student_exists: bool = True) -> None:
        self.student_exists = student_exists
        self.queries: list[str] = []

    async def fetchval(self, query: str, *args: Any) -> int | None:
        self.queries.append(query)
        assert "FROM students" in query
        return 1 if self.student_exists else None


def _client(conn: FakeConnection, *, as_admin: bool = False) -> TestClient:
    application: FastAPI = create_app()
    if as_admin:
        # The degree-audit route is admin-only (Task 7.11); these tests cover
        # its behaviour for an admin. Rejection is tested below and in
        # test_degree_audit_me.py with the real dependency.
        application.dependency_overrides[require_admin] = lambda: None

    async def _get_db() -> AsyncIterator[FakeConnection]:
        yield conn

    application.dependency_overrides[get_db] = _get_db
    return TestClient(application)


def test_eligibility_returns_the_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConnection()
    calls: list[tuple[Any, str, int]] = []

    async def fake_check(pool: Any, course: str, student_id: int) -> Eligibility:
        calls.append((pool, course, student_id))
        return Eligibility(eligible=True)

    monkeypatch.setattr(advising, "check_eligibility", fake_check)
    response = _client(conn).get(
        "/api/v1/advising/students/1/eligibility", params={"course": "CSC 201"}
    )

    assert response.status_code == 200
    assert response.json() == {
        "student_id": 1,
        "course": "CSC 201",
        "eligible": True,
        "needs_review": False,
        "unmet_groups": [],
        "unmet_conditions": [],
        "review_conditions": [],
    }
    assert calls == [(conn, "CSC 201", 1)]


def test_eligibility_reports_manual_review_conditions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection()

    async def fake_check(pool: Any, course: str, student_id: int) -> Eligibility:
        return Eligibility(
            eligible=False,
            unmet_groups=(2,),
            unmet_conditions=("min_credits",),
            review_conditions=("Instructor permission",),
        )

    monkeypatch.setattr(advising, "check_eligibility", fake_check)
    response = _client(conn).get(
        "/api/v1/advising/students/1/eligibility", params={"course": "CSC 493"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["eligible"] is False
    assert body["needs_review"] is True
    assert body["unmet_groups"] == [2]
    assert body["unmet_conditions"] == ["min_credits"]
    assert body["review_conditions"] == ["Instructor permission"]


def test_eligibility_unknown_course_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConnection()

    async def fake_check(pool: Any, course: str, student_id: int) -> Eligibility:
        raise UnknownCourseError(course)

    monkeypatch.setattr(advising, "check_eligibility", fake_check)
    response = _client(conn).get(
        "/api/v1/advising/students/1/eligibility", params={"course": "NOPE 999"}
    )

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "not_found",
            "message": "course code 'NOPE 999' is not in the catalog",
        }
    }


def test_eligibility_unknown_student_is_404_and_skips_the_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection(student_exists=False)
    called = False

    async def fake_check(pool: Any, course: str, student_id: int) -> Eligibility:
        nonlocal called
        called = True
        return Eligibility(eligible=True)

    monkeypatch.setattr(advising, "check_eligibility", fake_check)
    response = _client(conn).get(
        "/api/v1/advising/students/99/eligibility", params={"course": "CSC 101"}
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert "student 99" in response.json()["error"]["message"]
    assert called is False


def test_eligibility_requires_a_course_parameter() -> None:
    response = _client(FakeConnection()).get("/api/v1/advising/students/1/eligibility")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def _audit() -> DegreeAudit:
    result = RequirementResult(
        requirement_id=10,
        name="Core",
        rule_type="all_of",
        status="partial",
        required_credits=Decimal(6),
        earned_credits=Decimal(3),
        missing_credits=Decimal(3),
        used_courses=[
            CourseUse(
                course_id=1,
                code="CSC 101",
                grade="A",
                credits=Decimal(3),
            )
        ],
        missing_courses=["CSC 102"],
    )
    return DegreeAudit(
        student_id=1,
        program_code="CS",
        track="general",
        catalog_year="2025-2026",
        total_required=Decimal(6),
        total_earned=Decimal(3),
        status="partial",
        requirements=[result],
    )


def test_degree_audit_returns_the_evaluation(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConnection()
    calls: list[tuple[str, str | None, str | None]] = []

    async def fake_load(
        pool: Any,
        student_id: int,
        program_code: str,
        *,
        track: str | None = None,
        catalog_year: str | None = None,
    ) -> DegreeAudit:
        calls.append((program_code, track, catalog_year))
        return _audit()

    monkeypatch.setattr(advising, "load_audit", fake_load)
    response = _client(conn, as_admin=True).get(
        "/api/v1/advising/students/1/degree-audit",
        params={"program": "CS", "track": "general", "catalog_year": "2025-2026"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["student_id"] == 1
    assert body["program_code"] == "CS"
    assert body["status"] == "partial"
    assert body["total_required"] == 6
    assert body["total_earned"] == 3
    requirement = body["requirements"][0]
    assert requirement["name"] == "Core"
    assert requirement["missing_courses"] == ["CSC 102"]
    assert requirement["used_courses"] == [
        {"course_id": 1, "code": "CSC 101", "grade": "A", "credits": 3}
    ]
    assert calls == [("CS", "general", "2025-2026")]


def test_degree_audit_unknown_program_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConnection()

    async def fake_load(pool: Any, student_id: int, program_code: str, **_: Any):
        return None

    monkeypatch.setattr(advising, "load_audit", fake_load)
    response = _client(conn, as_admin=True).get(
        "/api/v1/advising/students/1/degree-audit", params={"program": "NOPE"}
    )

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "not_found",
            "message": "no degree plan found for program 'NOPE'",
        }
    }


def test_degree_audit_unknown_student_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConnection(student_exists=False)
    called = False

    async def fake_load(pool: Any, student_id: int, program_code: str, **_: Any):
        nonlocal called
        called = True
        return _audit()

    monkeypatch.setattr(advising, "load_audit", fake_load)
    response = _client(conn, as_admin=True).get(
        "/api/v1/advising/students/99/degree-audit", params={"program": "CS"}
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert called is False


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Student-Id": "990000049"}, {"X-Student-Id": "990000050"}],
    ids=["anonymous", "student-self", "student-other"],
)
def test_degree_audit_rejects_non_admin_callers(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    """A student (or anyone without an admin identity) is rejected for any id."""
    conn = FakeConnection()
    called: list[int] = []

    async def fake_load(pool: Any, student_id: int, *_: Any, **__: Any) -> None:
        called.append(student_id)

    monkeypatch.setattr(advising, "load_audit", fake_load)
    response = _client(conn).get(
        "/api/v1/advising/students/990000049/degree-audit",
        params={"program": "CS"},
        headers=headers,
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    assert called == []
    assert conn.queries == []  # rejected before any student lookup
