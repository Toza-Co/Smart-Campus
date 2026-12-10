"""Database repository for student academic dashboard queries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

import asyncpg

from app.db.credit_rules import in_progress_credit_sql


@dataclass(frozen=True)
class StudentDashboardRecord:
    """Aggregated student profile and GPA/credit figures from database views."""

    curriculum: Optional[str]
    current_term: Optional[str]
    gpa: Optional[Decimal]
    earned_credits: Decimal
    in_progress_credits: Decimal
    data_as_of: datetime


class DashboardRepository:
    """Read-only queries against ``students``, ``enrollments``, and ``v_term_gpa``."""

    def __init__(self, db: Any) -> None:
        self._db = db

    async def get_student_dashboard_record(
        self, student_id: str
    ) -> Optional[StudentDashboardRecord]:
        """Fetch student metadata, latest cumulative GPA/credits, and in-progress credits.

        Uses ``v_term_gpa`` for cumulative GPA and earned credits (which applies
        the project's grade scale, repeat policy, transfer credits, and 0-credit
        lab/tutorial rules) and sums in-progress credits from ``enrollments``
        with the shared rule in ``app.db.credit_rules`` (ungraded and
        ``credits > 0``), the same rule the transcript endpoint uses.
        """
        numeric_id = int(student_id)
        row: Optional[asyncpg.Record] = await self._db.fetchrow(
            """
            SELECT
                COALESCE(s.curriculum, s.program) AS curriculum,
                s.created_at AS data_as_of,
                g.term_id AS current_term,
                g.cum_gpa AS gpa,
                COALESCE(g.cum_earned, 0::numeric) AS earned_credits,
                COALESCE(ip.in_progress_credits, 0::numeric) AS in_progress_credits
            FROM students s
            LEFT JOIN LATERAL (
                SELECT vt.term_id, vt.cum_gpa, vt.cum_earned
                FROM v_term_gpa vt
                JOIN terms tm ON tm.term_id = vt.term_id
                WHERE vt.student_id = s.student_id
                ORDER BY tm.term_order DESC
                LIMIT 1
            ) g ON TRUE
            LEFT JOIN LATERAL (
                SELECT COALESCE(SUM(e.credits), 0::numeric) AS in_progress_credits
                FROM enrollments e
                WHERE e.student_id = s.student_id
                  AND {in_progress}
            ) ip ON TRUE
            WHERE s.student_id = $1
            """.format(in_progress=in_progress_credit_sql("e")),
            numeric_id,
        )
        if row is None:
            return None

        return StudentDashboardRecord(
            curriculum=row["curriculum"],
            current_term=row["current_term"],
            gpa=row["gpa"],
            earned_credits=Decimal(row["earned_credits"]),
            in_progress_credits=Decimal(row["in_progress_credits"]),
            data_as_of=row["data_as_of"],
        )
