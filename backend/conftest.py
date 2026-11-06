"""Root pytest configuration: protect real data from the database tests.

Some tests TRUNCATE tables (``campus_knowledge``, and ``grade_scale``, ``courses`` and
``programs`` with CASCADE, which also empties enrollments and students). They are the
tests that use the ``store`` or ``pool`` fixtures. They only run against a database
whose name ends in ``_test``. Every other test is unaffected.

Point them at a separate database with ``TEST_DATABASE_URL`` (same format as
``DATABASE_URL``, so it starts with ``postgresql+asyncpg://``)::

    docker compose exec postgres createdb -U campus_admin smartcampus_test
    docker compose exec \\
        -e TEST_DATABASE_URL=postgresql+asyncpg://campus_admin:campus_secret_2026@postgres:5432/smartcampus_test \\
        backend pytest

When ``TEST_DATABASE_URL`` is set it replaces ``DATABASE_URL`` for the whole test run.
Without it the tests use ``DATABASE_URL`` from the environment and are skipped unless
that database name ends in ``_test``.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

import pytest

# Must happen before app.core.config is imported (it reads the environment once).
_test_url = os.environ.get("TEST_DATABASE_URL")
if _test_url:
    os.environ["DATABASE_URL"] = _test_url

DESTRUCTIVE_FIXTURES = {"store", "pool"}


def _database_name() -> str | None:
    try:
        from app.core.config import settings

        url = settings.DATABASE_URL or ""
    except Exception:  # settings could not load: treat the database as unknown
        return None
    name = urlparse(url).path.lstrip("/")
    return name or None


def _is_test_database() -> bool:
    name = _database_name()
    return bool(name) and name.endswith("_test")


def pytest_report_header(config: pytest.Config) -> str:
    name = _database_name()
    if _is_test_database():
        return f"database tests: ENABLED on '{name}'"
    return (
        f"database tests: SKIPPED, database '{name}' does not end in '_test' "
        "(set TEST_DATABASE_URL to a *_test database)"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _is_test_database():
        return
    skip = pytest.mark.skip(
        reason="destructive database test: needs a database whose name ends in '_test' "
        "(set TEST_DATABASE_URL)"
    )
    for item in items:
        if DESTRUCTIVE_FIXTURES & set(getattr(item, "fixturenames", ())):
            item.add_marker(skip)
