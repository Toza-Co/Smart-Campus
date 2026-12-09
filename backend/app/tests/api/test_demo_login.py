"""Task 7.15: temporary demo student-ID login (identification only).

Uses a fake database connection and settings overrides; no real database.
All IDs are synthetic.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps.identity import mask_student_id
from app.core.config import get_settings, settings
from app.db.session import get_db
from app.main import create_app

LOGIN = "/api/v1/auth/demo-login"
DASHBOARD = "/api/v1/students/me/dashboard"

# Synthetic students keyed by the BIGINT the repository must query with.
_STUDENTS = {
    202100123: {"curriculum": "CS-2021", "department": "CS"},
    101: {"curriculum": "AI-2022", "department": "AI"},  # stored for "000000101"
}


class _FakeConn:
    def __init__(self) -> None:
        self.args: list[Any] = []

    async def fetchrow(self, query: str, *args: Any) -> Any:
        self.args.append(args)
        return _STUDENTS.get(args[0])


def _make_app(conn: _FakeConn, *, auth_mode: str = "dev"):
    app = create_app()
    test_settings = settings.model_copy(update={"AUTH_MODE": auth_mode})
    app.dependency_overrides[get_db] = lambda: conn
    app.dependency_overrides[get_settings] = lambda: test_settings
    return app


async def _post(app: Any, body: dict[str, Any]) -> Any:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(LOGIN, json=body)


@pytest.mark.asyncio
async def test_valid_id_returns_profile_without_echoing_id() -> None:
    conn = _FakeConn()
    res = await _post(_make_app(conn), {"student_id": "202100123"})

    assert res.status_code == 200
    assert res.json() == {"demo_mode": True, "curriculum": "CS-2021", "department": "CS"}
    assert "202100123" not in res.text
    assert conn.args == [(202100123,)]  # converted to int only in the repository


@pytest.mark.asyncio
async def test_id_with_leading_zeros_works() -> None:
    conn = _FakeConn()
    res = await _post(_make_app(conn), {"student_id": "000000101"})

    assert res.status_code == 200
    assert res.json() == {"demo_mode": True, "curriculum": "AI-2022", "department": "AI"}
    assert conn.args == [(101,)]


@pytest.mark.asyncio
async def test_malformed_and_unknown_ids_get_identical_401() -> None:
    conn = _FakeConn()
    app = _make_app(conn)
    bodies = []
    for student_id in ("12345", "12345678a", "", "   ", "1234567890", "999999999"):
        res = await _post(app, {"student_id": student_id})
        assert res.status_code == 401, student_id
        bodies.append(res.json())

    assert all(body == bodies[0] for body in bodies)
    assert bodies[0] == {
        "error": {"code": "unauthenticated", "message": "Unknown or invalid student ID."}
    }
    # Only the well-formed unknown ID reached the database.
    assert conn.args == [(999999999,)]


@pytest.mark.asyncio
async def test_missing_field_is_a_normal_validation_error() -> None:
    res = await _post(_make_app(_FakeConn()), {})
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "validation_error"


@pytest.mark.asyncio
async def test_auth_mode_none_returns_404_feature_disabled_without_db_access() -> None:
    conn = _FakeConn()
    res = await _post(_make_app(conn, auth_mode="none"), {"student_id": "202100123"})

    assert res.status_code == 404
    assert res.json() == {"error": {"code": "feature_disabled", "message": "Demo login is disabled."}}
    assert conn.args == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path,method", [(LOGIN, "POST"), (DASHBOARD, "GET")])
async def test_cors_preflight_allows_x_student_id(path: str, method: str) -> None:
    origin = settings.ALLOWED_ORIGINS[0]
    async with AsyncClient(
        transport=ASGITransport(app=_make_app(_FakeConn())), base_url="http://test"
    ) as client:
        res = await client.options(
            path,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "x-student-id",
            },
        )

    assert res.status_code == 200
    assert res.headers["access-control-allow-origin"] == origin
    allowed = [h.strip().lower() for h in res.headers["access-control-allow-headers"].split(",")]
    assert "x-student-id" in allowed


@pytest.mark.asyncio
async def test_logs_never_contain_full_student_id(caplog: pytest.LogCaptureFixture) -> None:
    app = _make_app(_FakeConn())
    ids = {"success": "202100123", "unknown": "999999999", "malformed": "98765432x"}
    with caplog.at_level(logging.DEBUG):
        for student_id in ids.values():
            await _post(app, {"student_id": student_id})

    text = caplog.text
    for student_id in ids.values():
        assert student_id not in text
    assert "demo login ok: student=******123" in text
    assert "reason=unknown student=******999" in text
    assert "reason=malformed student=******32x" in text


def test_mask_student_id_keeps_only_last_three() -> None:
    assert mask_student_id("000000101") == "******101"
    assert mask_student_id("  202100123 ") == "******123"
    assert mask_student_id("12") == "***"
    assert mask_student_id("") == "***"
    assert mask_student_id(None) == "***"
