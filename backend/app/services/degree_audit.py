"""Degree-audit evaluation over the requirement tree.

OVERVIEW
--------
``degree_requirements`` stores a plan as a tree.  Each node has a ``rule_type``:

    all_of          every listed course is required
    choose_credits  pick courses until ``min_credits`` is reached
    choose_n        pick ``choose_n`` courses
    any_course      pick any course matching a subject/level pattern

A ``choose_credits`` node can have child pools (for example ``Select 15`` with a
6-credit and a 9-credit child).  The loader copies the children's courses onto
the parent as well, so this module evaluates the children and ignores the
parent's duplicated course list.

COURSE IDENTITY AND PATTERNS
----------------------------
Everything joins on ``courses.course_id``.  A course matched through one of its
codes therefore satisfies a requirement written with another spelling, and a
pattern such as ``CSC 3xx`` matches both CSC and CSCI spellings.  Pattern
prefixes are identity prefixes, not raw spellings (``CSCI`` -> ``CSC``).

CONSUMPTION
-----------
A completed course is counted by at most one requirement.  Requirements are
evaluated in plan order (``requirement_id``), and the audit reports completed
courses that no requirement used.  A course that a requirement needs but that an
earlier requirement already consumed is still treated as completed for that
requirement, and a note records the earlier use.

PLACEMENT-GATED COURSES
-----------------------
A requirement course marked ``placement_gated`` (typically a zero-credit English
or maths placement course) cannot be proven complete from a transcript alone.
When it is missing the requirement is ``review`` instead of ``unmet`` so an
adviser can confirm placement, transfer or a waiver.

FUNCTION GUIDE
--------------
Pure evaluation
    evaluate_audit        evaluate a whole plan for one student
    evaluate_requirement  evaluate one node of the tree

Database loaders (asyncpg)
    load_plan             plan row plus its requirement tree
    load_completed_courses completed courses with identities and credit totals
    load_audit            load and evaluate in one call
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.services.course_codes import (
    course_identity,
    identity_prefix,
    parse_course_code,
)

ZERO = Decimal(0)


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RequirementPattern:
    """A subject/level pattern, stored with an identity subject prefix."""

    subject_prefix: str
    min_level: int | None = None
    max_level: int | None = None


@dataclass(frozen=True)
class RequirementCourse:
    course_id: int
    code: str
    title: str
    credits: Decimal
    is_stub: bool = False
    placement_gated: bool = False


@dataclass
class Requirement:
    requirement_id: int
    name: str
    rule_type: str
    category: str
    min_credits: Decimal
    max_credits: Decimal | None = None
    choose_n: int | None = None
    note: str | None = None
    parent_id: int | None = None
    courses: list[RequirementCourse] = field(default_factory=list)
    patterns: list[RequirementPattern] = field(default_factory=list)
    children: list["Requirement"] = field(default_factory=list)


@dataclass(frozen=True)
class CompletedCourse:
    course_id: int
    code: str
    grade: str | None
    credits: Decimal
    is_stub: bool = False
    identities: tuple[str, ...] = ()


@dataclass(frozen=True)
class CourseUse:
    course_id: int
    code: str
    grade: str | None
    credits: Decimal


@dataclass
class RequirementResult:
    requirement_id: int
    name: str
    rule_type: str
    status: str  # satisfied | partial | unmet | review
    required_credits: Decimal
    earned_credits: Decimal
    missing_credits: Decimal = ZERO
    category: str = ""
    used_courses: list[CourseUse] = field(default_factory=list)
    missing_courses: list[str] = field(default_factory=list)
    review_courses: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    children: list["RequirementResult"] = field(default_factory=list)

    @property
    def satisfied(self) -> bool:
        return self.status == "satisfied"


@dataclass
class DegreeAudit:
    student_id: int
    program_code: str
    track: str
    catalog_year: str
    total_required: Decimal
    total_earned: Decimal
    status: str
    requirements: list[RequirementResult] = field(default_factory=list)
    unused_courses: list[CompletedCourse] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Pure evaluation
# --------------------------------------------------------------------------- #
def _patterns_match(course: CompletedCourse, pattern: RequirementPattern) -> bool:
    wanted = identity_prefix(pattern.subject_prefix)
    for identity in course.identities or (course_identity(course.code),):
        parsed = parse_course_code(identity)
        if parsed is None:
            continue
        if identity_prefix(parsed.prefix) != wanted:
            continue
        level = int(parsed.number)
        if pattern.min_level is not None and level < pattern.min_level:
            continue
        if pattern.max_level is not None and level > pattern.max_level:
            continue
        return True
    return False


def _course_allowed(course: CompletedCourse, req: Requirement) -> bool:
    if not req.courses and not req.patterns:
        return True  # a free-elective pool with no explicit list
    if any(c.course_id == course.course_id for c in req.courses):
        return True
    return any(_patterns_match(course, p) for p in req.patterns)


def _use(course: CompletedCourse) -> CourseUse:
    return CourseUse(
        course_id=course.course_id,
        code=course.code,
        grade=course.grade,
        credits=course.credits,
    )


def _status_for(earned: Decimal, required: Decimal, *, review: bool) -> str:
    if review:
        return "review"
    if required <= ZERO:
        return "satisfied"
    if earned >= required:
        return "satisfied"
    return "partial" if earned > ZERO else "unmet"


def _evaluate_all_of(
    req: Requirement,
    completed: dict[int, CompletedCourse],
    used: dict[int, int],
    warnings: list[str],
) -> RequirementResult:
    uses: list[CourseUse] = []
    missing: list[str] = []
    review: list[str] = []
    notes: list[str] = []
    earned = ZERO

    for listed in req.courses:
        course = completed.get(listed.course_id)
        if course is not None:
            earned += course.credits
            if listed.course_id in used:
                notes.append(
                    f"{listed.code} was already counted by requirement "
                    f"{used[listed.course_id]}"
                )
            else:
                used[listed.course_id] = req.requirement_id
                uses.append(_use(course))
            if course.is_stub:
                warnings.append(
                    f"{course.code} is a stub course; its title and credits are "
                    "placeholders, not catalog data"
                )
        elif listed.placement_gated:
            review.append(listed.code)
        else:
            missing.append(listed.code)

    if not req.courses:
        missing.append("(no courses listed)")

    required = req.min_credits
    if review:
        status = "review"
    elif missing:
        status = "unmet"
    elif earned >= required:
        status = "satisfied"
    else:
        status = "partial"

    return RequirementResult(
        requirement_id=req.requirement_id,
        name=req.name,
        rule_type=req.rule_type,
        status=status,
        required_credits=required,
        earned_credits=earned,
        missing_credits=max(required - earned, ZERO),
        category=req.category,
        used_courses=uses,
        missing_courses=missing,
        review_courses=review,
        notes=notes,
    )


def _evaluate_choice(
    req: Requirement,
    completed: dict[int, CompletedCourse],
    used: dict[int, int],
    warnings: list[str],
) -> RequirementResult:
    candidates = [
        c
        for c in completed.values()
        if c.course_id not in used and _course_allowed(c, req)
    ]
    candidates.sort(key=lambda c: (c.code, c.course_id))

    selected: list[CompletedCourse] = []
    earned = ZERO
    for course in candidates:
        if req.rule_type == "choose_n":
            if req.choose_n is not None and len(selected) >= req.choose_n:
                break
        elif req.max_credits is not None and earned >= req.max_credits:
            break
        selected.append(course)
        earned += course.credits
        if req.rule_type != "choose_n" and earned >= req.min_credits:
            break

    for course in selected:
        used[course.course_id] = req.requirement_id
        if course.is_stub:
            warnings.append(
                f"{course.code} is a stub course; its title and credits are "
                "placeholders, not catalog data"
            )

    if req.rule_type == "choose_n":
        need = req.choose_n or 0
        status = (
            "satisfied"
            if len(selected) >= need
            else ("partial" if selected else "unmet")
        )
        missing_credits = ZERO
    else:
        status = _status_for(earned, req.min_credits, review=False)
        missing_credits = max(req.min_credits - earned, ZERO)

    return RequirementResult(
        requirement_id=req.requirement_id,
        name=req.name,
        rule_type=req.rule_type,
        status=status,
        required_credits=req.min_credits,
        earned_credits=earned,
        missing_credits=missing_credits,
        category=req.category,
        used_courses=[_use(c) for c in selected],
    )


def evaluate_requirement(
    req: Requirement,
    completed: dict[int, CompletedCourse],
    used: dict[int, int],
    warnings: list[str],
) -> RequirementResult:
    """Evaluate one requirement node, consuming courses through ``used``."""
    if req.children:
        children = [
            evaluate_requirement(child, completed, used, warnings)
            for child in req.children
        ]
        uses = [course for child in children for course in child.used_courses]
        earned = sum((child.earned_credits for child in children), ZERO)
        review = any(child.status == "review" for child in children)
        if review:
            status = "review"
        elif all(child.satisfied for child in children) and earned >= req.min_credits:
            status = "satisfied"
        elif earned > ZERO:
            status = "partial"
        else:
            status = "unmet"
        return RequirementResult(
            requirement_id=req.requirement_id,
            name=req.name,
            rule_type=req.rule_type,
            status=status,
            required_credits=req.min_credits,
            earned_credits=earned,
            missing_credits=max(req.min_credits - earned, ZERO),
            category=req.category,
            used_courses=uses,
            notes=[
                "parent pool is evaluated through its child pools; its own course "
                "list is the union of the children and is not counted twice"
            ],
            children=children,
        )

    if req.rule_type == "all_of":
        return _evaluate_all_of(req, completed, used, warnings)
    return _evaluate_choice(req, completed, used, warnings)


def evaluate_audit(
    requirements: list[Requirement],
    completed: list[CompletedCourse],
    *,
    student_id: int,
    program_code: str,
    track: str,
    catalog_year: str,
    total_required: Decimal | None = None,
) -> DegreeAudit:
    """Evaluate a plan tree and return progress, unused courses and warnings."""
    by_id = {course.course_id: course for course in completed}
    used: dict[int, int] = {}
    warnings: list[str] = []
    results = [evaluate_requirement(req, by_id, used, warnings) for req in requirements]

    total_earned = sum((by_id[cid].credits for cid in used if cid in by_id), ZERO)
    required = (
        total_required
        if total_required is not None
        else sum((req.min_credits for req in requirements), ZERO)
    )
    if any(r.status == "review" for r in results):
        status = "review"
    elif all(r.satisfied for r in results) and total_earned >= required:
        status = "satisfied"
    elif total_earned > ZERO:
        status = "partial"
    else:
        status = "unmet"

    unused = [c for c in completed if c.course_id not in used]
    unused.sort(key=lambda c: (c.code, c.course_id))

    # Report catalog gaps that affect evaluation, not only the ones consumed.
    stub_codes = {c.code for c in completed if c.is_stub}
    if stub_codes:
        warnings.append(
            "completed courses with stub catalog data: " + ", ".join(sorted(stub_codes))
        )

    return DegreeAudit(
        student_id=student_id,
        program_code=program_code,
        track=track,
        catalog_year=catalog_year,
        total_required=required,
        total_earned=total_earned,
        status=status,
        requirements=results,
        unused_courses=unused,
        warnings=sorted(set(warnings)),
    )


# --------------------------------------------------------------------------- #
# asyncpg loaders
# --------------------------------------------------------------------------- #
async def load_plan(
    pool: Any,
    program_code: str,
    *,
    track: str | None = None,
    catalog_year: str | None = None,
) -> tuple[dict[str, Any], list[Requirement]] | None:
    """Load one plan and its requirement tree.

    Without ``track``/``catalog_year`` the newest plan of the program wins.
    Returns ``None`` when the program or plan does not exist.
    """
    plan = await pool.fetchrow(
        """
        SELECT p.program_id, p.code AS program_code, p.name AS program_name,
               dp.plan_id, dp.track, dp.catalog_year, dp.total_credits
        FROM programs p
        JOIN degree_plans dp ON dp.program_id = p.program_id
        WHERE p.code = $1
          AND ($2::text IS NULL OR dp.track = $2)
          AND ($3::text IS NULL OR dp.catalog_year = $3)
        ORDER BY dp.catalog_year DESC, dp.track, dp.plan_id DESC
        LIMIT 1
        """,
        program_code,
        track,
        catalog_year,
    )
    if plan is None:
        return None

    rows = await pool.fetch(
        """
        SELECT requirement_id, parent_requirement_id, name, category, rule_type,
               min_credits, max_credits, choose_n, note
        FROM degree_requirements
        WHERE plan_id = $1
        ORDER BY requirement_id
        """,
        plan["plan_id"],
    )
    courses = await pool.fetch(
        """
        SELECT drc.requirement_id, drc.placement_gated,
               c.course_id, c.canonical_code, c.title, c.default_credits,
               c.is_stub
        FROM degree_requirement_courses drc
        JOIN courses c ON c.course_id = drc.course_id
        JOIN degree_requirements dr
          ON dr.requirement_id = drc.requirement_id
        WHERE dr.plan_id = $1
        ORDER BY drc.requirement_id, c.canonical_code
        """,
        plan["plan_id"],
    )
    patterns = await pool.fetch(
        """
        SELECT drp.requirement_id, drp.subject_prefix, drp.min_level, drp.max_level
        FROM degree_requirement_patterns drp
        JOIN degree_requirements dr
          ON dr.requirement_id = drp.requirement_id
        WHERE dr.plan_id = $1
        ORDER BY drp.requirement_id, drp.subject_prefix
        """,
        plan["plan_id"],
    )

    by_id: dict[int, Requirement] = {}
    for row in rows:
        by_id[row["requirement_id"]] = Requirement(
            requirement_id=row["requirement_id"],
            parent_id=row["parent_requirement_id"],
            name=row["name"],
            rule_type=row["rule_type"],
            category=row["category"],
            min_credits=Decimal(row["min_credits"]),
            max_credits=(
                Decimal(row["max_credits"]) if row["max_credits"] is not None else None
            ),
            choose_n=row["choose_n"],
            note=row["note"],
        )
    for row in courses:
        req = by_id.get(row["requirement_id"])
        if req is None:
            continue
        req.courses.append(
            RequirementCourse(
                course_id=row["course_id"],
                code=row["canonical_code"],
                title=row["title"],
                credits=Decimal(row["default_credits"]),
                is_stub=bool(row["is_stub"]),
                placement_gated=bool(row["placement_gated"]),
            )
        )
    for row in patterns:
        req = by_id.get(row["requirement_id"])
        if req is None:
            continue
        req.patterns.append(
            RequirementPattern(
                subject_prefix=identity_prefix(row["subject_prefix"]),
                min_level=row["min_level"],
                max_level=row["max_level"],
            )
        )

    roots: list[Requirement] = []
    for req in by_id.values():
        parent = by_id.get(req.parent_id) if req.parent_id is not None else None
        if parent is None:
            roots.append(req)
        else:
            parent.children.append(req)
    roots.sort(key=lambda r: r.requirement_id)
    return dict(plan), roots


async def load_completed_courses(pool: Any, student_id: int) -> list[CompletedCourse]:
    """Passed courses with every code identity and the course-level credits."""
    rows = await pool.fetch(
        """
        SELECT vc.course_id, vc.course_code, vc.grade, vc.course_credits,
               c.is_stub
        FROM v_completed_courses vc
        JOIN courses c ON c.course_id = vc.course_id
        WHERE vc.student_id = $1
        ORDER BY vc.course_id
        """,
        student_id,
    )
    if not rows:
        return []
    codes = await pool.fetch(
        "SELECT course_id, code FROM course_codes WHERE course_id = ANY($1::bigint[])",
        [r["course_id"] for r in rows],
    )
    codes_by_id: dict[int, list[str]] = {}
    for row in codes:
        codes_by_id.setdefault(row["course_id"], []).append(row["code"])

    result: list[CompletedCourse] = []
    for row in rows:
        identities = {
            course_identity(row["course_code"]),
            *(course_identity(code) for code in codes_by_id.get(row["course_id"], [])),
        }
        result.append(
            CompletedCourse(
                course_id=row["course_id"],
                code=row["course_code"],
                grade=row["grade"],
                credits=Decimal(row["course_credits"] or 0),
                is_stub=bool(row["is_stub"]),
                identities=tuple(sorted(identities)),
            )
        )
    return result


async def load_audit(
    pool: Any,
    student_id: int,
    program_code: str,
    *,
    track: str | None = None,
    catalog_year: str | None = None,
) -> DegreeAudit | None:
    """Load one student and one plan, then evaluate it.

    Returns ``None`` when the student or plan does not exist.
    """
    student = await pool.fetchval(
        "SELECT 1 FROM students WHERE student_id = $1", student_id
    )
    if student is None:
        return None
    loaded = await load_plan(pool, program_code, track=track, catalog_year=catalog_year)
    if loaded is None:
        return None
    plan, requirements = loaded
    completed = await load_completed_courses(pool, student_id)
    return evaluate_audit(
        requirements,
        completed,
        student_id=student_id,
        program_code=plan["program_code"],
        track=plan["track"],
        catalog_year=plan["catalog_year"],
        total_required=Decimal(plan["total_credits"]),
    )
