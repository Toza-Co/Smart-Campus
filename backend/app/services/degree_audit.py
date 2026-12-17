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
    load_audit            load and evaluate in one call (dashboard, admin route)

Student-facing audit (GET /api/v1/students/me/degree-audit)
    resolve_student_plan  students.program/major -> plan through student_plan_map
    classify_transcript   pure: v_transcript rows -> completed / in progress
    load_transcript_courses  fetch the rows and classify them
    load_student_audit    all of the above; PLAN_NOT_AVAILABLE when unmapped
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Literal, Sequence

from app.db.credit_rules import in_progress_credit_sql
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
    source_file: str | None = None
    article: str | None = None
    page: int | None = None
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


@dataclass(frozen=True)
class Citation:
    """Where a requirement comes from. ``article`` is None when the source has none."""

    source_file: str | None
    article: str | None
    page: int | None


@dataclass(frozen=True)
class InProgressCourse:
    """A registered course with no grade yet: listed, never credited."""

    course_id: int
    code: str
    title: str
    credits: Decimal
    term_id: str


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
    # Set on every requirement that is not satisfied, so the student can look
    # the rule up. Never fabricated: fields the source lacks stay None.
    citation: Citation | None = None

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
    in_progress: list[InProgressCourse] = field(default_factory=list)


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


def _citation(req: Requirement) -> Citation:
    return Citation(source_file=req.source_file, article=req.article, page=req.page)


def evaluate_requirement(
    req: Requirement,
    completed: dict[int, CompletedCourse],
    used: dict[int, int],
    warnings: list[str],
) -> RequirementResult:
    """Evaluate one requirement node, consuming courses through ``used``.

    Every result that is not ``satisfied`` carries the requirement's citation.
    """
    result = _evaluate_node(req, completed, used, warnings)
    if result.status != "satisfied":
        result.citation = _citation(req)
    return result


def _evaluate_node(
    req: Requirement,
    completed: dict[int, CompletedCourse],
    used: dict[int, int],
    warnings: list[str],
) -> RequirementResult:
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
    in_progress: Sequence[InProgressCourse] = (),
) -> DegreeAudit:
    """Evaluate a plan tree and return progress, unused courses and warnings.

    ``completed`` must hold only completed courses. ``in_progress`` courses are
    passed through to the result as a separate list and never credited.
    """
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
        in_progress=sorted(in_progress, key=lambda c: (c.term_id, c.code)),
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

    Without ``catalog_year`` the newest catalog year wins. Without ``track``
    the ``general`` plan wins (for Computer Science that is the shared core
    written with ``--core-plan general``), then the first track by name.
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
        ORDER BY dp.catalog_year DESC, (dp.track = 'general') DESC, dp.track,
                 dp.plan_id DESC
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
               min_credits, max_credits, choose_n, note,
               source_file, source_page, article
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
            source_file=row["source_file"],
            article=row["article"],
            page=row["source_page"],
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


# --------------------------------------------------------------------------- #
# Student-facing audit (GET /api/v1/students/me/degree-audit)
# --------------------------------------------------------------------------- #
# Completed courses follow the transcript rules of task 7.10, read from
# v_transcript (no view is changed):
#   * the latest grade-counting attempt of each (course, component) wins, so a
#     pass followed by a later F or WF no longer completes the course, and a
#     fail followed by a pass does;
#   * W, WP, I, INC never replace an earlier attempt and never complete one;
#   * TR (transfer) and P complete a course;
#   * if a course has a credit-bearing component, only a credit-bearing pass
#     completes it (a 0-credit lab alone does not); a 0-credit-only course can;
#   * ungraded credit-bearing rows (grade IS NULL AND credits > 0, the shared
#     in-progress rule) are listed separately and never credited.
# load_completed_courses above (v_completed_courses, best grade of any attempt)
# is kept unchanged for the dashboard and the admin route.

_TRANSCRIPT_ROWS_SQL = f"""
SELECT t.course_id, t.course_code, t.course_title, t.sub_type, t.grade,
       t.credits, t.term_id, t.term_order, t.enrollment_id,
       t.is_passing, t.is_latest_attempt,
       {in_progress_credit_sql("t")} AS in_progress
FROM v_transcript t
WHERE t.student_id = $1
ORDER BY t.term_order, t.enrollment_id
"""


@dataclass(frozen=True)
class TranscriptRow:
    """One ``v_transcript`` row; the view decides passing and latest attempt."""

    course_id: int
    code: str
    title: str
    sub_type: str
    grade: str | None
    credits: Decimal
    term_id: str
    term_order: int
    enrollment_id: int
    is_passing: bool
    is_latest_attempt: bool
    in_progress: bool  # grade IS NULL AND credits > 0 (app.db.credit_rules)
    is_stub: bool = False


def classify_transcript(
    rows: Sequence[TranscriptRow],
) -> tuple[list[CompletedCourse], list[InProgressCourse]]:
    """Split transcript rows into completed and in-progress courses (pure).

    Repeat replacement is NOT recomputed here: ``is_latest_attempt`` and
    ``is_passing`` come from ``v_transcript``. This only applies the rules in
    the comment block above. ``identities`` are left empty; the loader fills
    them from ``course_codes``.
    """
    has_credit: dict[int, bool] = {}
    for row in rows:
        has_credit[row.course_id] = has_credit.get(row.course_id, False) or (
            row.credits > ZERO
        )

    # Latest passing row per (course, component).
    components: dict[tuple[int, str], TranscriptRow] = {}
    for row in rows:
        if not (row.is_passing and row.is_latest_attempt):
            continue
        if row.credits <= ZERO and has_credit[row.course_id]:
            continue  # a 0-credit lab cannot complete a credit-bearing course
        key = (row.course_id, row.sub_type)
        best = components.get(key)
        if best is None or (row.term_order, row.enrollment_id) > (
            best.term_order,
            best.enrollment_id,
        ):
            components[key] = row

    by_course: dict[int, list[TranscriptRow]] = {}
    for row in components.values():
        by_course.setdefault(row.course_id, []).append(row)

    completed: list[CompletedCourse] = []
    for course_id, parts in sorted(by_course.items()):
        # The grade shown is the biggest component's (the lecture), latest first.
        main = max(parts, key=lambda r: (r.credits, r.term_order, r.enrollment_id))
        completed.append(
            CompletedCourse(
                course_id=course_id,
                code=main.code,
                grade=main.grade,
                credits=sum((r.credits for r in parts), ZERO),
                is_stub=main.is_stub,
            )
        )

    totals: dict[tuple[int, str], list[TranscriptRow]] = {}
    for row in rows:
        if row.in_progress:
            totals.setdefault((row.course_id, row.term_id), []).append(row)
    in_progress = [
        InProgressCourse(
            course_id=course_id,
            code=parts[0].code,
            title=parts[0].title,
            credits=sum((r.credits for r in parts), ZERO),
            term_id=term_id,
        )
        for (course_id, term_id), parts in totals.items()
    ]
    in_progress.sort(key=lambda c: (c.term_id, c.code))
    return completed, in_progress


_NORMALISE = "lower(btrim(regexp_replace(COALESCE({col}, ''), '\\s+', ' ', 'g')))"

_PLAN_FOR_STUDENT_SQL = f"""
SELECT m.program_code, m.track, m.catalog_year
FROM students s
JOIN student_plan_map m
  ON m.program_text = {_NORMALISE.format(col="s.program")}
 AND m.major_text IN ({_NORMALISE.format(col="s.major")}, '')
WHERE s.student_id = $1
ORDER BY (m.major_text = '') ASC
LIMIT 1
"""

PLAN_NOT_AVAILABLE: Literal["plan_not_available"] = "plan_not_available"
PlanNotAvailable = Literal["plan_not_available"]

CORE_PLAN_WARNING = (
    "No track is recorded for your major, so this audit covers only the "
    "requirements shared by every track of your program. Track courses are "
    "not included; ask your academic adviser to record your track."
)

_HAS_TRACK_PLANS_SQL = """
SELECT EXISTS (
    SELECT 1
    FROM degree_plans dp
    JOIN programs p ON p.program_id = dp.program_id
    WHERE p.code = $1 AND dp.catalog_year = $2 AND dp.track <> $3
)
"""


async def _add_identities(
    pool: Any, completed: list[CompletedCourse]
) -> list[CompletedCourse]:
    if not completed:
        return []
    codes = await pool.fetch(
        "SELECT course_id, code FROM course_codes WHERE course_id = ANY($1::bigint[])",
        [c.course_id for c in completed],
    )
    codes_by_id: dict[int, list[str]] = {}
    for row in codes:
        codes_by_id.setdefault(row["course_id"], []).append(row["code"])
    return [
        replace(
            c,
            identities=tuple(
                sorted(
                    {
                        course_identity(c.code),
                        *(course_identity(x) for x in codes_by_id.get(c.course_id, [])),
                    }
                )
            ),
        )
        for c in completed
    ]


async def load_transcript_courses(
    pool: Any, student_id: int
) -> tuple[list[CompletedCourse], list[InProgressCourse]]:
    """Completed and in-progress courses under the transcript (7.10) rules."""
    rows = await pool.fetch(_TRANSCRIPT_ROWS_SQL, student_id)
    stubs = {
        r["course_id"]
        for r in await pool.fetch(
            "SELECT course_id FROM courses "
            "WHERE is_stub AND course_id = ANY($1::bigint[])",
            list({row["course_id"] for row in rows}),
        )
    }
    parsed = [
        TranscriptRow(
            course_id=row["course_id"],
            code=row["course_code"],
            title=row["course_title"],
            sub_type=row["sub_type"],
            grade=row["grade"],
            credits=Decimal(row["credits"]),
            term_id=row["term_id"],
            term_order=row["term_order"],
            enrollment_id=row["enrollment_id"],
            is_passing=bool(row["is_passing"]),
            is_latest_attempt=bool(row["is_latest_attempt"]),
            in_progress=bool(row["in_progress"]),
            is_stub=row["course_id"] in stubs,
        )
        for row in rows
    ]
    completed, in_progress = classify_transcript(parsed)
    return await _add_identities(pool, completed), in_progress


async def resolve_student_plan(
    pool: Any, student_id: int
) -> tuple[str, str, str | None] | None:
    """``(program_code, track, catalog_year)`` from ``student_plan_map``, or None."""
    row = await pool.fetchrow(_PLAN_FOR_STUDENT_SQL, student_id)
    if row is None:
        return None
    return row["program_code"], row["track"], row["catalog_year"]


async def load_student_audit(
    pool: Any, student_id: int
) -> DegreeAudit | PlanNotAvailable | None:
    """Audit for one student through the plan map.

    Returns ``None`` when the student does not exist and
    :data:`PLAN_NOT_AVAILABLE` when the curriculum is not mapped or the mapped
    plan is not loaded. Never guesses a plan.
    """
    exists = await pool.fetchval(
        "SELECT 1 FROM students WHERE student_id = $1", student_id
    )
    if exists is None:
        return None
    key = await resolve_student_plan(pool, student_id)
    if key is None:
        return PLAN_NOT_AVAILABLE
    program_code, track, catalog_year = key
    loaded = await load_plan(pool, program_code, track=track, catalog_year=catalog_year)
    if loaded is None:
        return PLAN_NOT_AVAILABLE
    plan, requirements = loaded
    completed, in_progress = await load_transcript_courses(pool, student_id)
    audit = evaluate_audit(
        requirements,
        completed,
        student_id=student_id,
        program_code=plan["program_code"],
        track=plan["track"],
        catalog_year=plan["catalog_year"],
        total_required=Decimal(plan["total_credits"]),
        in_progress=in_progress,
    )
    # A 'general' plan next to track plans is the shared core (--core-plan):
    # say so, the track courses are not in it.
    if plan["track"] == "general" and await pool.fetchval(
        _HAS_TRACK_PLANS_SQL, plan["program_code"], plan["catalog_year"], "general"
    ):
        audit.warnings.append(CORE_PLAN_WARNING)
    return audit
