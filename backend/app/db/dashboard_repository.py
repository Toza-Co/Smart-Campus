"""Database repository for student academic dashboard queries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

import asyncpg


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

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def get_student_dashboard_record(
        self, student_id: str
    ) -> Optional[StudentDashboardRecord]:
        """Fetch student metadata, latest cumulative GPA/credits, and in-progress credits.

        Uses ``v_term_gpa`` for cumulative GPA and earned credits (which applies
        the project's grade scale, repeat policy, transfer credits, and 0-credit
        lab/tutorial rules) and sums credit-bearing in-progress rows from
        ``enrollments``.
        """
        numeric_id = int(student_id)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT
                    COALESCE(s.curriculum, s.program) AS curriculum,
                    s.created_at AS data_as_of,
                    g.term_id AS current_term,
                    g.cum_gpa AS gpa,
                    COALESCE(g.cum_earned, 0:: numeric) AS earned_credits,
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
                      AND e.is_in_progress = TRUE
                      AND e.sub_type IN ('LECT', 'PRAC', 'PROJ')
                      AND e.credits > 0
                ) ip ON TRUE
                WHERE s.student_id = $1
                """,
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
