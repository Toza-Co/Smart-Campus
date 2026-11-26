"""Service layer for the student academic dashboard (Task 7.3 Part A1)."""

from __future__ import annotations

from typing import Mapping, Optional

import asyncpg

from app.core.errors import AppError
from app.db.dashboard_repository import DashboardRepository
from app.schemas.dashboard import (
    DashboardResponse,
    InternshipEligibilitySchema,
    InternshipReasonSchema,
    StandingSchema,
)
from app.services.rules import (
    InternshipRule,
    evaluate_internship_eligibility,
    evaluate_standing,
)


class StudentNotFoundError(AppError):
    """Raised when the authenticated student ID has no record in ``students``."""

    status_code = 404
    code = "student_not_found"
    message = "Student record not found."


class DashboardService:
    """Computes the student's academic dashboard from repository data and rules."""

    def __init__(
        self,
        repository: DashboardRepository,
        *,
        internship_rules: Optional[Mapping[str, InternshipRule]] = None,
        standing_rule_defined: bool = True,
    ) -> None:
        self._repo = repository
        self._internship_rules = internship_rules
        self._standing_rule_defined = standing_rule_defined

    async def get_dashboard(self, student_id: str) -> DashboardResponse:
        """Build the ``DashboardResponse`` for ``student_id``."""
        record = await self._repo.get_student_dashboard_record(student_id)
        if record is None:
            raise StudentNotFoundError()

        standing_eval = evaluate_standing(
            record.gpa,
            record.curriculum,
            rule_defined=self._standing_rule_defined,
        )
        internship_eval = evaluate_internship_eligibility(
            record.earned_credits,
            record.gpa,
            record.curriculum,
            rules_by_curriculum=self._internship_rules,
        )

        gpa_float: Optional[float] = (
            round(float(record.gpa), 2) if record.gpa is not None else None
        )

        return DashboardResponse(
            curriculum=record.curriculum,
            current_term=record.current_term,
            gpa=gpa_float,
            earned_credits=round(float(record.earned_credits), 2),
            in_progress_credits=round(float(record.in_progress_credits), 2),
            standing=StandingSchema(
                status=standing_eval.status,
                rule_reference=standing_eval.rule_reference,
            ),
            internship_eligibility=InternshipEligibilitySchema(
                eligible=internship_eval.eligible,
                reasons=[
                    InternshipReasonSchema(code=r.code, message=r.message)
                    for r in internship_eval.reasons
                ],
                rule_reference=internship_eval.rule_reference,
            ),
            data_as_of=record.data_as_of,
        )


def build_dashboard_service(pool: asyncpg.Pool) -> DashboardService:
    """Construct the default ``DashboardService`` backed by ``pool``."""
    return DashboardService(DashboardRepository(pool))
