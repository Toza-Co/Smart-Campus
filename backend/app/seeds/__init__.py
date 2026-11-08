"""Deterministic synthetic demo data for local development and tests.

The generator in :mod:`app.seeds.demo_data` is pure and database-free. The
idempotent loader in :mod:`app.seeds.seed_demo` writes that dataset to
PostgreSQL::

    python -m app.seeds.seed_demo --dry-run
    python -m app.seeds.seed_demo
"""

from app.seeds.demo_data import (
    DEMO_EMAIL_DOMAIN,
    DEMO_SEED,
    DEMO_STUDENT_ID_MAX,
    DEMO_STUDENT_ID_MIN,
    DemoDataset,
    build_demo_dataset,
    demo_catalog,
    demo_email,
)

__all__ = [
    "DEMO_EMAIL_DOMAIN",
    "DEMO_SEED",
    "DEMO_STUDENT_ID_MAX",
    "DEMO_STUDENT_ID_MIN",
    "DemoDataset",
    "build_demo_dataset",
    "demo_catalog",
    "demo_email",
]
