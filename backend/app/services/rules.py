"""Academic standing and internship eligibility rules with cited bylaw references.

All thresholds and conditions in this module are traced directly to the
extracted Nile University governance documents in ``backend/data/extracted/``:

1. Academic Standing (Good Standing vs. Academic Probation / Warning):
   - Source: ``CS Old Bylaws.pdf`` (``backend/data/extracted/CS Old Bylaws.md``),
     Article 30 ("مادة (30): الإنذار الأكاديمي وقواعد الفصل من الدراسة"), page 16;
     cross-referenced in Article 16 (p. 11) and Article 18 (p. 12).
   - Rule: A student whose cumulative GPA drops below 2.00 is placed on academic
     probation/warning ("ينذر أكاديمياً") until their cumulative GPA reaches at
     least 2.00 ("good_standing").
   - When a student has no graded credit-bearing courses yet (``gpa is None``) or
     when no standing rule is defined for the curriculum, ``status`` is ``None``.

2. Internship Eligibility:
   - Source A: ``Guidelines for Internships V10.pdf``
     (``backend/data/extracted/Guidelines for Internships V10.md``), pages 4-6.
     Defines credit/duration/hour mappings for ``COMM401``, ``CSCI490``, ``AIS390``,
     ``AIS490``, and ``BMD490`` and the 3-phase evaluation workflow, but does NOT
     specify a global minimum credit-hour or GPA threshold.
   - Source B: ``CS Old Bylaws.pdf`` (``backend/data/extracted/CS Old Bylaws.md``),
     Course Table page 21 and Course Descriptions page 38 (``CSCI 490: Industrial /
     Research Training`` requires ``Senior Standing``), combined with Article 24
     ("مادة (24): تعريف حالة الطالب", pages 14-15) which defines Senior Standing under
     the 135-credit CS Old Bylaws as >= 106 completed credits. By contrast,
     ``prereq_eligibility.py`` (2025 CS New Bylaws, 129-credit plan) defines Senior
     Standing as >= 96 credits and ``CSC 493`` uses 87 credits.
   - Because ``Guidelines for Internships V10.pdf`` states no credit threshold and
     the Senior Standing threshold differs between the 2025 and Old CS bylaws, only
     curricula with an explicit, unambiguous rule entry in ``INTERNSHIP_RULES`` are
     evaluated numerically; all other curricula return ``eligible=None`` with reason
     code ``rule_not_determined`` (never guessing a threshold).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Optional, Sequence

STANDING_RULE_REFERENCE: str = "CS Old Bylaws, Article 30 (p. 16) & Article 18 (p. 12)"
GOOD_STANDING_MIN_GPA: Decimal = Decimal("2.00")

INTERNSHIP_GUIDELINES_REFERENCE: str = "Guidelines for Internships V10.pdf, pp. 4-6"
CS_OLD_BYLAWS_INTERNSHIP_REFERENCE: str = (
    "CS Old Bylaws, Course Table p. 21 (CSCI 490) & Article 24 (pp. 14-15)"
)
CS_OLD_BYLAWS_SENIOR_CREDITS: Decimal = Decimal("106")


@dataclass(frozen=True)
class EligibilityReason:
    """Single machine-readable and human-readable reason for eligibility status."""

    code: str
    message: str


@dataclass(frozen=True)
class StandingEvaluation:
    """Evaluated academic standing and the bylaw reference used."""

    status: Optional[str]
    rule_reference: Optional[str]
    reason_code: Optional[str] = None


@dataclass(frozen=True)
class InternshipRule:
    """Cited internship eligibility rule for a specific curriculum."""

    min_earned_credits: Decimal
    rule_reference: str
    min_gpa: Optional[Decimal] = None


@dataclass(frozen=True)
class InternshipEligibilityEvaluation:
    """Evaluated internship eligibility with reasons and cited bylaw reference."""

    eligible: Optional[bool]
    reasons: tuple[EligibilityReason, ...]
    rule_reference: Optional[str]


DEFAULT_INTERNSHIP_RULES: Mapping[str, InternshipRule] = {
    "CS-OLD": InternshipRule(
        min_earned_credits=CS_OLD_BYLAWS_SENIOR_CREDITS,
        rule_reference=CS_OLD_BYLAWS_INTERNSHIP_REFERENCE,
    ),
}


def evaluate_standing(
    gpa: Optional[Decimal],
    curriculum: Optional[str] = None,
    *,
    rule_defined: bool = True,
) -> StandingEvaluation:
    """Evaluate academic standing from cumulative GPA per Article 30 of CS Old Bylaws.

    Returns ``status=None`` when no rule is defined for the curriculum or when
    ``gpa is None`` (no graded credit-bearing courses completed yet).
    """
    _ = curriculum
    if not rule_defined:
        return StandingEvaluation(
            status=None,
            rule_reference=None,
            reason_code="rule_not_determined",
        )
    if gpa is None:
        return StandingEvaluation(
            status=None,
            rule_reference=STANDING_RULE_REFERENCE,
            reason_code="rule_not_determined",
        )
    if gpa >= GOOD_STANDING_MIN_GPA:
        return StandingEvaluation(
            status="good_standing",
            rule_reference=STANDING_RULE_REFERENCE,
        )
    return StandingEvaluation(
        status="probation",
        rule_reference=STANDING_RULE_REFERENCE,
    )


def evaluate_internship_eligibility(
    earned_credits: Decimal,
    gpa: Optional[Decimal],
    curriculum: Optional[str] = None,
    *,
    rules_by_curriculum: Optional[Mapping[str, InternshipRule]] = None,
) -> InternshipEligibilityEvaluation:
    """Evaluate internship eligibility using only cited, unambiguous rules.

    When no unambiguous rule exists for ``curriculum`` (including when
    ``Guidelines for Internships V10.pdf`` is the only source and specifies no
    credit/GPA threshold), returns ``eligible=None`` with reason code
    ``rule_not_determined``.
    """
    registry = (
        DEFAULT_INTERNSHIP_RULES if rules_by_curriculum is None else rules_by_curriculum
    )
    key = (curriculum or "").strip().upper()
    rule = registry.get(key)
    if rule is None:
        return InternshipEligibilityEvaluation(
            eligible=None,
            reasons=(
                EligibilityReason(
                    code="rule_not_determined",
                    message=(
                        "No unambiguous internship credit/GPA threshold is defined for "
                        f"curriculum {curriculum or 'unknown'!r} in the extracted "
                        "governance documents (Guidelines for Internships V10.pdf "
                        "specifies no credit threshold)."
                    ),
                ),
            ),
            rule_reference=INTERNSHIP_GUIDELINES_REFERENCE,
        )

    reasons: list[EligibilityReason] = []
    if earned_credits < rule.min_earned_credits:
        reasons.append(
            EligibilityReason(
                code="insufficient_credits",
                message=(
                    f"Requires at least {rule.min_earned_credits} earned credits "
                    f"(currently {earned_credits})."
                ),
            )
        )
    if rule.min_gpa is not None:
        if gpa is None or gpa < rule.min_gpa:
            reasons.append(
                EligibilityReason(
                    code="insufficient_gpa",
                    message=f"Requires a cumulative GPA of at least {rule.min_gpa}.",
                )
            )

    if reasons:
        return InternshipEligibilityEvaluation(
            eligible=False,
            reasons=tuple(reasons),
            rule_reference=rule.rule_reference,
        )

    return InternshipEligibilityEvaluation(
        eligible=True,
        reasons=(
            EligibilityReason(
                code="requirements_met",
                message=(
                    f"Meets minimum earned credits ({rule.min_earned_credits}) "
                    "required for internship training."
                ),
            ),
        ),
        rule_reference=rule.rule_reference,
    )


__all__: Sequence[str] = (
    "CS_OLD_BYLAWS_INTERNSHIP_REFERENCE",
    "CS_OLD_BYLAWS_SENIOR_CREDITS",
    "DEFAULT_INTERNSHIP_RULES",
    "EligibilityReason",
    "GOOD_STANDING_MIN_GPA",
    "INTERNSHIP_GUIDELINES_REFERENCE",
    "InternshipEligibilityEvaluation",
    "InternshipRule",
    "STANDING_RULE_REFERENCE",
    "StandingEvaluation",
    "evaluate_internship_eligibility",
    "evaluate_standing",
)
