"""Backward-compatible dashboard repository exports (see ``student_records_repository``)."""

from __future__ import annotations

from app.db.student_records_repository import (
    DashboardEnrollmentRow,
    DashboardTermRecord,
    PostgresStudentRecordsRepository,
    StudentDashboardSnapshot,
    StudentRecordsRepository,
)

# Backwards-compatible alias for callers importing DashboardRepository directly.
DashboardRepository = PostgresStudentRecordsRepository

__all__ = (
    "DashboardEnrollmentRow",
    "DashboardRepository",
    "DashboardTermRecord",
    "PostgresStudentRecordsRepository",
    "StudentDashboardSnapshot",
    "StudentRecordsRepository",
)
