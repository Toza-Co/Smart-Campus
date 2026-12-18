"""Deterministic synthetic demo data.

The dataset in this module is deliberately small and completely synthetic. It is
used by ``app.seeds.seed_demo`` and by the test suite, so every developer sees
the same students, terms, grades, chat sessions and messages.

DESIGN RULES
------------
* **No real student data.** All student ids live in the reserved range
  ``990000001``-``990000099`` and every email ends in
  ``@demo.smartcampus.test``.
* **Fixed random seed.** Grades and chat telemetry are produced by
  :class:`random.Random` instances seeded from :data:`DEMO_SEED`. The same input
  catalog always produces exactly the same output.
* **No knowledge vectors.** ``campus_knowledge`` is never read or written here.
  Baseline retrieval data comes from the real ingestion pipeline (Task 2.9).
* **Catalog-aware.** :func:`build_demo_dataset` accepts a catalog mapping so the
  database loader can substitute the real course ids and credit values. The
  built-in :func:`demo_catalog` is used for dry runs and pure tests.
* **GPA summaries are recomputed in Python** from ``grade_scale`` and the
  enrollment rows. The loader stores those values in ``term_summaries`` and the
  DB integration tests compare them with ``v_term_gpa``.

EDGE CASES
----------
The named students cover the cases required by the task:

``maya_khaled``
    Failed ``CSC 204`` and passed it on a later attempt.
``omar_farouk``
    Transfer credits (``TR``): earned but excluded from attempted credits and
    GPA.
``sara_mansour``
    Enrolled in ``CSC 331`` without its ``MATH 202`` prerequisite.
``karim_nabil``
    Completed 130+ credits with every prerequisite satisfied; ready to graduate.

Public API
----------
``DEMO_SEED``, ``DEMO_COURSES``, ``DEMO_STUDENT_SPECS``, ``demo_catalog``,
``build_demo_dataset``.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Mapping, Sequence

from app.ingestion.load_student_records import term_for

# Fixed seed for every random choice in this module. Change it only together
# with the expected values in tests and docs.
DEMO_SEED = 2026_02_17

DEMO_STUDENT_ID_MIN = 990_000_001
DEMO_STUDENT_ID_MAX = 990_000_099
DEMO_EMAIL_DOMAIN = "demo.smartcampus.test"

UTC = timezone.utc
ZERO = Decimal("0.00")
CENT = Decimal("0.01")

_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://smartcampus.example/demo-data/v1")


# --------------------------------------------------------------------------- #
# Catalog
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CourseDef:
    """One course in the minimal demo catalog."""

    code: str
    title: str
    credits: Decimal = Decimal("3.00")
    prerequisites: tuple[str, ...] = ()


# The codes are real Computer Science catalog codes so the demo data looks
# familiar. The seed loader uses an existing catalog row when one is present and
# only creates the missing rows with these titles and credit values.
DEMO_COURSES: tuple[CourseDef, ...] = (
    CourseDef("CSC 101", "Introduction to Computational Thinking"),
    CourseDef("CSC 102", "Fundamentals of Computing I", Decimal("4.00")),
    CourseDef("CSC 103", "Fundamentals of Computing II", Decimal("4.00"), ("CSC 102",)),
    CourseDef("CSC 204", "Data Structures and Algorithms", prerequisites=("CSC 103",)),
    CourseDef("CSC 211", "Logic Design", prerequisites=("ECEN 111",)),
    CourseDef("CSC 212", "Computer Architecture", prerequisites=("CSC 211",)),
    CourseDef("CSC 221", "Database Systems", prerequisites=("CSC 103",)),
    CourseDef(
        "CSC 231", "Analysis and Design of Algorithms", prerequisites=("CSC 204",)
    ),
    CourseDef("CSC 306", "Web and Mobile Development", prerequisites=("CSC 103",)),
    CourseDef("CSC 313", "Operating Systems", prerequisites=("CSC 212",)),
    CourseDef("CSC 321", "Software Engineering", prerequisites=("CSC 103",)),
    CourseDef("CSC 322", "Advanced Database Systems", prerequisites=("CSC 221",)),
    CourseDef("CSC 331", "Introduction to Data Science", prerequisites=("MATH 202",)),
    CourseDef("CSC 333", "Big Data Analytics", prerequisites=("CSC 221", "CSC 331")),
    CourseDef(
        "CSC 341", "Introduction to Computer Networks", prerequisites=("CSC 231",)
    ),
    CourseDef("CSC 351", "Digital Image Processing", prerequisites=("CSC 204",)),
    CourseDef(
        "CSC 352",
        "Computer Graphics and Visualization",
        prerequisites=("MATH 321", "CSC 102"),
    ),
    CourseDef(
        "CSC 361",
        "Introduction to Quantum Computing",
        prerequisites=("CSC 212", "CSC 231"),
    ),
    CourseDef("CSC 414", "Embedded Systems", prerequisites=("CSC 212",)),
    CourseDef("CSC 422", "Software Testing", prerequisites=("CSC 321",)),
    CourseDef("CSC 423", "System Analysis and Design", prerequisites=("CSC 321",)),
    CourseDef("CSC 425", "Information Retrieval", prerequisites=("CSC 204",)),
    CourseDef("CSC 442", "Cloud Computing and IoT", prerequisites=("CSC 341",)),
    CourseDef(
        "CSC 471",
        "Theory of Computation and Compiler Design",
        prerequisites=("MATH 113", "CSC 231"),
    ),
    CourseDef(
        "CSC 472", "Introduction to Parallel Computing", prerequisites=("CSC 313",)
    ),
    CourseDef(
        "CSEC 211",
        "Introduction to Cybersecurity",
        prerequisites=("CSC 101", "CSC 204"),
    ),
    CourseDef(
        "AIS 201",
        "Introduction to Artificial Intelligence",
        prerequisites=("CSC 204", "MATH 202"),
    ),
    CourseDef("AIS 301", "Machine Learning", prerequisites=("AIS 201", "CSC 331")),
    CourseDef("ECEN 111", "Electronics and Circuits", prerequisites=("PHYS 101",)),
    CourseDef("MATH 113", "Discrete Mathematics"),
    CourseDef("MATH 202", "Probability and Statistics", prerequisites=("MATH 113",)),
    CourseDef("MATH 321", "Linear Algebra", prerequisites=("MATH 202",)),
    CourseDef("PHYS 101", "Physics I"),
    CourseDef("ENG 101", "English Composition I"),
    CourseDef("ENG 102", "English Composition II", prerequisites=("ENG 101",)),
    CourseDef("HUMA 101", "Introduction to Humanities"),
    CourseDef("HUMA 102", "World Civilizations"),
    CourseDef("ARTS 101", "Introduction to Arts"),
    CourseDef("ECON 101", "Principles of Economics"),
    CourseDef("POLS 101", "Introduction to Political Science"),
    CourseDef("PSYC 101", "Introduction to Psychology"),
    CourseDef("CHEM 101", "General Chemistry"),
    CourseDef("BIO 101", "General Biology"),
    CourseDef("MATH 101", "Calculus I"),
    CourseDef("MATH 102", "Calculus II", prerequisites=("MATH 101",)),
    # Task 7.11: the rest of the 2025 CS Software Engineering track plan, so the
    # degree-audit students can complete it. Titles, credits and prerequisites
    # are copied from the plan tables (bylaws_2025_cs.md, pages 24-28); the
    # zero-credit ENGL 00x / MATH 120 rows are the plan's placement courses.
    CourseDef("ENGL 001", "Intensive English", Decimal("0.00")),
    CourseDef("ENGL 002", "English I", Decimal("0.00")),
    CourseDef("ENGL 003", "English II", Decimal("0.00"), ("ENGL 002",)),
    CourseDef("ENGL 201", "Scientific Writing", prerequisites=("ENGL 003",)),
    CourseDef(
        "ENGL 202", "Communication and Presentation Skills", prerequisites=("ENGL 201",)
    ),
    CourseDef("HUMA 103", "Selected Topics in Humanities and Arts"),
    CourseDef("HUMA 111", "Introduction to Logic and Critical Thinking"),
    CourseDef("HUMA 203", "Ethics in Information Technology"),
    CourseDef("SSCI 101", "Selected Topics in Egyptian and Arab Heritage"),
    CourseDef("SSCI 102", "Selected Topics in World Cultures and Diversity"),
    CourseDef("SSCI 301", "Project Management"),
    CourseDef("MATH 120", "Pre-calculus Mathematics", Decimal("0.00")),
    CourseDef("MATH 121", "Calculus I and Analytical Geometry"),
    CourseDef("MATH 122", "Calculus II", prerequisites=("MATH 121",)),
    CourseDef("MATH 223", "Differential Equations", prerequisites=("MATH 122",)),
    CourseDef("CSC 291", "Industrial/Research Training I"),
    CourseDef("CSC 391", "Industrial/Research Training II"),
    CourseDef("CSC 493", "Senior Project I"),
    CourseDef("CSC 494", "Senior Project II", prerequisites=("CSC 493",)),
    CourseDef("CSC 424", "Enterprise Architecture", prerequisites=("CSC 321",)),
    CourseDef("CSC 426", "Software Quality Assurance", prerequisites=("CSC 321",)),
    CourseDef(
        "CSC 427",
        "Selected Topics in Software Engineering",
        prerequisites=("CSC 321",),
    ),
)

DEMO_COURSE_BY_CODE: dict[str, CourseDef] = {c.code: c for c in DEMO_COURSES}


# --------------------------------------------------------------------------- #
# Grade scale, terms and records
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class GradeInfo:
    quality_points: Decimal | None
    counts_in_gpa: bool
    is_passing: bool


@dataclass(frozen=True)
class CatalogCourse:
    course_id: int
    code: str
    title: str
    credits: Decimal


@dataclass(frozen=True)
class TermRecord:
    term_id: str
    academic_year: str
    season: str
    term_order: int


@dataclass(frozen=True)
class StudentRecord:
    student_id: int
    full_name: str
    previous_school: str | None
    program: str
    major: str
    degree_awarded: str | None
    curriculum: str
    department: str
    created_at: datetime


@dataclass(frozen=True)
class EnrollmentRecord:
    student_id: int
    term_id: str
    term_order: int
    course_id: int
    course_code: str
    sub_type: str
    section: str
    curriculum: str
    department: str
    credits: Decimal
    grade: str | None
    sequence: int


@dataclass(frozen=True)
class TermSummaryRecord:
    student_id: int
    term_id: str
    attempted_credits: Decimal
    earned_credits: Decimal
    total_credits: Decimal
    gpa_credits: Decimal
    transfer_credits: Decimal
    quality_points: Decimal
    term_gpa: Decimal | None
    cum_attempted_credits: Decimal
    cum_earned_credits: Decimal
    cum_total_credits: Decimal
    cum_gpa_credits: Decimal
    cum_transfer_credits: Decimal
    cum_quality_points: Decimal
    cum_gpa: Decimal | None


@dataclass(frozen=True)
class UserRecord:
    id: uuid.UUID
    email: str
    role: str
    faculty: str | None
    created_at: datetime
    student_id: int | None = None  # users.student_id (0013): owns chat sessions


@dataclass(frozen=True)
class ChatSessionRecord:
    id: uuid.UUID
    user_email: str
    domain: str
    created_at: datetime
    last_message_at: datetime


@dataclass(frozen=True)
class ChatMessageRecord:
    id: uuid.UUID
    session_id: uuid.UUID
    role: str
    content: str
    citations: tuple[dict[str, object], ...]
    prompt_version: str | None
    token_count: int | None
    latency_ms: int | None
    created_at: datetime


@dataclass(frozen=True)
class FeedbackRecord:
    message_id: uuid.UUID
    rating: int
    comment: str | None
    created_at: datetime


@dataclass(frozen=True)
class DemoDataset:
    students: tuple[StudentRecord, ...]
    terms: tuple[TermRecord, ...]
    enrollments: tuple[EnrollmentRecord, ...]
    term_summaries: tuple[TermSummaryRecord, ...]
    users: tuple[UserRecord, ...]
    chat_sessions: tuple[ChatSessionRecord, ...]
    chat_messages: tuple[ChatMessageRecord, ...]
    message_feedback: tuple[FeedbackRecord, ...]


# --------------------------------------------------------------------------- #
# Student plans
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class AttemptSpec:
    """One planned enrollment.

    ``grade is None`` means "generate a passing letter grade". Set
    ``in_progress=True`` for a registration row with no grade yet. Any other
    string is used verbatim (for example ``"F"``, ``"W"``, ``"P"`` or ``"TR"``).
    """

    code: str
    grade: str | None = None
    in_progress: bool = False
    section: str = "01"


@dataclass(frozen=True)
class TermSpec:
    year: int
    season: str
    attempts: tuple[AttemptSpec, ...]


@dataclass(frozen=True)
class StudentSpec:
    key: str
    student_id: int
    full_name: str
    previous_school: str | None
    program: str
    major: str
    curriculum: str
    department: str
    terms: tuple[TermSpec, ...]
    edge_case: str
    expected_prereq_violations: tuple[str, ...] = ()
    degree_awarded: str | None = None
    normal: bool = False


def _a(
    code: str, grade: str | None = None, *, in_progress: bool = False
) -> AttemptSpec:
    return AttemptSpec(code=code, grade=grade, in_progress=in_progress)


def _t(year: int, season: str, *attempts: AttemptSpec) -> TermSpec:
    return TermSpec(year=year, season=season, attempts=tuple(attempts))


_BASE_STUDENT_SPECS: tuple[StudentSpec, ...] = (
    StudentSpec(
        key="layla_hassan",
        student_id=990000001,
        full_name="Layla Hassan",
        previous_school="Cairo STEM School",
        program="Computer Science",
        major="Computer Science",
        curriculum="CS25",
        department="ITCS",
        terms=(
            _t(
                2024,
                "FALL",
                _a("CSC 101"),
                _a("MATH 113"),
                _a("ENG 101"),
                _a("PHYS 101"),
            ),
            _t(
                2025,
                "SPRG",
                _a("CSC 102"),
                _a("MATH 202"),
                _a("ENG 102"),
                _a("ECEN 111"),
            ),
            _t(2025, "FALL", _a("CSC 103"), _a("CSC 204"), _a("HUMA 101")),
            _t(2026, "SPRG", _a("CSC 221"), _a("CSC 231"), _a("CSC 211")),
            _t(
                2026,
                "FALL",
                _a("CSC 306"),
                _a("CSC 341"),
                _a("CSC 425", in_progress=True),
            ),
        ),
        edge_case="First-year / sophomore progression with a current-term course.",
    ),
    StudentSpec(
        key="youssef_adel",
        student_id=990000002,
        full_name="Youssef Adel",
        previous_school="Alexandria Language School",
        program="Computer Science",
        major="Computer Science",
        curriculum="CS25",
        department="ITCS",
        terms=(
            _t(2023, "FALL", _a("CSC 101"), _a("MATH 113"), _a("ENG 101")),
            _t(2024, "SPRG", _a("CSC 102"), _a("MATH 202"), _a("PHYS 101")),
            _t(2024, "FALL", _a("CSC 103"), _a("CSC 204"), _a("ECEN 111")),
            _t(2025, "SPRG", _a("CSC 221"), _a("CSC 231"), _a("CSC 211")),
            _t(2025, "FALL", _a("CSC 212"), _a("CSC 313"), _a("CSC 321")),
            _t(2026, "SPRG", _a("CSC 341"), _a("CSC 331"), _a("CSC 351")),
            _t(
                2026,
                "FALL",
                _a("CSC 333", in_progress=True),
                _a("CSC 306"),
                _a("CSC 472"),
            ),
        ),
        edge_case="Mid-program student following a normal prerequisite chain.",
    ),
    StudentSpec(
        key="nour_el_sayed",
        student_id=990000003,
        full_name="Nour El-Sayed",
        previous_school="Giza International School",
        program="Computer Science",
        major="Computer Science",
        curriculum="CS25",
        department="ITCS",
        terms=(
            _t(2022, "FALL", _a("CSC 101"), _a("MATH 113"), _a("ENG 101")),
            _t(2023, "SPRG", _a("CSC 102"), _a("MATH 202"), _a("PHYS 101")),
            _t(2023, "FALL", _a("CSC 103"), _a("CSC 204"), _a("ECEN 111")),
            _t(2024, "SPRG", _a("CSC 221"), _a("CSC 231"), _a("CSC 211")),
            _t(2024, "FALL", _a("CSC 212"), _a("CSC 313"), _a("CSC 321")),
            _t(2025, "SPRG", _a("CSC 341"), _a("CSC 331"), _a("CSC 306")),
            _t(
                2025,
                "FALL",
                _a("CSC 351"),
                _a("CSC 322"),
                _a("CSC 425"),
                _a("HUMA 102", "W"),
            ),
            _t(
                2026,
                "SPRG",
                _a("CSC 442"),
                _a("CSC 472"),
                _a("CSC 361"),
                _a("BIO 101", "P"),
            ),
        ),
        edge_case="Withdrawal (W) and pass/fail (P) results exercise non-GPA grades.",
    ),
    StudentSpec(
        key="maya_khaled",
        student_id=990000004,
        full_name="Maya Khaled",
        previous_school="Mansoura Secondary School",
        program="Computer Science",
        major="Computer Science",
        curriculum="CS25",
        department="ITCS",
        terms=(
            _t(2023, "FALL", _a("CSC 101"), _a("MATH 113"), _a("ENG 101")),
            _t(2024, "SPRG", _a("CSC 102"), _a("MATH 202"), _a("PHYS 101")),
            _t(2024, "FALL", _a("CSC 103"), _a("CSC 204", "F"), _a("ECEN 111")),
            _t(2025, "SPRG", _a("CSC 204", "C+"), _a("CSC 221"), _a("CSC 211")),
            _t(2025, "FALL", _a("CSC 212"), _a("CSC 231"), _a("CSC 321")),
            _t(2026, "SPRG", _a("CSC 313"), _a("CSC 341"), _a("CSC 351")),
            _t(2026, "FALL", _a("CSC 306"), _a("CSC 425"), _a("CSC 322")),
        ),
        edge_case="Repeated failed course: CSC 204 was failed and passed later.",
    ),
    StudentSpec(
        key="omar_farouk",
        student_id=990000005,
        full_name="Omar Farouk",
        previous_school="German University in Cairo (transfer)",
        program="Computer Science",
        major="Computer Science",
        curriculum="CS25",
        department="ITCS",
        terms=(
            _t(
                2024,
                "FALL",
                _a("MATH 113", "TR"),
                _a("ENG 101", "TR"),
                _a("PHYS 101", "TR"),
            ),
            _t(2025, "SPRG", _a("CSC 101"), _a("CSC 102"), _a("MATH 202")),
            _t(2025, "FALL", _a("CSC 103"), _a("CSC 204"), _a("ECEN 111")),
            _t(2026, "SPRG", _a("CSC 221"), _a("CSC 231"), _a("CSC 211")),
            _t(
                2026,
                "FALL",
                _a("CSC 212", in_progress=True),
                _a("CSC 321"),
                _a("CSC 306"),
            ),
        ),
        edge_case="Transfer credit: TR is earned but excluded from attempted and GPA.",
    ),
    StudentSpec(
        key="sara_mansour",
        student_id=990000006,
        full_name="Sara Mansour",
        previous_school="Tanta Secondary School",
        program="Computer Science",
        major="Computer Science",
        curriculum="CS25",
        department="ITCS",
        terms=(
            _t(2023, "FALL", _a("CSC 101"), _a("MATH 113"), _a("ENG 101")),
            _t(2024, "SPRG", _a("CSC 102"), _a("PHYS 101"), _a("HUMA 101")),
            _t(2024, "FALL", _a("CSC 103"), _a("CSC 204"), _a("ECEN 111")),
            _t(2025, "SPRG", _a("CSC 221"), _a("CSC 211"), _a("ENG 102")),
            _t(2025, "FALL", _a("CSC 331"), _a("CSC 306"), _a("HUMA 102")),
            _t(2026, "SPRG", _a("CSC 231"), _a("CSC 212"), _a("CSC 321")),
            _t(
                2026,
                "FALL",
                _a("CSC 341", in_progress=True),
                _a("CSC 351"),
                _a("CSC 425"),
            ),
        ),
        edge_case="Missing prerequisite: CSC 331 was taken without MATH 202.",
        expected_prereq_violations=("CSC 331",),
    ),
    StudentSpec(
        key="karim_nabil",
        student_id=990000007,
        full_name="Karim Nabil",
        previous_school="Cairo American College",
        program="Computer Science",
        major="Computer Science",
        curriculum="CS25",
        department="ITCS",
        terms=(
            _t(
                2022,
                "FALL",
                _a("CSC 101"),
                _a("MATH 113"),
                _a("ENG 101"),
                _a("PHYS 101"),
                _a("HUMA 101"),
            ),
            _t(
                2023,
                "SPRG",
                _a("CSC 102"),
                _a("MATH 202"),
                _a("ENG 102"),
                _a("ECEN 111"),
                _a("ARTS 101"),
            ),
            _t(
                2023,
                "FALL",
                _a("CSC 103"),
                _a("CSC 211"),
                _a("MATH 321"),
                _a("ECON 101"),
                _a("HUMA 102"),
            ),
            _t(
                2024,
                "SPRG",
                _a("CSC 204"),
                _a("CSC 221"),
                _a("CSC 212"),
                _a("POLS 101"),
                _a("PSYC 101"),
            ),
            _t(
                2024,
                "FALL",
                _a("CSC 231"),
                _a("CSC 313"),
                _a("CSC 321"),
                _a("CSC 331"),
                _a("CSC 351"),
                _a("CHEM 101"),
            ),
            _t(
                2025,
                "SPRG",
                _a("CSC 341"),
                _a("CSC 333"),
                _a("CSC 306"),
                _a("CSC 322"),
                _a("AIS 201"),
                _a("BIO 101"),
            ),
            _t(
                2025,
                "FALL",
                _a("CSC 361"),
                _a("CSC 442"),
                _a("CSC 471"),
                _a("CSC 352"),
                _a("MATH 101"),
            ),
            _t(
                2026,
                "SPRG",
                _a("CSC 414"),
                _a("CSC 422"),
                _a("CSC 423"),
                _a("CSC 425"),
                _a("CSC 472"),
                _a("CSEC 211"),
                _a("AIS 301"),
                _a("MATH 102"),
            ),
        ),
        edge_case="Ready to graduate: 130+ earned credits and all prerequisites met.",
    ),
)


# The hand-built plans above cover the required edge cases once. Three more
# cohorts replay the same plans with distinct names and ids, sharing the same
# nine terms and the same catalog. The normal cohorts below then add clean
# transcripts so the demo is not dominated by edge cases.
_COHORT_NAMES: tuple[tuple[str, ...], ...] = (
    (
        "Mariam Fouad",
        "Ahmed Samir",
        "Dina Mostafa",
        "Hassan Ibrahim",
        "Salma Tarek",
        "Khaled Mostafa",
        "Farida Adel",
    ),
    (
        "Mahmoud Ezzat",
        "Rana Hany",
        "Tamer Ashraf",
        "Aya Sherif",
        "Sherif Gamal",
        "Heba Magdy",
        "Amr Salah",
    ),
    (
        "Nada Ayman",
        "Bassem Wael",
        "Reem Hossam",
        "Zyad Emad",
        "Hana Osman",
        "Mostafa Rami",
        "Yara Hesham",
    ),
)


# Extra students with no edge cases: normal progression, no retakes, no W/P/TR
# grades and no prerequisite gaps. They reuse the same nine terms and catalog.
_NORMAL_EDGE_CASE = (
    "Normal progression: clean transcript with no retakes, withdrawals, "
    "transfer credit, or prerequisite gaps."
)

_BASE_SPEC_BY_KEY = {spec.key: spec for spec in _BASE_STUDENT_SPECS}

_NORMAL_TERM_TEMPLATES: tuple[tuple[TermSpec, ...], ...] = (
    # Early: the same clean first/second-year progression as Layla.
    _BASE_SPEC_BY_KEY["layla_hassan"].terms,
    # Mid-program: the same clean prerequisite chain as Youssef.
    _BASE_SPEC_BY_KEY["youssef_adel"].terms,
    # Upper-division: Maya's plan without the failed/repeated attempt, with the
    # current term left in progress.
    (
        _t(2023, "FALL", _a("CSC 101"), _a("MATH 113"), _a("ENG 101")),
        _t(2024, "SPRG", _a("CSC 102"), _a("MATH 202"), _a("PHYS 101")),
        _t(2024, "FALL", _a("CSC 103"), _a("CSC 204"), _a("ECEN 111")),
        _t(2025, "SPRG", _a("CSC 221"), _a("CSC 211")),
        _t(2025, "FALL", _a("CSC 212"), _a("CSC 231"), _a("CSC 321")),
        _t(2026, "SPRG", _a("CSC 313"), _a("CSC 341"), _a("CSC 351")),
        _t(
            2026,
            "FALL",
            _a("CSC 306", in_progress=True),
            _a("CSC 322", in_progress=True),
            _a("CSC 425", in_progress=True),
        ),
    ),
    # Full degree: Nour's plan with the W/P grades replaced by normal grades.
    (
        _t(2022, "FALL", _a("CSC 101"), _a("MATH 113"), _a("ENG 101")),
        _t(2023, "SPRG", _a("CSC 102"), _a("MATH 202"), _a("PHYS 101")),
        _t(2023, "FALL", _a("CSC 103"), _a("CSC 204"), _a("ECEN 111")),
        _t(2024, "SPRG", _a("CSC 221"), _a("CSC 231"), _a("CSC 211")),
        _t(2024, "FALL", _a("CSC 212"), _a("CSC 313"), _a("CSC 321")),
        _t(2025, "SPRG", _a("CSC 341"), _a("CSC 331"), _a("CSC 306")),
        _t(
            2025,
            "FALL",
            _a("CSC 351"),
            _a("CSC 322"),
            _a("CSC 425"),
            _a("HUMA 102"),
        ),
        _t(2026, "SPRG", _a("CSC 442"), _a("CSC 472"), _a("CSC 361"), _a("BIO 101")),
    ),
)

_NORMAL_COHORT_NAMES: tuple[tuple[str, ...], ...] = (
    ("Dalia Fathy", "Hossam Nabil", "Amina Rashad", "Tarek Sobhy"),
    ("Menna Sherif", "Adham Gamal", "Rowan Tarek", "Yassin Fouad"),
    ("Habiba Emad", "Marwan Ashraf", "Aya Elsayed", "Seif Magdy"),
    ("Jana Khaled", "Ali Hassan", "Malak Sameh", "Hazem Mostafa"),
    ("Sama Walid", "Ramy Ibrahim", "Noor Adel", "Bilal Hany"),
)

_NORMAL_SCHOOLS = (
    "Cairo STEM School",
    "Alexandria Language School",
    "Giza International School",
    "Mansoura Secondary School",
    "Tanta Secondary School",
    "Cairo American College",
    "Aswan STEM School",
    "Suez Modern School",
    "Ismailia International School",
    "Luxor Language School",
)


def _student_key(full_name: str) -> str:
    """Turn a display name into the stable key used by emails and random seeds."""
    return full_name.lower().replace("-", " ").replace(" ", "_")


def _expand_student_specs() -> tuple[StudentSpec, ...]:
    """Add three edge-case cohorts and five normal-progression cohorts."""
    specs = list(_BASE_STUDENT_SPECS)
    next_id = max(spec.student_id for spec in _BASE_STUDENT_SPECS) + 1
    for cohort in _COHORT_NAMES:
        if len(cohort) != len(_BASE_STUDENT_SPECS):
            raise ValueError("every extra cohort must match the base cohort size")
        for base, full_name in zip(_BASE_STUDENT_SPECS, cohort):
            specs.append(
                replace(
                    base,
                    key=_student_key(full_name),
                    student_id=next_id,
                    full_name=full_name,
                )
            )
            next_id += 1

    normal_index = 0
    for cohort in _NORMAL_COHORT_NAMES:
        if len(cohort) != len(_NORMAL_TERM_TEMPLATES):
            raise ValueError("every normal cohort must match the template count")
        for terms, full_name in zip(_NORMAL_TERM_TEMPLATES, cohort):
            specs.append(
                StudentSpec(
                    key=_student_key(full_name),
                    student_id=next_id,
                    full_name=full_name,
                    previous_school=_NORMAL_SCHOOLS[
                        normal_index % len(_NORMAL_SCHOOLS)
                    ],
                    program="Computer Science",
                    major="Computer Science",
                    curriculum="CS25",
                    department="ITCS",
                    terms=terms,
                    edge_case=_NORMAL_EDGE_CASE,
                    normal=True,
                )
            )
            next_id += 1
            normal_index += 1
    return tuple(specs)


# --------------------------------------------------------------------------- #
# Degree-audit students (Task 7.11)
# --------------------------------------------------------------------------- #
# Computer Science, Software Engineering track (major names the track, so
# student_plan_map finds the 2025 CS software_engineering plan). Each one is a
# variant of Salma's complete transcript that isolates one audit rule. Expected
# results are in docs/demo_data.md and backend/app/tests/api/test_degree_audit_me.py.
_AUDIT_EDGE_CASE_PREFIX = "Degree audit: "


def _salma_terms(
    *,
    drop: tuple[str, ...] = (),
    grades: Mapping[str, str] | None = None,
    extra: Mapping[tuple[int, str], tuple[AttemptSpec, ...]] | None = None,
) -> tuple[TermSpec, ...]:
    """The complete SE-track transcript, with codes dropped, graded or added."""
    grades = grades or {}
    extra = extra or {}
    plan: tuple[tuple[int, str, tuple[str, ...]], ...] = (
        (
            2022,
            "FALL",
            (
                "ENGL 001",
                "ENGL 002",
                "MATH 120",
                "CSC 101",
                "MATH 113",
                "PHYS 101",
                "MATH 121",
            ),
        ),
        (
            2023,
            "SPRG",
            ("ENGL 003", "CSC 102", "MATH 202", "ECEN 111", "MATH 122", "HUMA 103"),
        ),
        (
            2023,
            "FALL",
            ("ENGL 201", "CSC 103", "MATH 321", "CSC 211", "MATH 223", "SSCI 101"),
        ),
        (
            2024,
            "SPRG",
            ("ENGL 202", "CSC 204", "CSC 212", "CSC 221", "CSC 321", "HUMA 111"),
        ),
        (
            2024,
            "FALL",
            ("CSC 231", "CSC 306", "CSC 313", "CSC 331", "AIS 201", "SSCI 102"),
        ),
        (
            2025,
            "SPRG",
            ("CSC 341", "CSC 351", "CSC 471", "CSC 472", "CSEC 211", "CSC 291"),
        ),
        (
            2025,
            "FALL",
            (
                "CSC 333",
                "AIS 301",
                "CSC 422",
                "CSC 423",
                "CSC 424",
                "SSCI 301",
                "CSC 493",
            ),
        ),
        (2026, "SPRG", ("CSC 442", "CSC 391", "CSC 494", "CSC 426", "CSC 427")),
    )
    placement = {"ENGL 001", "ENGL 002", "ENGL 003", "MATH 120"}
    terms = []
    for year, season, codes in plan:
        attempts = [
            _a(code, grades.get(code, "P" if code in placement else None))
            for code in codes
            if code not in drop
        ]
        attempts.extend(extra.get((year, season), ()))
        terms.append(_t(year, season, *attempts))
    for (year, season), more in extra.items():
        if not any(t.year == year and t.season == season for t in terms):
            terms.append(_t(year, season, *more))
    return tuple(terms)


def _audit_student(
    key: str,
    student_id: int,
    full_name: str,
    edge_case: str,
    terms: tuple[TermSpec, ...],
) -> StudentSpec:
    return StudentSpec(
        key=key,
        student_id=student_id,
        full_name=full_name,
        previous_school="Cairo STEM School",
        program="Computer Science",
        major="Software Engineering",
        curriculum="CS25",
        department="ITCS",
        terms=terms,
        edge_case=_AUDIT_EDGE_CASE_PREFIX + edge_case,
    )


_AUDIT_STUDENT_SPECS: tuple[StudentSpec, ...] = (
    _audit_student(
        "salma_fawzy",
        990000049,
        "Salma Fawzy",
        "every SE-track requirement completed (satisfied, 138 of 138).",
        _salma_terms(),
    ),
    _audit_student(
        "khaled_mounir",
        990000050,
        "Khaled Mounir",
        "CSC 221 passed, then retaken and failed: the later F wins, so CSC 221 "
        "is missing (partial, 135 of 138).",
        _salma_terms(extra={(2025, "FALL"): (_a("CSC 221", "F"),)}),
    ),
    _audit_student(
        "dina_raouf",
        990000051,
        "Dina Raouf",
        "PHYS 101 by transfer (TR) and CSC 442 failed then passed: both count "
        "(satisfied, 138 of 138).",
        _salma_terms(
            grades={"PHYS 101": "TR"},
            extra={(2025, "FALL"): (_a("CSC 442", "F"),)},
        ),
    ),
    _audit_student(
        "hany_lotfy",
        990000052,
        "Hany Lotfy",
        "track electives CSC 424 (I), CSC 426 (WP) and CSC 427 (W) are not "
        "credited (partial, 129 of 138).",
        _salma_terms(grades={"CSC 424": "I", "CSC 426": "WP", "CSC 427": "W"}),
    ),
    _audit_student(
        "rana_samy",
        990000053,
        "Rana Samy",
        "CSC 426, CSC 427 and CSC 494 in progress: listed separately, not "
        "credited (partial, 129 of 138).",
        _salma_terms(
            drop=("CSC 426", "CSC 427", "CSC 494"),
            extra={
                (2026, "FALL"): (
                    _a("CSC 426", in_progress=True),
                    _a("CSC 427", in_progress=True),
                    _a("CSC 494", in_progress=True),
                )
            },
        ),
    ),
    _audit_student(
        "ziad_hamdy",
        990000054,
        "Ziad Hamdy",
        "placement course MATH 120 not on the transcript: Mathematics needs "
        "adviser review (review, 138 of 138).",
        _salma_terms(drop=("MATH 120",)),
    ),
    _audit_student(
        "nada_sabry",
        990000055,
        "Nada Sabry",
        "a third humanities course (HUMA 203) beyond the 6-credit pool is "
        "reported as unused (satisfied, 138 of 138).",
        _salma_terms(extra={(2026, "SPRG"): (_a("HUMA 203"),)}),
    ),
    StudentSpec(
        key="mariam_adly",
        student_id=990000056,
        full_name="Mariam Adly",
        previous_school="Giza International School",
        program="Business Administration",
        major="Business Administration",
        curriculum="BA25",
        department="BUSS",
        terms=(
            _t(2025, "FALL", _a("ECON 101"), _a("HUMA 101"), _a("PSYC 101")),
            _t(2026, "SPRG", _a("POLS 101"), _a("ARTS 101")),
        ),
        edge_case=_AUDIT_EDGE_CASE_PREFIX
        + "program with no degree plan: the audit answers plan_not_available.",
    ),
)

DEMO_STUDENT_SPECS = _expand_student_specs() + _AUDIT_STUDENT_SPECS
_EXTRA_STUDENT_SPECS = DEMO_STUDENT_SPECS[len(_BASE_STUDENT_SPECS) :]
_COHORT_CHAT_USER = {
    base.key: clone.key
    for base, clone in zip(
        _BASE_STUDENT_SPECS,
        _EXTRA_STUDENT_SPECS[: len(_BASE_STUDENT_SPECS)],
    )
}


# --------------------------------------------------------------------------- #
# Chat data
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class MessageTemplate:
    role: str
    content: str
    citations: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True)
class SessionTemplate:
    key: str
    user_key: str
    domain: str
    base: datetime
    messages: tuple[MessageTemplate, ...]


def _cite(document: str, article: str, page: int, chunk: str) -> dict[str, object]:
    return {
        "document": document,
        "article": article,
        "page": page,
        "chunk_id": chunk,
    }


_BI = "cs_new_bylaws_25.md"
_BASE_CHAT_SESSIONS: tuple[SessionTemplate, ...] = (
    SessionTemplate(
        key="layla_advising",
        user_key="layla_hassan",
        domain="advising",
        base=datetime(2026, 9, 15, 10, 0, tzinfo=UTC),
        messages=(
            MessageTemplate(
                "user",
                "I am taking CSC 221 and CSC 231 this term. Which courses can I "
                "register for next term?",
            ),
            MessageTemplate(
                "assistant",
                "You have completed CSC 103 and CSC 204. CSC 313 also needs "
                "CSC 212, so take CSC 212 before CSC 313. CSC 341 needs CSC 231, "
                "which you are taking now, so it becomes available after this term.",
                (
                    _cite(_BI, "Course Prerequisites", 27, f"{_BI}#0012"),
                    _cite(_BI, "Study Plan", 33, f"{_BI}#0041"),
                ),
            ),
            MessageTemplate("user", "Does CSC 425 need CSC 204?"),
            MessageTemplate(
                "assistant",
                "Yes. CSC 425 requires CSC 204 Data Structures and Algorithms. "
                "You passed CSC 204 in 2025FALL, so you meet that prerequisite.",
                (_cite(_BI, "Course Prerequisites", 27, f"{_BI}#0014"),),
            ),
            MessageTemplate("user", "Can I take CSC 333 next term?"),
            MessageTemplate(
                "assistant",
                "Not yet. CSC 333 needs CSC 221 and CSC 331. You have CSC 221 in "
                "progress and have not taken CSC 331, so plan CSC 331 first.",
                (_cite(_BI, "Course Prerequisites", 28, f"{_BI}#0018"),),
            ),
        ),
    ),
    SessionTemplate(
        key="omar_transfer",
        user_key="omar_farouk",
        domain="advising",
        base=datetime(2025, 2, 10, 9, 30, tzinfo=UTC),
        messages=(
            MessageTemplate(
                "user",
                "My transfer credits were recorded as TR. Do they count toward "
                "my GPA?",
            ),
            MessageTemplate(
                "assistant",
                "No. Transfer credit earns credits and can satisfy prerequisites, "
                "but TR has no quality points, is excluded from attempted credits "
                "and does not change your GPA.",
                (_cite(_BI, "Transfer Credit", 18, f"{_BI}#0021"),),
            ),
            MessageTemplate("user", "Can I take MATH 202 if MATH 113 transferred?"),
            MessageTemplate(
                "assistant",
                "Yes. The transferred MATH 113 satisfies the MATH 202 prerequisite "
                "because prerequisite checks use the course, not the grade mode.",
                (_cite(_BI, "Transfer Credit", 18, f"{_BI}#0022"),),
            ),
        ),
    ),
    SessionTemplate(
        key="sara_missing_prereq",
        user_key="sara_mansour",
        domain="advising",
        base=datetime(2025, 10, 3, 13, 15, tzinfo=UTC),
        messages=(
            MessageTemplate(
                "user",
                "I want to register for CSC 331. I have not taken MATH 202.",
            ),
            MessageTemplate(
                "assistant",
                "CSC 331 requires MATH 202. Because it is missing, the eligibility "
                "check marks you ineligible. Take MATH 202 first or ask an adviser "
                "to review a waiver.",
                (_cite(_BI, "Course Prerequisites", 28, f"{_BI}#0017"),),
            ),
            MessageTemplate("user", "Can I register anyway?"),
            MessageTemplate(
                "assistant",
                "Not automatically. The prerequisite is enforced by the advising "
                "flow; an adviser can review an exception if there is a documented "
                "reason.",
                (_cite(_BI, "Registration Rules", 21, f"{_BI}#0030"),),
            ),
        ),
    ),
    SessionTemplate(
        key="karim_internships",
        user_key="karim_nabil",
        domain="internships",
        base=datetime(2026, 9, 20, 16, 0, tzinfo=UTC),
        messages=(
            MessageTemplate(
                "user",
                "I am graduating this term. Where can I find internship deadlines?",
            ),
            MessageTemplate(
                "assistant",
                "The internships knowledge base lists the career fair and the "
                "application timeline. Start with the internship handbook and the "
                "career centre calendar.",
                (
                    _cite(
                        "internship_handbook_2025.md",
                        "Application Timeline",
                        7,
                        "internship_handbook_2025.md#0006",
                    ),
                ),
            ),
        ),
    ),
    SessionTemplate(
        key="nour_general",
        user_key="nour_el_sayed",
        domain="general",
        base=datetime(2026, 9, 5, 8, 45, tzinfo=UTC),
        messages=(
            MessageTemplate(
                "system",
                "You are the Smart Campus assistant. Answer with citations when "
                "the knowledge base supports the answer.",
            ),
            MessageTemplate("user", "What is the add/drop deadline this term?"),
            MessageTemplate(
                "assistant",
                "The academic calendar publishes the add/drop window before each "
                "term. Check the current calendar entry for the exact date.",
                (_cite(_BI, "Academic Calendar", 12, f"{_BI}#0009"),),
            ),
        ),
    ),
)

# (session key, zero-based message index) -> (rating, comment)
_BASE_FEEDBACK: dict[tuple[str, int], tuple[int, str | None]] = {
    ("layla_advising", 5): (1, "Clear and specific"),
    ("sara_missing_prereq", 3): (-1, "Did not explain the waiver route"),
    ("omar_transfer", 3): (1, "This answered my transfer question"),
}


def _duplicate_chat_sessions() -> tuple[SessionTemplate, ...]:
    """Replay the five base conversations for the second student cohort."""
    sessions = list(_BASE_CHAT_SESSIONS)
    for template in _BASE_CHAT_SESSIONS:
        sessions.append(
            replace(
                template,
                key=f"{template.key}_cohort2",
                user_key=_COHORT_CHAT_USER[template.user_key],
                base=template.base + timedelta(days=7),
            )
        )
    return tuple(sessions)


def _duplicate_feedback() -> dict[tuple[str, int], tuple[int, str | None]]:
    """Mirror the three feedback rows onto the duplicated conversations."""
    feedback = dict(_BASE_FEEDBACK)
    for (session_key, index), value in _BASE_FEEDBACK.items():
        feedback[(f"{session_key}_cohort2", index)] = value
    return feedback


_CHAT_SESSIONS = _duplicate_chat_sessions()
_FEEDBACK = _duplicate_feedback()

# Ten staff accounts: two original roles plus eight faculty/admin reviewers.
_DEMO_STAFF: tuple[tuple[str, str, str | None], ...] = (
    ("dr.mona", "faculty", "ITCS"),
    ("admin", "admin", None),
    ("dr.samir", "faculty", "ITCS"),
    ("dr.hala", "faculty", "ITCS"),
    ("dr.nadia", "faculty", "ITCS"),
    ("dr.tarek", "faculty", "ECEN"),
    ("dr.rania", "faculty", "MATH"),
    ("advisor.ahmed", "faculty", "ITCS"),
    ("registrar", "admin", None),
    ("career.office", "admin", None),
)


def demo_email(key: str) -> str:
    """Return the stable demo email for a student or staff key."""
    return f"{key.replace('_', '.')}@{DEMO_EMAIL_DOMAIN}"


def demo_catalog() -> dict[str, CatalogCourse]:
    """Build a synthetic catalog for dry runs and pure tests."""
    return {
        course.code: CatalogCourse(
            course_id=index,
            code=course.code,
            title=course.title,
            credits=course.credits,
        )
        for index, course in enumerate(DEMO_COURSES, start=1)
    }


def _default_grade_scale() -> dict[str, GradeInfo]:
    """Mirror R001_grade_scale.sql for dry runs (no database needed)."""
    points = {
        "A+": "4.00",
        "A": "4.00",
        "A-": "3.70",
        "B+": "3.30",
        "B": "3.00",
        "B-": "2.70",
        "C+": "2.30",
        "C": "2.00",
        "C-": "1.70",
        "D+": "1.30",
        "D": "1.00",
        "F": "0.00",
        "WF": "0.00",
    }
    scale = {
        grade: GradeInfo(Decimal(value), True, grade not in {"F", "WF"})
        for grade, value in points.items()
    }
    for grade in ("P", "TR"):
        scale[grade] = GradeInfo(None, False, True)
    for grade in ("W", "WP", "I", "INC"):
        scale[grade] = GradeInfo(None, False, False)
    return scale


_GRADE_POOL = (
    "A",
    "A",
    "A-",
    "A-",
    "B+",
    "B+",
    "B",
    "B",
    "B-",
    "C+",
    "C",
)


# --------------------------------------------------------------------------- #
# Dataset builder
# --------------------------------------------------------------------------- #
def build_demo_dataset(
    catalog: Mapping[str, CatalogCourse] | None = None,
    grade_scale: Mapping[str, GradeInfo] | None = None,
) -> DemoDataset:
    """Build the complete synthetic dataset deterministically.

    ``catalog`` maps a course code to its database identity and credit value.
    When omitted, :func:`demo_catalog` and the standard 4.0 grade scale are used,
    which makes the generator usable without a database.
    """
    catalog = catalog or demo_catalog()
    grade_scale = grade_scale or _default_grade_scale()

    for code in DEMO_COURSE_BY_CODE:
        if code not in catalog:
            raise ValueError(f"demo course {code!r} is missing from the catalog")

    available_grades = tuple(g for g in _GRADE_POOL if g in grade_scale)
    if not available_grades:
        raise ValueError("grade_scale contains none of the demo letter grades")

    students: list[StudentRecord] = []
    terms: dict[str, TermRecord] = {}
    enrollments: list[EnrollmentRecord] = []
    users: list[UserRecord] = []

    for spec in DEMO_STUDENT_SPECS:
        first = spec.terms[0]
        created_at = datetime(first.year, 8, 15, tzinfo=UTC)
        students.append(
            StudentRecord(
                student_id=spec.student_id,
                full_name=spec.full_name,
                previous_school=spec.previous_school,
                program=spec.program,
                major=spec.major,
                degree_awarded=spec.degree_awarded,
                curriculum=spec.curriculum,
                department=spec.department,
                created_at=created_at,
            )
        )
        users.append(
            UserRecord(
                id=uuid.uuid5(_NAMESPACE, f"user:{demo_email(spec.key)}"),
                email=demo_email(spec.key),
                role="student",
                faculty=spec.department,
                created_at=created_at,
                student_id=spec.student_id,
            )
        )

        rng = random.Random(f"{DEMO_SEED}:grades:{spec.key}")
        sequence = 0
        for term_spec in spec.terms:
            term = term_for(term_spec.year, term_spec.season)
            terms[term.term_id] = TermRecord(
                term_id=term.term_id,
                academic_year=term.academic_year,
                season=term.season,
                term_order=term.term_order,
            )
            for attempt in term_spec.attempts:
                course = catalog.get(attempt.code)
                if course is None:
                    raise ValueError(
                        f"{spec.key}: course {attempt.code!r} is not in the catalog"
                    )
                if attempt.in_progress and attempt.grade is not None:
                    raise ValueError(
                        f"{spec.key}: {attempt.code} cannot be both graded and "
                        "in progress"
                    )
                if attempt.in_progress:
                    grade: str | None = None
                elif attempt.grade is not None:
                    grade = attempt.grade
                else:
                    grade = rng.choice(available_grades)

                if grade is not None and grade not in grade_scale:
                    raise ValueError(
                        f"{spec.key}: grade {grade!r} is missing from grade_scale"
                    )

                enrollments.append(
                    EnrollmentRecord(
                        student_id=spec.student_id,
                        term_id=term.term_id,
                        term_order=term.term_order,
                        course_id=course.course_id,
                        course_code=attempt.code,
                        sub_type="LECT",
                        section=attempt.section,
                        curriculum=spec.curriculum,
                        department=spec.department,
                        credits=course.credits,
                        grade=grade,
                        sequence=sequence,
                    )
                )
                sequence += 1

    for email_key, role, faculty in _DEMO_STAFF:
        users.append(
            UserRecord(
                id=uuid.uuid5(_NAMESPACE, f"user:{demo_email(email_key)}"),
                email=demo_email(email_key),
                role=role,
                faculty=faculty,
                created_at=datetime(2022, 8, 1, tzinfo=UTC),
            )
        )

    summaries = _compute_term_summaries(enrollments, grade_scale)
    chat_sessions, chat_messages, feedback = _build_chat_dataset(users)

    return DemoDataset(
        students=tuple(students),
        terms=tuple(terms[t] for t in sorted(terms)),
        enrollments=tuple(enrollments),
        term_summaries=tuple(summaries),
        users=tuple(users),
        chat_sessions=tuple(chat_sessions),
        chat_messages=tuple(chat_messages),
        message_feedback=tuple(feedback),
    )


# --------------------------------------------------------------------------- #
# GPA / term summaries (mirrors R002_views.sql)
# --------------------------------------------------------------------------- #
@dataclass
class _ComputedRow:
    enrollment: EnrollmentRecord
    counts_in_gpa: bool
    is_passing: bool
    is_transfer: bool
    quality_points: Decimal
    credits_earned: Decimal
    superseded_at: int | None = None


def _round_gpa(quality_points: Decimal, credits: Decimal) -> Decimal | None:
    if credits <= ZERO:
        return None
    return (quality_points / credits).quantize(CENT, rounding=ROUND_HALF_UP)


def _as_of(row: _ComputedRow, term_order: int) -> bool:
    """True when the attempt still counts in the cumulative figures at a term."""
    return row.superseded_at is None or row.superseded_at > term_order


def _compute_term_summaries(
    enrollments: Sequence[EnrollmentRecord],
    grade_scale: Mapping[str, GradeInfo],
) -> list[TermSummaryRecord]:
    """Recompute term and cumulative figures exactly like ``v_term_gpa``."""
    computed: list[_ComputedRow] = []
    for enrollment in enrollments:
        info = grade_scale.get(enrollment.grade) if enrollment.grade else None
        counts = bool(info and info.counts_in_gpa)
        passing = bool(info and info.is_passing)
        is_transfer = enrollment.grade == "TR"
        points = (
            enrollment.credits * info.quality_points
            if info is not None and counts and info.quality_points is not None
            else ZERO
        )
        earned = enrollment.credits if passing else ZERO
        computed.append(
            _ComputedRow(
                enrollment=enrollment,
                counts_in_gpa=counts,
                is_passing=passing,
                is_transfer=is_transfer,
                quality_points=points,
                credits_earned=earned,
            )
        )

    # Repeat replacement is per (student, course, component). The views order
    # attempts by (term_order, enrollment_id); sequence preserves that order
    # before the database has assigned enrollment ids.
    groups: dict[tuple[int, int, str], list[_ComputedRow]] = {}
    for row in computed:
        e = row.enrollment
        groups.setdefault((e.student_id, e.course_id, e.sub_type), []).append(row)
    for group in groups.values():
        group.sort(key=lambda r: (r.enrollment.term_order, r.enrollment.sequence))
        next_gpa_term: int | None = None
        for row in reversed(group):
            if next_gpa_term is not None:
                row.superseded_at = next_gpa_term
            if row.counts_in_gpa:
                next_gpa_term = row.enrollment.term_order

    by_student: dict[int, list[_ComputedRow]] = {}
    for row in computed:
        by_student.setdefault(row.enrollment.student_id, []).append(row)

    summaries: list[TermSummaryRecord] = []
    for student_id, rows in by_student.items():
        rows.sort(key=lambda r: (r.enrollment.term_order, r.enrollment.sequence))
        term_orders = sorted({r.enrollment.term_order for r in rows})
        for term_order in term_orders:
            term_rows = [r for r in rows if r.enrollment.term_order == term_order]
            cumulative_rows = [r for r in rows if r.enrollment.term_order <= term_order]
            term_id = term_rows[0].enrollment.term_id

            attempted = sum(
                (r.enrollment.credits for r in term_rows if not r.is_transfer), ZERO
            )
            earned = sum(
                (r.credits_earned for r in term_rows if _as_of(r, term_order)), ZERO
            )
            gpa_credits = sum(
                (
                    r.enrollment.credits
                    for r in term_rows
                    if r.counts_in_gpa and _as_of(r, term_order)
                ),
                ZERO,
            )
            qp = sum(
                (
                    r.quality_points
                    for r in term_rows
                    if r.counts_in_gpa and _as_of(r, term_order)
                ),
                ZERO,
            )
            transfer_credits = sum(
                (
                    r.credits_earned
                    for r in term_rows
                    if r.is_transfer and _as_of(r, term_order)
                ),
                ZERO,
            )

            cum_attempted = sum(
                (r.enrollment.credits for r in cumulative_rows if not r.is_transfer),
                ZERO,
            )
            cum_earned = sum(
                (r.credits_earned for r in cumulative_rows if _as_of(r, term_order)),
                ZERO,
            )
            cum_gpa_credits = sum(
                (
                    r.enrollment.credits
                    for r in cumulative_rows
                    if r.counts_in_gpa and _as_of(r, term_order)
                ),
                ZERO,
            )
            cum_qp = sum(
                (
                    r.quality_points
                    for r in cumulative_rows
                    if r.counts_in_gpa and _as_of(r, term_order)
                ),
                ZERO,
            )
            cum_transfer = sum(
                (
                    r.credits_earned
                    for r in cumulative_rows
                    if r.is_transfer and _as_of(r, term_order)
                ),
                ZERO,
            )

            summaries.append(
                TermSummaryRecord(
                    student_id=student_id,
                    term_id=term_id,
                    attempted_credits=attempted,
                    earned_credits=earned,
                    total_credits=earned,
                    gpa_credits=gpa_credits,
                    transfer_credits=transfer_credits,
                    quality_points=qp,
                    term_gpa=_round_gpa(qp, gpa_credits),
                    cum_attempted_credits=cum_attempted,
                    cum_earned_credits=cum_earned,
                    cum_total_credits=cum_earned,
                    cum_gpa_credits=cum_gpa_credits,
                    cum_transfer_credits=cum_transfer,
                    cum_quality_points=cum_qp,
                    cum_gpa=_round_gpa(cum_qp, cum_gpa_credits),
                )
            )

    summaries.sort(key=lambda s: (s.student_id, s.term_id))
    return summaries


# --------------------------------------------------------------------------- #
# Chat sessions and messages
# --------------------------------------------------------------------------- #
def _build_chat_dataset(
    users: Sequence[UserRecord],
) -> tuple[
    list[ChatSessionRecord],
    list[ChatMessageRecord],
    list[FeedbackRecord],
]:
    by_email = {user.email: user for user in users}
    sessions: list[ChatSessionRecord] = []
    messages: list[ChatMessageRecord] = []
    feedback: list[FeedbackRecord] = []
    messages_by_key: dict[tuple[str, int], ChatMessageRecord] = {}

    for template in _CHAT_SESSIONS:
        user = by_email.get(demo_email(template.user_key))
        if user is None:
            raise ValueError(f"chat user {template.user_key!r} has no user record")
        session_id = uuid.uuid5(_NAMESPACE, f"session:{template.key}")
        session_messages: list[ChatMessageRecord] = []
        for index, message in enumerate(template.messages):
            created_at = template.base + timedelta(minutes=index * 3)
            rng = random.Random(f"{DEMO_SEED}:chat:{template.key}:{index}")
            if message.role == "assistant":
                prompt_version: str | None = "demo-answer-v1"
                token_count: int | None = max(1, len(message.content.split()))
                latency_ms: int | None = rng.randint(220, 950)
            elif message.role == "system":
                prompt_version = "demo-system-v1"
                token_count = max(1, len(message.content.split()))
                latency_ms = None
            else:
                prompt_version = None
                token_count = max(1, len(message.content.split()))
                latency_ms = None
            record = ChatMessageRecord(
                id=uuid.uuid5(_NAMESPACE, f"message:{template.key}:{index}"),
                session_id=session_id,
                role=message.role,
                content=message.content,
                citations=tuple(message.citations),
                prompt_version=prompt_version,
                token_count=token_count,
                latency_ms=latency_ms,
                created_at=created_at,
            )
            session_messages.append(record)
            messages.append(record)
            messages_by_key[(template.key, index)] = record
        if not session_messages:
            raise ValueError(f"chat session {template.key!r} has no messages")
        sessions.append(
            ChatSessionRecord(
                id=session_id,
                user_email=user.email,
                domain=template.domain,
                created_at=template.base,
                last_message_at=session_messages[-1].created_at,
            )
        )

    for (session_key, index), (rating, comment) in sorted(_FEEDBACK.items()):
        feedback_message = messages_by_key.get((session_key, index))
        if feedback_message is None:
            raise ValueError(
                f"feedback points at missing message {session_key}:{index}"
            )
        if feedback_message.role != "assistant":
            raise ValueError(
                f"feedback must point at an assistant message: {session_key}"
            )
        feedback.append(
            FeedbackRecord(
                message_id=feedback_message.id,
                rating=rating,
                comment=comment,
                created_at=feedback_message.created_at + timedelta(minutes=1),
            )
        )

    return sessions, messages, feedback
