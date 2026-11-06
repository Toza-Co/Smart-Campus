"""Apply the database migrations: ``python -m app.db.migrate``.

Runs ``store.migrate_database``: every file in ``scripts/migrations`` that has not
been applied yet (once each, in order), then every file in ``scripts/repeatable``
(grade seed and views). It uses a plain connection, so it also works on a brand new
database that does not have the pgvector extension yet. Safe to run on every start
and from several containers at once. The ``migrate`` service in docker-compose.yml
runs this before the backend starts, and the ingestion CLIs call the same function,
so running it again is harmless.

Exit codes:
    0  database is up to date
    1  a migration failed, was edited after being applied, or the database
       could not be reached
"""

from __future__ import annotations

import asyncio
import logging
import sys

import asyncpg

from app.core.config import settings
from app.ingestion.store import MigrationError, migrate_database

logger = logging.getLogger("smartcampus.migrate")

EXIT_OK = 0
EXIT_FAILURE = 1


async def _run() -> int:
    assert settings.DATABASE_URL is not None
    try:
        applied = await migrate_database(settings.DATABASE_URL)
    except MigrationError as exc:
        logger.error("migration failed: %s", exc)
        return EXIT_FAILURE
    except (
        OSError,
        RuntimeError,
        asyncpg.PostgresError,
        asyncpg.InterfaceError,
    ) as exc:
        logger.error("cannot migrate the database: %s", exc)
        return EXIT_FAILURE
    if applied:
        logger.info("applied %d migration(s): %s", len(applied), ", ".join(applied))
    else:
        logger.info("database already up to date")
    return EXIT_OK


def main() -> int:
    logging.basicConfig(level=settings.LOG_LEVEL, format="%(message)s")
    return asyncio.run(_run())


if __name__ == "__main__":
    sys.exit(main())
