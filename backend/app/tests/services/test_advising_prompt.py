"""Format contract and citation grounding tests for Task 3.2 (Advising RAG pipeline).

Uses ``FakeLLMClient`` only (never calls a real LLM or network) and covers:
- Context block formatting with traceable ``chunk_id``, ``source``, ``section``, and ``pages``.
- Bilingual (Arabic/English) few-shot examples and prompt versioning (``advising-v1``).
- 15 academic advising test questions (Arabic and English) answered with accurate
  citations and zero invented article numbers.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence
from uuid import uuid4

import pytest

from app.db.chat_repository import InMemoryChatRepository
from app.llm.base import ChatMessage
from app.llm.fake import FakeLLMClient
from app.prompts.advising import (
    ADVISING_FEW_SHOT_EXAMPLES,
    ADVISING_PROMPT_VERSION,
    AdvisingPromptBuilder,
    build_advising_system_prompt,
    format_advising_context_blocks,
    infer_chunk_section,
)
from app.services.chat.defaults import PassthroughRouter
from app.services.chat.orchestrator import DefaultChatOrchestrator
from app.services.chat.protocols import (
    ChatTurnInput,
    RetrievalFilters,
    RoutingDecision,
)
from app.services.retrieval import RetrievedChunk


@dataclass(frozen=True)
class AdvisingEvalCase:
    """One test case from the 15-question advising evaluation benchmark."""

    question: str
    chunks: tuple[RetrievedChunk, ...]
    expected_answer: str
    allowed_articles: frozenset[str]


_ARTICLE_MENTION_RE = re.compile(
    r"(?:(?:ال)?ماد[ةه]|Article)\s*\(?([0-9]+)\)?",
    re.IGNORECASE,
)


def _extract_article_numbers(text: str) -> set[str]:
    """Return all article numbers mentioned in ``text`` as normalized ASCII digit strings."""
    return {match.group(1) for match in _ARTICLE_MENTION_RE.finditer(text)}


def _chunk(
    chunk_id: str,
    source_file: str,
    content: str,
    *,
    section: str | None = None,
    page_start: int | None = 1,
    page_end: int | None = 1,
    language: str = "ar",
    department: str | None = "CS",
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        content=content,
        source_file=source_file,
        section=section,
        score=0.92,
        language=language,
        domain="advising",
        department=department,
        academic_year="2024-2025",
        chunk_index=0,
        page_start=page_start,
        page_end=page_end,
    )


ADVISING_15_TEST_CASES: tuple[AdvisingEvalCase, ...] = (
    # 1. Total graduation credits (Article 11 - Arabic)
    AdvisingEvalCase(
        question="كم عدد الساعات المعتمدة المطلوبة للتخرج والحصول على درجة البكالوريوس؟",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0019",
                "bylaws_2025_shared_front.md",
                "## مادة (11): متطلبات الحصول على درجة البكالوريوس\n"
                "1. اجتياز عدد 138 ساعة معتمدة (تتضمنها 6 ساعات تدريب لا تدخل في حساب المعدل التراكمي).\n"
                "2. الحصول على معدل تراكمي مجمع (CGPA) لا يقل عن 2.00.",
                page_start=10,
                page_end=10,
            ),
        ),
        expected_answer=(
            "وفقاً لوثيقة `bylaws_2025_shared_front.md`، **مادة (11): متطلبات الحصول على درجة البكالوريوس** [1]، "
            "يشترط للتخرج اجتياز **138 ساعة معتمدة** (منها 6 ساعات تدريب لا تدخل في حساب المعدل التراكمي) "
            "مع معدل تراكمي مجمع (CGPA) لا يقل عن **2.00** [1]."
        ),
        allowed_articles=frozenset({"11"}),
    ),
    # 2. Maximum credit load in Fall/Spring (Article 10 - Arabic)
    AdvisingEvalCase(
        question="ما هو الحد الأقصى للساعات المسجلة في فصل الخريف لطالب معدله التراكمي 3.4؟",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0018",
                "bylaws_2025_shared_front.md",
                "## مادة (10): شروط التسجيل\n"
                "- 21 ساعة معتمدة للطلاب الحاصلين على معدل تراكمي CGPA أعلى من او يساوى 3.3.\n"
                "- 18 ساعة معتمدة للطلاب الحاصلين على معدل تراكمي أعلى من او يساوى 2 وأقل من 3.\n"
                "- 12 ساعة معتمدة للطلاب الحاصلين على معدل تراكمي أقل من 2.",
                page_start=9,
                page_end=9,
            ),
        ),
        expected_answer=(
            "بحسب `bylaws_2025_shared_front.md`، **مادة (10): شروط التسجيل** [1]، يحق للطالب الحاصل على "
            "معدل تراكمي (CGPA) أعلى من أو يساوي 3.3 تسجيل بحد أقصى **21 ساعة معتمدة** في الفصل الدراسي الرئيسي [1]."
        ),
        allowed_articles=frozenset({"10"}),
    ),
    # 3. Summer semester registration limit (Article 10 - English)
    AdvisingEvalCase(
        question="What is the maximum number of credit hours a student can register for in the Summer semester?",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0018",
                "bylaws_2025_shared_front.md",
                "## مادة (10): شروط التسجيل\n"
                "- ثانيا: الفصل الدراسي الصيفي: الفصل الدراسي الصيفي اختياري للطالب والحد الأقصى "
                "للساعات المسجلة للطلاب هو 6 ساعات معتمدة ويمكن رفع الحد الأقصى إلى 9 ساعات لدواعي التخرج.",
                page_start=9,
                page_end=9,
            ),
        ),
        expected_answer=(
            "According to `bylaws_2025_shared_front.md`, **Article 10 / مادة (10): شروط التسجيل** [1], "
            "the Summer semester is optional and the maximum registration load is **6 credit hours**, "
            "which may be increased to **9 credit hours** for graduation purposes [1]."
        ),
        allowed_articles=frozenset({"10"}),
    ),
    # 4. Minimum and maximum study duration (Article 8 - Arabic)
    AdvisingEvalCase(
        question="ما هو الحد الأدنى والحد الأقصى لمدة الدراسة للحصول على البكالوريوس؟",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0016",
                "bylaws_2025_shared_front.md",
                "## مادة (8): مدة الدراسة\n"
                "- الحد الأدنى للحصول على درجة البكالوريوس هو سبعة فصول نظامية.\n"
                "- الحد الأقصى لمدة الدراسة عشر سنوات دراسية (عشرون فصل دراسي رئيسي خريف أو ربيع).",
                page_start=8,
                page_end=8,
            ),
        ),
        expected_answer=(
            "استناداً إلى `bylaws_2025_shared_front.md`، **مادة (8): مدة الدراسة** [1]، فإن الحد الأدنى "
            "لمدة الدراسة هو **سبعة فصول نظامية**، والحد الأقصى هو **عشر سنوات دراسية** (عشرون فصلاً دراسياً رئيسياً) [1]."
        ),
        allowed_articles=frozenset({"8"}),
    ),
    # 5. Repeating a failed course (Article 14 - Arabic)
    AdvisingEvalCase(
        question="ما هو أقصى تقدير يحصل عليه الطالب عند إعادة مقرر رسب فيه سابقاً؟",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0022",
                "bylaws_2025_shared_front.md",
                "## مادة (14): إعادة مقرر رسب فيه الطالب سابقا\n"
                "عند إعادة الطالب لأي مقرر رسب فيه، فإنه يعيده دراسة وامتحانا، ويقيم مرة أخرى بالكامل. "
                "فإذا نجح في المقرر بعد إعادة دراسته تحتسب له الدرجة الفعلية التي حصل عليها وبما لا يزيد عن B.",
                page_start=11,
                page_end=11,
            ),
        ),
        expected_answer=(
            "وفقاً لوثيقة `bylaws_2025_shared_front.md`، **مادة (14): إعادة مقرر رسب فيه الطالب سابقا** [1]، "
            "يعيد الطالب المقرر دراسة وامتحاناً، وإذا نجح تحتسب له درجته الفعلية بما لا يزيد عن تقدير **B** [1]."
        ),
        allowed_articles=frozenset({"14"}),
    ),
    # 6. Repeating a passed course for GPA improvement (Article 16 - English)
    AdvisingEvalCase(
        question="How many passed courses may a student repeat to improve their CGPA?",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0024",
                "bylaws_2025_shared_front.md",
                "## مادة (16): إعادة مقرر نجح فيه الطالب سابقا لرفع معدله التراكمى المجمع للتحسين\n"
                "- يحق للطالب إعادة أى من المقررات التي سبق وأن نجح بها وحصل على نقاط 2 او اكثر "
                "من أجل رفع معدله التراكمى المجمع للتحسين وبحد أقصى 4 مقررات.",
                page_start=12,
                page_end=12,
            ),
        ),
        expected_answer=(
            "According to `bylaws_2025_shared_front.md`, **Article 16 / مادة (16)** [1], a student may "
            "repeat up to a maximum of **4 courses** (in which they previously earned 2.0 points or higher) "
            "to improve their CGPA, and the highest grade earned is counted [1]."
        ),
        allowed_articles=frozenset({"16"}),
    ),
    # 7. Incomplete grade INC conditions (Article 13 - Arabic)
    AdvisingEvalCase(
        question="ما هي شروط حصول الطالب على تقدير غير مكتمل INC في مقرر دراسي؟",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0021",
                "bylaws_2025_shared_front.md",
                "## مادة (13): شروط التعديل والإلغاء والانسحاب\n"
                "يمكن للطالب التقدم لتأجيل الامتحان النهائي في حالة تقدمه بعذر مرضي معتمد من العيادة الطبية "
                "بالجامعة او حالة وفاة لقريب من الدرجة الاولي ويحصل الطالب على تقدير غير مكتمل (INC) "
                "بشرط ان يكون حاصل على 60% على الأقل من درجات الاعمال الفصلية وألا يكون قد تم حرمانه من دخول الامتحانات النهائية.",
                page_start=11,
                page_end=11,
            ),
        ),
        expected_answer=(
            "بحسب `bylaws_2025_shared_front.md`، **مادة (13): شروط التعديل والإلغاء والانسحاب** [1]، يشترط للحصول "
            "على تقدير غير مكتمل (**INC**) تقديم عذر مرضي معتمد أو حالة وفاة لقريب من الدرجة الأولى، وأن يكون الطالب "
            "حاصلاً على **60% على الأقل** من درجات الأعمال الفصلية وغير محروم من دخول الامتحان النهائي [1]."
        ),
        allowed_articles=frozenset({"13"}),
    ),
    # 8. Academic probation and dismissal rules (Article 26 - English)
    AdvisingEvalCase(
        question="When is a student placed on academic probation and when are they dismissed?",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0034",
                "bylaws_2025_shared_front.md",
                "## مادة (26): الإنذار الأكاديمي وقواعد الفصل من الدراسة\n"
                "- إذا انخفض متوسط النقاط التراكمي للطالب الى أقل من 2.00 في نهاية أي فصل دراسي، يحصل الطالب على انذار أكاديمي.\n"
                "- يتم فصل الطالب في حالة الحصول على إنذار أكاديمي فى أربعة فصول دراسية نظامية متتالية بالمستوى الأول، "
                "أو ستة فصول دراسية نظامية متتالية في مستوى أعلى من الأول.",
                page_start=16,
                page_end=17,
            ),
        ),
        expected_answer=(
            "According to `bylaws_2025_shared_front.md`, **Article 26 / مادة (26): الإنذار الأكاديمي وقواعد الفصل من الدراسة** [1], "
            "a student is placed on academic probation whenever their CGPA drops below **2.00** at the end of a semester. "
            "A student is dismissed if they remain on probation for **4 consecutive regular semesters** in Freshman level "
            "or **6 consecutive regular semesters** after Freshman level [1]."
        ),
        allowed_articles=frozenset({"26"}),
    ),
    # 9. Attendance requirement and final exam bar (Article 21 - Arabic)
    AdvisingEvalCase(
        question="ما هي نسبة الحضور المطلوبة لدخول الامتحان النهائي للمقرر؟",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0029",
                "bylaws_2025_shared_front.md",
                "## مادة (21): أسلوب تقييم الطالب\n"
                "- الحد الأدنى للنجاح في المقرر الدراسي هو 60% من مجموع درجات المقرر، و30% على الأقل من درجات الامتحان النهائي.\n"
                "- يتطلب دخول الطالب الامتحان النهائي تحقيق نسبة حضور لا تقل عن 75% من المحاضرات والتمارين فى كل مقرر.",
                page_start=14,
                page_end=15,
            ),
        ),
        expected_answer=(
            "وفقاً لوثيقة `bylaws_2025_shared_front.md`، **مادة (21): أسلوب تقييم الطالب** [1]، يجب على الطالب تحقيق "
            "نسبة حضور لا تقل عن **75%** من المحاضرات والتمارين في المقرر لدخول الامتحان النهائي [1]."
        ),
        allowed_articles=frozenset({"21"}),
    ),
    # 10. Honors degree conditions (Article 22 - Arabic)
    AdvisingEvalCase(
        question="ما هي شروط منح مرتبة الشرف عند التخرج؟",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0030",
                "bylaws_2025_shared_front.md",
                "## مادة (22): مراتب الشرف ومنح التفوق وترتيب الطلاب\n"
                "تمنح مرتبة الشرف للطالب في حالة اجتيازه للمقررات الدراسية التي درسها بكل مستوى دراسي بتقدير لا يقل عن "
                "جيد جدا (معدل تراكمي لا يقل عن 3) ويشترط الا تزيد فترة الدراسة عن اربع سنوات (ثمانية فصول دراسية نظامية)، "
                "وألا يكون الطالب قد رسب (F) أو تم حرمانه في أي مقرر.",
                page_start=15,
                page_end=15,
            ),
        ),
        expected_answer=(
            "بناءً على `bylaws_2025_shared_front.md`، **مادة (22): مراتب الشرف ومنح التفوق وترتيب الطلاب** [1]، "
            "تُمنح مرتبة الشرف بشرط ألا يقل المعدل التراكمي عن **3.00 (جيد جداً)** في كل مستوى دراسي، وألا تزيد مدة الدراسة "
            "عن **أربع سنوات (8 فصول نظامية)**، وألا يكون الطالب قد رسب (`F`) أو حُرم في أي مقرر [1]."
        ),
        allowed_articles=frozenset({"22"}),
    ),
    # 11. Student level classification credits (Article 20 - English)
    AdvisingEvalCase(
        question="How many earned credit hours are required for Sophomore, Junior, and Senior standing?",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0028",
                "bylaws_2025_shared_front.md",
                "## مادة (20): تعريف حالة الطالب\n"
                "| من | الى أقل من | تعريف موقع الطالب | المستوى الدراسي |\n"
                "| 0 | 27 | Freshman | الأول |\n"
                "| 27 | 62 | Sophomore | الثاني |\n"
                "| 62 | 96 | Junior | الثالث |\n"
                "| 96 او اكثر | - | Senior | الرابع |",
                page_start=14,
                page_end=14,
            ),
        ),
        expected_answer=(
            "According to `bylaws_2025_shared_front.md`, **Article 20 / مادة (20): تعريف حالة الطالب** [1]:\n"
            "- **Freshman:** 0 to less than 27 credits\n"
            "- **Sophomore:** 27 to less than 62 credits\n"
            "- **Junior:** 62 to less than 96 credits\n"
            "- **Senior:** 96 credit hours or more [1]."
        ),
        allowed_articles=frozenset({"20"}),
    ),
    # 12. Course prerequisite from table without article number (No invented article! - English)
    AdvisingEvalCase(
        question="What are the prerequisites for AIS 201 Introduction to Artificial Intelligence?",
        chunks=(
            _chunk(
                "bylaws_2025_cs.md#0012",
                "bylaws_2025_cs.md",
                "Basic Computing Sciences (38 credit hours)\n"
                "| Course Code | Course Title | Credit Hours | Prerequisite |\n"
                "| --- | --- | --- | --- |\n"
                "| AIS 201 | Introduction to Artificial Intelligence | 3 | "
                "CSC 204 Data Structures and Algorithms, MATH 202 Probability and Statistics |",
                section="Basic Computing Sciences (38 credit hours)",
                page_start=25,
                page_end=25,
                language="en",
            ),
        ),
        expected_answer=(
            "According to `bylaws_2025_cs.md` (**section: Basic Computing Sciences (38 credit hours)**, page 25) [1], "
            "the prerequisites for **AIS 201 (Introduction to Artificial Intelligence)** are "
            "**CSC 204 (Data Structures and Algorithms)** and **MATH 202 (Probability and Statistics)** [1]."
        ),
        allowed_articles=frozenset(),
    ),
    # 13. Senior Project I credit threshold from table without article number (No invented article! - Arabic)
    AdvisingEvalCase(
        question="كم عدد الساعات المعتمدة المطلوبة لتسجيل مقرر مشروع التخرج الأول CSC 493؟",
        chunks=(
            _chunk(
                "bylaws_2025_cs.md#0020",
                "bylaws_2025_cs.md",
                "Industrial/Research Training and Graduation Project (10 credit hours)\n"
                "| Course Code | Course Title | Credit Hours | Prerequisite |\n"
                "| --- | --- | --- | --- |\n"
                "| CSC 493 | Senior Project I | 3 | Completing 87 Credit Hours or more. |\n"
                "| CSC 494 | Senior Project II | 3 | CSC 493 Senior Project I |",
                section="Industrial/Research Training and Graduation Project",
                page_start=28,
                page_end=28,
                language="en",
            ),
        ),
        expected_answer=(
            "وفقاً لجدول التدريب الميداني ومشروع التخرج في وثيقة `bylaws_2025_cs.md` "
            "(**قسم: Industrial/Research Training and Graduation Project**، صفحة 28) [1]، يشترط لتسجيل مقرر "
            "**CSC 493 (Senior Project I)** إتمام **87 ساعة معتمدة أو أكثر** [1]."
        ),
        allowed_articles=frozenset(),
    ),
    # 14. Cybersecurity elective pools from table without article number (No invented article! - English)
    AdvisingEvalCase(
        question="How many credit hours must a Cybersecurity student select from Pool 1 and Pool 2?",
        chunks=(
            _chunk(
                "bylaws_2025_csec.md#0011",
                "bylaws_2025_csec.md",
                "Cybersecurity Program Pools - Select 15 credit hours\n"
                "Pool 1 – General Pool: Select 6 credit hours\n"
                "Pool 2 – Specialization Pool: Select 9 credit hours",
                section="Cybersecurity Program Pools",
                page_start=60,
                page_end=60,
                language="en",
                department="CSEC",
            ),
        ),
        expected_answer=(
            "According to `bylaws_2025_csec.md` (**section: Cybersecurity Program Pools**, page 60) [1], "
            "Cybersecurity students select **15 credit hours** in total across the pools: "
            "**6 credit hours** from **Pool 1 (General Pool)** and **9 credit hours** from "
            "**Pool 2 (Specialization Pool)** [1]."
        ),
        allowed_articles=frozenset(),
    ),
    # 15. Uncovered question (abstention without inventing rules or articles - Arabic)
    AdvisingEvalCase(
        question="هل يسمح للطالب بدفع الرسوم الدراسية على أربعة أقساط شهرية؟",
        chunks=(
            _chunk(
                "bylaws_2025_shared_front.md#0017",
                "bylaws_2025_shared_front.md",
                "## مادة (9): رسوم الدراسة\n"
                "- يتم تحديد رسوم الخدمة التعليمية المقررة، لكل ساعة معتمدة، بمعرفة الجامعة بناء على اقتراح مجلس الجامعة سنويا.\n"
                "- تحصل رسوم الخدمة التعليمية طبقا للقواعد التي تضعها الجامعة.",
                page_start=8,
                page_end=8,
            ),
        ),
        expected_answer=(
            "عذراً، لا تتضمن الوثائق المتاحة في السياق تفاصيل حول نظام تقسيط الرسوم الدراسية إلى أربعة أقساط؛ "
            "حيث تنص `bylaws_2025_shared_front.md`، **مادة (9): رسوم الدراسة** [1] فقط على أن الرسوم تحدد سنوياً "
            "لكل ساعة معتمدة وتحصل طبقاً للقواعد التي تضعها الجامعة [1]."
        ),
        allowed_articles=frozenset({"9"}),
    ),
)


class _CannedAdvisingRetriever:
    """In-memory :class:`ContextRetriever` returning a case's retrieved chunks."""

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


def test_advising_context_template_carries_chunk_id_source_section_and_pages() -> None:
    """Context block header must expose chunk_id, source, section, and pages for traceability."""
    chunk_with_article = _chunk(
        "bylaws_2025_shared_front.md#0018",
        "bylaws_2025_shared_front.md",
        "## مادة )10(: شروط التسجيل\nالحد الأقصى للساعات المسجلة 21 ساعة معتمدة.",
        section=None,
        page_start=9,
        page_end=9,
    )
    chunk_without_heading = _chunk(
        "bylaws_2025_cs.md#0015",
        "bylaws_2025_cs.md",
        "| CSC 204 | Data Structures and Algorithms | 3 | CSC 103 |",
        section=None,
        page_start=25,
        page_end=26,
    )

    assert infer_chunk_section(chunk_with_article) == "مادة (10): شروط التسجيل"
    assert infer_chunk_section(chunk_without_heading) is None

    formatted = format_advising_context_blocks(
        [chunk_with_article, chunk_without_heading]
    )
    assert (
        "[1] chunk_id=bylaws_2025_shared_front.md#0018 | "
        "source=bylaws_2025_shared_front.md | "
        "section=مادة (10): شروط التسجيل | pages=9"
    ) in formatted
    assert (
        "[2] chunk_id=bylaws_2025_cs.md#0015 | "
        "source=bylaws_2025_cs.md | "
        "section=N/A | pages=25-26"
    ) in formatted


def test_advising_system_prompt_includes_bilingual_few_shots_and_grounding_rules() -> None:
    """System prompt must include both Arabic and English few-shot examples and strict rules."""
    languages = {ex.language for ex in ADVISING_FEW_SHOT_EXAMPLES}
    assert "ar" in languages
    assert "en" in languages

    prompt = build_advising_system_prompt([])
    assert "FEW-SHOT EXAMPLES:" in prompt
    assert "ZERO INVENTED ARTICLE NUMBERS" in prompt
    assert "Context:\n(none)" in prompt


def test_advising_prompt_builder_contract_and_version() -> None:
    """AdvisingPromptBuilder must return PromptBundle with version 'advising-v1'."""
    builder = AdvisingPromptBuilder()
    decision = RoutingDecision(domain="advising", intent="bylaws_rule", confidence=0.95)
    history = [
        ChatMessage(role="user", content="مرحباً"),
        ChatMessage(role="assistant", content="أهلاً بك في الإرشاد الأكاديمي."),
    ]
    chunks = list(ADVISING_15_TEST_CASES[0].chunks)

    bundle = builder.build(
        decision=decision,
        history=history,
        chunks=chunks,
        message=ADVISING_15_TEST_CASES[0].question,
    )
    assert bundle.prompt_version == ADVISING_PROMPT_VERSION
    assert "chunk_id=bylaws_2025_shared_front.md#0019" in bundle.system
    assert len(bundle.messages) == 3
    assert bundle.messages[-1].role == "user"
    assert bundle.messages[-1].content == ADVISING_15_TEST_CASES[0].question


@pytest.mark.asyncio
async def test_15_advising_questions_with_fake_llm_citations_and_zero_invented_articles() -> None:
    """Run all 15 advising test questions through the orchestrator with FakeLLMClient.

    Verifies:
    1. Every answer cites a valid context block ``[1]`` and source file.
    2. Zero invented article numbers appear in any answer (every mentioned
       ``مادة (N)`` / ``Article N`` is present in the supplied chunk context).
    3. The prompt version ``advising-v1`` is persisted with every assistant message.
    """
    assert len(ADVISING_15_TEST_CASES) == 15

    repo = InMemoryChatRepository()
    builder = AdvisingPromptBuilder()

    for idx, case in enumerate(ADVISING_15_TEST_CASES, start=1):
        fake_llm = FakeLLMClient(responses=[case.expected_answer])
        retriever = _CannedAdvisingRetriever(case.chunks)
        orchestrator = DefaultChatOrchestrator(
            router=PassthroughRouter(),
            retriever=retriever,
            prompt_builder=builder,
            llm_client=fake_llm,
            repository=repo,
        )

        session = await repo.create_session(domain="advising")
        user_msg = await repo.add_message(session.id, "user", case.question)
        turn = ChatTurnInput(
            session_id=session.id,
            user_message_id=user_msg.id,
            message=case.question,
            hint_domain="advising",
        )

        events = [event async for event in orchestrator.run(turn)]
        assert events, f"Case {idx} emitted no events"

        stored_messages = repo.get_messages(session.id)
        assert len(stored_messages) == 2
        assistant_msg = stored_messages[1]

        # 1. Version stored with each answer
        assert assistant_msg.prompt_version == ADVISING_PROMPT_VERSION

        # 2. Traceable citations stored and referenced in text
        assert len(assistant_msg.citations) == len(case.chunks)
        assert "[1]" in assistant_msg.content
        assert case.chunks[0].source_file in assistant_msg.content

        # 3. Zero invented article numbers
        mentioned_articles = _extract_article_numbers(assistant_msg.content)
        invented_articles = mentioned_articles - set(case.allowed_articles)
        assert not invented_articles, (
            f"Case {idx} invented article numbers {invented_articles}; "
            f"allowed={set(case.allowed_articles)}"
        )

        # 4. System prompt sent to FakeLLMClient carries traceable context headers
        assert len(fake_llm.calls) == 1
        _, sent_system_prompt, _ = fake_llm.calls[0]
        assert sent_system_prompt is not None
        assert f"chunk_id={case.chunks[0].chunk_id}" in sent_system_prompt
        assert f"source={case.chunks[0].source_file}" in sent_system_prompt
