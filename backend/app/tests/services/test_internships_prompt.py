"""Format contract, section inference, and citation grounding tests for Task 3.3 (Internships RAG).

Uses ``FakeLLMClient`` only (never calls a real LLM or network) and covers:
- Ordered, line-anchored internship section inference (including Page 6 bullet regression).
- ``Citation.from_chunk`` domain dispatch for ``internships`` vs ``advising`` chunks.
- Context block formatting with traceable ``chunk_id``, ``source``, ``section``, and ``pages``.
- Bilingual (Arabic/English) few-shot examples, history filtering, and ``PlaceholderPromptBuilder``.
- End-to-end ``DefaultChatOrchestrator`` integration and 10 bilingual internship eval cases.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Optional, Sequence, cast

import pytest

from app.db.chat_repository import InMemoryChatRepository
from app.llm.base import ChatMessage
from app.llm.fake import FakeLLMClient
from app.prompts.advising import ADVISING_PROMPT_VERSION, ADVISING_SYSTEM_INSTRUCTIONS
from app.prompts.chat_placeholder import (
    FALLBACK_NOT_FOUND_AR,
    FALLBACK_NOT_FOUND_EN,
    PLACEHOLDER_PROMPT_VERSION,
    PLACEHOLDER_SYSTEM_INSTRUCTIONS,
)
from app.prompts.internships import (
    INTERNSHIPS_FEW_SHOT_EXAMPLES,
    INTERNSHIPS_PROMPT_VERSION,
    INTERNSHIPS_SYSTEM_INSTRUCTIONS,
    InternshipsPromptBuilder,
    build_internships_system_prompt,
    format_internships_context_blocks,
    infer_internships_chunk_section,
)
from app.schemas.chat import Citation
from app.services.chat.defaults import PassthroughRouter, PlaceholderPromptBuilder
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import (
    ChatTurnInput,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.retrieval import RetrievedChunk


@dataclass(frozen=True)
class InternshipsEvalCase:
    """One test case from the 10-question internships evaluation benchmark."""

    question: str
    chunks: tuple[RetrievedChunk, ...]
    expected_answer: str
    allowed_courses: frozenset[str]
    allowed_phases: frozenset[str]
    is_abstention: bool = False


@dataclass
class _DuckTypedChunkStub:
    """Duck-typed stub exposing ``section_hierarchy`` and ``page_numbers``."""

    chunk_id: str
    content: str
    source_file: str
    section: Optional[str] = None
    section_hierarchy: Any = None
    page_numbers: Any = None
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    score: float = 0.90
    language: Optional[str] = "en"
    domain: Optional[str] = "internships"


_COURSE_CODE_RE = re.compile(r"\b(?:COMM|CSCI|AIS|BMD)\s*\d{3}\b", re.IGNORECASE)
_PHASE_EN_RE = re.compile(r"\bPhase\s+([1-9])\b", re.IGNORECASE)
_PHASE_AR_RE = re.compile(r"المرحلة\s+(الأولى|الثانية|الثالثة|[1-9])")
_AR_PHASE_MAP = {
    "الأولى": "1",
    "الثانية": "2",
    "الثالثة": "3",
}


def _extract_courses(text: str) -> set[str]:
    """Return normalized uppercase course codes without internal spaces."""
    return {
        re.sub(r"\s+", "", match.group(0)).upper()
        for match in _COURSE_CODE_RE.finditer(text)
    }


def _extract_phases(text: str) -> set[str]:
    """Return normalized phase numbers (``'1'``, ``'2'``, ``'3'``, ...) mentioned in ``text``."""
    phases = {match.group(1) for match in _PHASE_EN_RE.finditer(text)}
    for match in _PHASE_AR_RE.finditer(text):
        token = match.group(1)
        phases.add(_AR_PHASE_MAP.get(token, token))
    return phases


def _chunk(
    chunk_id: str,
    content: str,
    *,
    source_file: str = "internships_guidelines_v10.md",
    section: str | None = None,
    page_start: int | None = 4,
    page_end: int | None = 4,
    language: str = "en",
    department: str | None = "ITCS",
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        content=content,
        source_file=source_file,
        section=section,
        score=0.93,
        language=language,
        domain="internships",
        department=department,
        academic_year="2024-2025",
        chunk_index=0,
        page_start=page_start,
        page_end=page_end,
    )


INTERNSHIPS_10_TEST_CASES: tuple[InternshipsEvalCase, ...] = (
    # 1. Industrial training duration & post-training reports (English)
    InternshipsEvalCase(
        question="What are the duration and report requirements for an Industrial Training internship?",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0001",
                "## 1. Industrial Training\n"
                "Students are required to spend around a full month (5 days/week) or two months "
                "of non-lecture time on their internship depending on the course. Students should "
                "submit a report after the training. The intern supervisor is also required to submit "
                "an evaluation report for the student.",
                page_start=4,
                page_end=4,
            ),
        ),
        expected_answer=(
            "According to `internships_guidelines_v10.md` (**section: 1. Industrial Training**, "
            "page 4) [1], students must spend around **one full month (5 days/week)** or **two "
            "months** of non-lecture time depending on the course, and after training both the "
            "student report and the intern supervisor's evaluation report must be submitted [1]."
        ),
        allowed_courses=frozenset(),
        allowed_phases=frozenset(),
    ),
    # 2. Research internship duration & supervisor evaluation (Arabic)
    InternshipsEvalCase(
        question="ما هي المدة المطلوبة للتدريب البحثي وما هي التقارير المطلوبة بعد انتهائه؟",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0002",
                "## 2. Research Internship\n"
                "Students must allocate one to two months for research internships, tailored "
                "to specific course demands.",
                page_start=4,
                page_end=4,
            ),
            _chunk(
                "internships_guidelines_v10.md#0006",
                "Phase 2: After training – Submitting Reports\n"
                "2. Research Internship:\n"
                "- Intern supervisor's evaluation report for research internship (signed)\n"
                "- Student's report",
                page_start=5,
                page_end=5,
            ),
        ),
        expected_answer=(
            "وفقاً لوثيقة `internships_guidelines_v10.md` (**قسم: 2. Research Internship**، "
            "صفحة 4) [1]، يجب تخصيص **شهر إلى شهرين** للتدريب البحثي وفقاً لمتطلبات المقرر [1]. "
            "وبحسب **Phase 2: After training – Submitting Reports** (صفحة 5) [2]، يجب بعد "
            "الانتهاء تقديم تقرير تقييم المشرف على التدريب البحثي (موقّعاً) وتقرير الطالب [2]."
        ),
        allowed_courses=frozenset(),
        allowed_phases=frozenset({"2"}),
    ),
    # 3. COMM401 and CSCI490 external courses hours (English)
    InternshipsEvalCase(
        question="How many external course hours are required for COMM401 and CSCI490?",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0003",
                "## 3. External Courses Enrollment\n"
                "Computer Science Program (COMM401 and CSCI490):\n"
                "- Students are required to commit around 120 hours for COMM401 course and "
                "80 hours for CSCI490 course when enrolling in external courses like those "
                "provided by Udacity, Coursera, or Udemy.\n"
                "- A certificate of course completion must be submitted as proof of enrollment "
                "and accomplishment.",
                page_start=4,
                page_end=4,
            ),
        ),
        expected_answer=(
            "According to `internships_guidelines_v10.md` (**section: 3. External Courses Enrollment**, "
            "page 4) [1], Computer Science students taking external courses (such as Udacity, Coursera, "
            "or Udemy) must commit around **120 hours** for **COMM401** and **80 hours** for "
            "**CSCI490**, and submit a **certificate of course completion** [1]."
        ),
        allowed_courses=frozenset({"COMM401", "CSCI490"}),
        allowed_phases=frozenset(),
    ),
    # 4. BMD490 external course hours & certificate (Arabic)
    InternshipsEvalCase(
        question="كم عدد الساعات المطلوبة لمقرر BMD490 عند اختيار الدورات الخارجية؟",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0004",
                "Biomedical Informatics Program (BMD490):\n"
                "- For the BMD490 course, students are expected to invest around 120 hours in "
                "external courses such as those offered by Udacity, Coursera, or Udemy.\n"
                "- The certificate of completion for the enrolled course must be provided.",
                page_start=4,
                page_end=4,
            ),
        ),
        expected_answer=(
            "وفقاً لوثيقة `internships_guidelines_v10.md` (**قسم: Biomedical Informatics Program "
            "(BMD490)**، صفحة 4) [1]، يُتوقع من طلاب مقرر **BMD490** إتمام نحو **120 ساعة** "
            "في الدورات الخارجية (مثل Udacity أو Coursera أو Udemy) مع تقديم شهادة إتمام الدورة [1]."
        ),
        allowed_courses=frozenset({"BMD490"}),
        allowed_phases=frozenset(),
    ),
    # 5. AIS390 & AIS490 "not both as courses" rule (English)
    InternshipsEvalCase(
        question="Can an AI student take both AIS390 and AIS490 as external online courses?",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0005",
                "Artificial Intelligence Program (AIS390 and AIS490):\n"
                "- Students have the flexibility to choose between AIS390 or AIS490 as courses, "
                "with the other serving as a practical industrial internship. (Not both of them "
                "can be taken as courses)\n"
                "- For AIS390 or AIS490, students must commit about 80 hours when enrolling in "
                "external courses like those provided by Udacity, Coursera, or Udemy.\n"
                "- Submitting the certificate of completion for the course or internship is mandatory.",
                page_start=4,
                page_end=4,
            ),
        ),
        expected_answer=(
            "No. According to `internships_guidelines_v10.md` (**section: Artificial Intelligence "
            "Program (AIS390 and AIS490)**, page 4) [1], students may choose either **AIS390** or "
            "**AIS490** as external courses (around **80 hours**), while the other must be completed "
            "as a practical industrial internship—not both as courses [1]."
        ),
        allowed_courses=frozenset({"AIS390", "AIS490"}),
        allowed_phases=frozenset(),
    ),
    # 6. Phase 1 before-training approval workflow (Arabic)
    InternshipsEvalCase(
        question="ما هي خطوات الحصول على الموافقة قبل بدء التدريب في المرحلة الأولى؟",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0006",
                "Phase 1: Before Training – Request for internship Approval\n"
                "1. Fill out the initial request form template (based on your training type "
                "Industrial/Research/Course). It should be signed, either live or digitally, by your "
                "supervisor in the case of industrial and research internships.\n"
                "2. Submit the signed form through the designated online submission system for "
                "approval by the ITCS Training & Internship Committee [Link].\n"
                "3. Once approved, you can proceed with your training.",
                page_start=5,
                page_end=5,
            ),
        ),
        expected_answer=(
            "بحسب `internships_guidelines_v10.md` (**Phase 1: Before Training – Request for "
            "internship Approval**، صفحة 5) [1]، تشمل المرحلة الأولى تعبئة نموذج الطلب المبدئي "
            "حسب نوع التدريب (مع توقيع المشرف حياً أو رقمياً في حالتي التدريب الصناعي والبحثي)، ثم "
            "رفعه عبر نظام التقديم الإلكتروني لاعتماده من لجنة التدريب (ITCS)، وبعد الموافقة يمكن "
            "البدء بالتدريب [1]."
        ),
        allowed_courses=frozenset(),
        allowed_phases=frozenset({"1"}),
    ),
    # 7. Phase 2 required reports across all 3 tracks (English)
    InternshipsEvalCase(
        question="What files must be submitted after training for Industrial, Research, and External Course tracks?",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0007",
                "Phase 2: After training – Submitting Reports\n"
                "Required files for submission:\n"
                "1. For Industrial Training:\n"
                "- Intern supervisor's evaluation report for industrial training (signed and stamped)\n"
                "- Student's report\n"
                "2. Research Internship:\n"
                "- Intern supervisor's evaluation report for research internship (signed)\n"
                "- Student's report\n"
                "3. External Course enrollment as an internship:\n"
                "- Statement of Accomplishment/ Course Certificate\n"
                "- Student's report",
                page_start=5,
                page_end=5,
            ),
        ),
        expected_answer=(
            "According to `internships_guidelines_v10.md` (**Phase 2: After training – Submitting "
            "Reports**, page 5) [1], all tracks require the **Student's report** plus track-specific "
            "proof: Industrial Training requires a **signed and stamped** intern supervisor evaluation "
            "report; Research Internship requires a **signed** intern supervisor evaluation report; "
            "and External Course enrollment requires a **Statement of Accomplishment / Course "
            "Certificate** [1]."
        ),
        allowed_courses=frozenset(),
        allowed_phases=frozenset({"2"}),
    ),
    # 8. Phase 3 presentation slot & committee evaluation (Arabic)
    InternshipsEvalCase(
        question="كم مدة العرض التقديمي أمام اللجنة ومتى يتم تقييم التدريب؟",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0008",
                "Phase 3: Presentation\n"
                "You will be informed of the date when you will present your progress in front of a "
                "committee from the ITCS Faculty. The committee will evaluate your reports and "
                "progress at the end of the semester in which you registered the course.\n"
                "You will have a 15-minute time slot to present your internship work.",
                page_start=5,
                page_end=5,
            ),
        ),
        expected_answer=(
            "وفقاً لوثيقة `internships_guidelines_v10.md` (**Phase 3: Presentation**، صفحة 5) [1]، "
            "يُمنح الطالب **15 دقيقة** لتقديم عرضه أمام لجنة من أعضاء هيئة التدريس بكلية ITCS، "
            "وتقيّم اللجنة التقارير والتقدم في نهاية الفصل الدراسي الذي سُجّل فيه المقرر [1]."
        ),
        allowed_courses=frozenset(),
        allowed_phases=frozenset({"3"}),
    ),
    # 9. Course credit hours and duration table (English)
    InternshipsEvalCase(
        question="What are the credit hours and durations for CS, AI, and BMD internship courses?",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0009",
                "A. Computer Science Internships\n"
                "| COMM401- Internship and Service Learning | 3 Cr | 1 month |\n"
                "| CSCI490 - Industrial/Research Training | 2 Cr | 2 months |\n"
                "B. Artificial Intelligence Internships\n"
                "| AIS390 - Industrial/Research Training I | 2 Cr | 1 month |\n"
                "| AIS490 - Industrial/Research Training II | 2 Cr | 1 month |\n"
                "C. Biomedical Informatics\n"
                "| BMD490 - Industrial/Research Training I | 2 Cr | 2 months |",
                page_start=6,
                page_end=6,
            ),
        ),
        expected_answer=(
            "According to `internships_guidelines_v10.md` (**section: A. Computer Science "
            "Internships**, page 6) [1]: **COMM401** is **3 Cr / 1 month** and **CSCI490** is "
            "**2 Cr / 2 months**; in AI, **AIS390** and **AIS490** are each **2 Cr / 1 month**; "
            "and in Biomedical Informatics, **BMD490** is **2 Cr / 2 months** [1]."
        ),
        allowed_courses=frozenset({"COMM401", "CSCI490", "AIS390", "AIS490", "BMD490"}),
        allowed_phases=frozenset(),
    ),
    # 10. Out-of-scope abstention (exact portal URL & stipend) (English)
    InternshipsEvalCase(
        question="What is the exact URL to upload internship forms and the minimum monthly stipend?",
        chunks=(
            _chunk(
                "internships_guidelines_v10.md#0006",
                "Phase 1: Before Training – Request for internship Approval\n"
                "2. Submit the signed form through the designated online submission system for "
                "approval by the ITCS Training & Internship Committee [Link].",
                page_start=5,
                page_end=5,
            ),
        ),
        expected_answer=(
            "The available internship guidelines do not contain the exact submission portal URL "
            "or any stipend requirement (`internships_guidelines_v10.md`, **Phase 1: Before Training "
            "– Request for internship Approval**, page 5 [1], only displays `[Link]`)."
        ),
        allowed_courses=frozenset(),
        allowed_phases=frozenset({"1"}),
        is_abstention=True,
    ),
)


class _CannedInternshipsRetriever:
    """In-memory :class:`ContextRetriever` returning canned chunks for tests."""

    def __init__(self, chunks: Sequence[RetrievedChunk]) -> None:
        self._chunks = list(chunks)

    async def retrieve(
        self,
        query: str,
        decision: RoutingDecision,
        filters: RetrievalFilters,
    ) -> list[RetrievedChunk]:
        _ = (query, decision, filters)
        return list(self._chunks)


def test_internships_section_inference_precedence_and_regression() -> None:
    """Verify ordered line-anchored heading inference and Page 6 bullet regression."""
    explicit_chunk = _chunk(
        "internships_guidelines_v10.md#0001",
        "Some body text",
        section="Explicit Section Override",
    )
    assert infer_internships_chunk_section(explicit_chunk) == "Explicit Section Override"

    # Duck-typed stub exercises section_hierarchy (sequence + str) and page_numbers
    seq_hierarchy_stub = cast(
        RetrievedChunk,
        _DuckTypedChunkStub(
            chunk_id="internships_guidelines_v10.md#h1",
            content="Body without markdown heading",
            source_file="internships_guidelines_v10.md",
            section=None,
            section_hierarchy=["Specific Guidelines", "1. Industrial Training"],
            page_numbers=[4, 5],
        ),
    )
    assert (
        infer_internships_chunk_section(seq_hierarchy_stub)
        == "Specific Guidelines > 1. Industrial Training"
    )
    formatted_stub = format_internships_context_blocks([seq_hierarchy_stub])
    assert (
        "[1] chunk_id=internships_guidelines_v10.md#h1 | "
        "source=internships_guidelines_v10.md | "
        "section=Specific Guidelines > 1. Industrial Training | pages=4, 5"
    ) in formatted_stub

    str_hierarchy_stub = cast(
        RetrievedChunk,
        _DuckTypedChunkStub(
            chunk_id="internships_guidelines_v10.md#h2",
            content="Body",
            source_file="internships_guidelines_v10.md",
            section_hierarchy="  External Courses  ",
            page_numbers=[4],
        ),
    )
    assert infer_internships_chunk_section(str_hierarchy_stub) == "External Courses"

    md_chunk = _chunk(
        "internships_guidelines_v10.md#0003",
        "<!-- Page 4 -->\n\n## 3. External Courses Enrollment\nDetails here.",
    )
    assert infer_internships_chunk_section(md_chunk) == "3. External Courses Enrollment"

    phase_chunk = _chunk(
        "internships_guidelines_v10.md#0007",
        "Phase 2: After training – Submitting Reports\nRequired files for submission:",
        page_start=5,
        page_end=5,
    )
    assert (
        infer_internships_chunk_section(phase_chunk)
        == "Phase 2: After training – Submitting Reports"
    )

    track_chunk = _chunk(
        "internships_guidelines_v10.md#0009",
        "A. Computer Science Internships\n| COMM401 | 3 Cr | 1 month |",
        page_start=6,
        page_end=6,
    )
    assert infer_internships_chunk_section(track_chunk) == "A. Computer Science Internships"

    program_chunk = _chunk(
        "internships_guidelines_v10.md#0004",
        "Computer Science Program (COMM401 and CSCI490):\n- 120 hours for COMM401.",
        page_start=4,
        page_end=4,
    )
    assert (
        infer_internships_chunk_section(program_chunk)
        == "Computer Science Program (COMM401 and CSCI490)"
    )

    # Precedence: markdown / phase headings must beat generic page headers
    precedence_md = _chunk(
        "internships_guidelines_v10.md#0010",
        "Specific Guidelines\n\n## 1. Industrial Training\nSpend a full month.",
    )
    assert infer_internships_chunk_section(precedence_md) == "1. Industrial Training"

    precedence_phase = _chunk(
        "internships_guidelines_v10.md#0011",
        "General Instructions for Students\n"
        "Phase 1: Before Training – Request for internship Approval\n1. Fill out...",
        page_start=5,
        page_end=5,
    )
    assert (
        infer_internships_chunk_section(precedence_phase)
        == "Phase 1: Before Training – Request for internship Approval"
    )

    # Top-level standalone heading matches, but Page 6 bullet must NOT false-match
    standalone_intro = _chunk(
        "internships_guidelines_v10.md#0000",
        "Introduction\nNile University undergraduate students are required...",
        page_start=3,
        page_end=3,
    )
    assert infer_internships_chunk_section(standalone_intro) == "Introduction"

    page6_bullet = _chunk(
        "internships_guidelines_v10.md#0012",
        "- A screenshot of the approved/signed request.\n"
        "- Introduction to the internship and brief overview.\n"
        "- Description of the organization/project.",
        page_start=6,
        page_end=6,
    )
    assert infer_internships_chunk_section(page6_bullet) is None
    formatted_bullet = format_internships_context_blocks([page6_bullet])
    assert (
        "[1] chunk_id=internships_guidelines_v10.md#0012 | "
        "source=internships_guidelines_v10.md | section=N/A | pages=6"
    ) in formatted_bullet

    assert format_internships_context_blocks([]) == "Context:\n(none)"


def test_citation_from_chunk_dispatches_internships_section_inference() -> None:
    """Citation.from_chunk must resolve internship Phase/Track headings when section is None."""
    phase_chunk = _chunk(
        "internships_guidelines_v10.md#0006",
        "Phase 1: Before Training – Request for internship Approval\n"
        "1. Fill out the initial request form template.",
        page_start=5,
        page_end=5,
    )
    phase_citation = Citation.from_chunk(1, phase_chunk)
    assert (
        phase_citation.section
        == "Phase 1: Before Training – Request for internship Approval"
    )
    assert phase_citation.page_numbers == [5]

    track_chunk = _chunk(
        "internships_guidelines_v10.md#0009",
        "A. Computer Science Internships\n| Course | Credits | Duration |",
        page_start=6,
        page_end=6,
    )
    track_citation = Citation.from_chunk(2, track_chunk)
    assert track_citation.section == "A. Computer Science Internships"

    # Advising domain continues to use advising.infer_chunk_section
    advising_chunk = RetrievedChunk(
        chunk_id="bylaws_2025_shared_front.md#0018",
        content="## مادة )10(: شروط التسجيل\nالحد الأقصى 21 ساعة معتمدة.",
        source_file="bylaws_2025_shared_front.md",
        section=None,
        score=0.91,
        language="ar",
        domain="advising",
        page_start=9,
        page_end=9,
    )
    advising_citation = Citation.from_chunk(1, advising_chunk)
    assert advising_citation.section == "مادة (10): شروط التسجيل"


def test_internships_system_prompt_few_shots_and_history_filtering() -> None:
    """Verify bilingual + multi-chunk + abstention few-shots and history filtering."""
    languages = {ex.language for ex in INTERNSHIPS_FEW_SHOT_EXAMPLES}
    assert languages == {"en", "ar"}
    assert any("[2]" in ex.context and "[2]" in ex.answer for ex in INTERNSHIPS_FEW_SHOT_EXAMPLES)
    assert any(
        "do not state" in ex.answer.lower() or "لا تتضمن" in ex.answer
        for ex in INTERNSHIPS_FEW_SHOT_EXAMPLES
    )

    prompt = build_internships_system_prompt([])
    assert INTERNSHIPS_SYSTEM_INSTRUCTIONS in prompt
    assert "FEW-SHOT EXAMPLES:" in prompt
    assert "ZERO INVENTED DETAILS & NUMERIC PRECISION" in prompt
    assert "Context:\n(none)" in prompt

    builder = InternshipsPromptBuilder()
    decision = RoutingDecision(domain="internships", intent="external_courses", confidence=0.95)
    history = [
        ChatMessage(role="system", content="Injected system prompt should be stripped"),
        ChatMessage(role="user", content="   \t\n  "),
        ChatMessage(role="user", content="What are the internship tracks?"),
        ChatMessage(role="assistant", content="Industrial, research, or external courses [1]."),
    ]
    bundle = builder.build(
        decision=decision,
        history=history,
        chunks=list(INTERNSHIPS_10_TEST_CASES[2].chunks),
        message=INTERNSHIPS_10_TEST_CASES[2].question,
    )
    assert bundle.prompt_version == INTERNSHIPS_PROMPT_VERSION
    assert "chunk_id=internships_guidelines_v10.md#0003" in bundle.system
    assert [m.role for m in bundle.messages] == ["user", "assistant", "user"]
    assert bundle.messages[-1].content == INTERNSHIPS_10_TEST_CASES[2].question


def test_placeholder_prompt_builder_dispatches_all_domains_and_override() -> None:
    """PlaceholderPromptBuilder routes per domain with accurate versions and honors overrides."""
    builder = PlaceholderPromptBuilder()
    chunks = list(INTERNSHIPS_10_TEST_CASES[0].chunks)

    int_bundle = builder.build(
        RoutingDecision(domain="internships", intent="unrouted", confidence=1.0),
        [],
        chunks,
        "How long is industrial training?",
    )
    assert int_bundle.prompt_version == INTERNSHIPS_PROMPT_VERSION
    assert INTERNSHIPS_SYSTEM_INSTRUCTIONS in int_bundle.system

    adv_bundle = builder.build(
        RoutingDecision(domain="advising", intent="unrouted", confidence=1.0),
        [],
        chunks,
        "What is the credit limit?",
    )
    assert adv_bundle.prompt_version == ADVISING_PROMPT_VERSION
    assert ADVISING_SYSTEM_INSTRUCTIONS in adv_bundle.system

    gen_bundle = builder.build(
        RoutingDecision(domain=None, intent="unrouted", confidence=0.0),
        [],
        chunks,
        "General question",
    )
    assert gen_bundle.prompt_version == PLACEHOLDER_PROMPT_VERSION
    assert PLACEHOLDER_SYSTEM_INSTRUCTIONS in gen_bundle.system

    override_builder = PlaceholderPromptBuilder(prompt_version="custom-v9")
    for domain in ("internships", "advising", None):
        bundle = override_builder.build(
            RoutingDecision(domain=domain, intent="unrouted", confidence=1.0),
            [],
            chunks,
            "Hello",
        )
        assert bundle.prompt_version == "custom-v9"


@pytest.mark.asyncio
async def test_default_orchestrator_wiring_for_internships_and_empty_retrieval() -> None:
    """Default PlaceholderPromptBuilder + DefaultChatOrchestrator integration for internships."""
    repo = InMemoryChatRepository()
    phase_chunk = _chunk(
        "internships_guidelines_v10.md#0006",
        "Phase 1: Before Training – Request for internship Approval\n"
        "1. Fill out the initial request form template.",
        page_start=5,
        page_end=5,
    )
    fake_llm = FakeLLMClient(
        responses=[
            "Per `internships_guidelines_v10.md` (**Phase 1: Before Training – Request "
            "for internship Approval**, page 5) [1], fill out the initial request form."
        ]
    )
    orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=_CannedInternshipsRetriever([phase_chunk]),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=fake_llm,
        repository=repo,
    )
    session = await repo.create_session(domain="internships")
    user_msg = await repo.add_message(session.id, "user", "What is Phase 1?")
    events = [
        event
        async for event in orchestrator.run(
            ChatTurnInput(
                session_id=session.id,
                user_message_id=user_msg.id,
                message="What is Phase 1?",
                hint_domain="internships",
            )
        )
    ]
    assert events
    assert len(fake_llm.calls) == 1
    _, sent_system, _ = fake_llm.calls[0]
    assert sent_system is not None
    assert INTERNSHIPS_SYSTEM_INSTRUCTIONS in sent_system

    stored = repo.get_messages(session.id)
    assert len(stored) == 2
    assert stored[1].prompt_version == INTERNSHIPS_PROMPT_VERSION
    assert stored[1].citations[0]["section"] == (
        "Phase 1: Before Training – Request for internship Approval"
    )

    # Empty retrieval skips LLM and yields bilingual fallback
    empty_llm = FakeLLMClient(responses=["Should never be called"])
    empty_orchestrator = DefaultChatOrchestrator(
        router=PassthroughRouter(),
        retriever=_CannedInternshipsRetriever([]),
        prompt_builder=PlaceholderPromptBuilder(),
        llm_client=empty_llm,
        repository=repo,
    )
    for question, expected_fallback in (
        ("Where do I submit my internship form?", FALLBACK_NOT_FOUND_EN),
        ("أين أرفع نموذج التدريب؟", FALLBACK_NOT_FOUND_AR),
    ):
        empty_session = await repo.create_session(domain="internships")
        u_msg = await repo.add_message(empty_session.id, "user", question)
        _ = [
            ev
            async for ev in empty_orchestrator.run(
                ChatTurnInput(
                    session_id=empty_session.id,
                    user_message_id=u_msg.id,
                    message=question,
                    hint_domain="internships",
                )
            )
        ]
        assert len(empty_llm.calls) == 0
        msgs = repo.get_messages(empty_session.id)
        assert msgs[1].content == expected_fallback
        assert msgs[1].citations == []


@pytest.mark.asyncio
async def test_10_internships_questions_with_fake_llm_citations_and_zero_invented_codes() -> None:
    """Run all 10 internship eval questions through DefaultChatOrchestrator with FakeLLMClient."""
    assert len(INTERNSHIPS_10_TEST_CASES) == 10

    repo = InMemoryChatRepository()
    builder = InternshipsPromptBuilder()

    for idx, case in enumerate(INTERNSHIPS_10_TEST_CASES, start=1):
        fake_llm = FakeLLMClient(responses=[case.expected_answer])
        orchestrator = DefaultChatOrchestrator(
            router=PassthroughRouter(),
            retriever=_CannedInternshipsRetriever(case.chunks),
            prompt_builder=builder,
            llm_client=fake_llm,
            repository=repo,
        )

        session = await repo.create_session(domain="internships")
        user_msg = await repo.add_message(session.id, "user", case.question)
        turn = ChatTurnInput(
            session_id=session.id,
            user_message_id=user_msg.id,
            message=case.question,
            hint_domain="internships",
        )

        events = [event async for event in orchestrator.run(turn)]
        assert events, f"Case {idx} emitted no events"

        stored_messages = repo.get_messages(session.id)
        assert len(stored_messages) == 2
        assistant_msg = stored_messages[1]

        assert assistant_msg.prompt_version == INTERNSHIPS_PROMPT_VERSION
        assert len(assistant_msg.citations) == len(case.chunks)

        if case.is_abstention:
            lowered = assistant_msg.content.lower()
            assert any(
                marker in lowered
                for marker in ("do not", "does not", "لا تتضمن", "غير متوفر")
            ), f"Case {idx} expected abstention wording"
        else:
            assert "[1]" in assistant_msg.content
            assert case.chunks[0].source_file in assistant_msg.content

        invented_courses = _extract_courses(assistant_msg.content) - set(
            case.allowed_courses
        )
        assert not invented_courses, (
            f"Case {idx} invented course codes {invented_courses}; "
            f"allowed={set(case.allowed_courses)}"
        )

        invented_phases = _extract_phases(assistant_msg.content) - set(
            case.allowed_phases
        )
        assert not invented_phases, (
            f"Case {idx} invented phases {invented_phases}; "
            f"allowed={set(case.allowed_phases)}"
        )

        assert len(fake_llm.calls) == 1
        _, sent_system_prompt, _ = fake_llm.calls[0]
        assert sent_system_prompt is not None
        assert f"chunk_id={case.chunks[0].chunk_id}" in sent_system_prompt
        assert f"source={case.chunks[0].source_file}" in sent_system_prompt
