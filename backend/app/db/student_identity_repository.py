"""Read-only lookup used by the demo student-ID login (Task 7.15)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class StudentIdentityRecord:
    """Non-identifying profile fields returned on a successful demo login."""

    curriculum: Optional[str]
    department: Optional[str]


class StudentIdentityRepository:
    """Checks that a student exists in ``students``."""

    def __init__(self, db: Any) -> None:
        self._db = db

    async def get_student(self, student_id: str) -> Optional[StudentIdentityRecord]:
        """Return the student's profile, or ``None`` if the ID is not in ``students``.

        ``student_id`` is the validated 9-digit text form; it is converted to the
        ``BIGINT`` key only here (9 digits, so leading zeros are unambiguous).
        """
        row = await self._db.fetchrow(
            """
            SELECT COALESCE(curriculum, program) AS curriculum, department
            FROM students
            WHERE student_id = $1
            """,
            int(student_id),
        )
        if row is None:
            return None
        return StudentIdentityRecord(
            curriculum=row["curriculum"], department=row["department"]
        )
