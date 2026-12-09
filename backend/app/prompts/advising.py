"""Versioned advising system prompt, few-shot examples, and context template (Task 3.2).

Native Python only (no LangChain). Enforces strict citation grounding over
retrieved ``campus_knowledge`` chunks:

* The model must answer ONLY from the supplied numbered context blocks.
* Every stated academic rule, credit threshold, prerequisite, grade policy, or
  regulation must cite the bracketed context block ``[n]``, the source document,
  and the article/section (``المادة`` / ``Article``) when present in the chunk.
* Never invent, guess, or extrapolate article numbers, course codes, or rules.
* When the supplied context does not cover the question, explicitly state that
  the available documents do not contain the answer.
* Each context block carries ``chunk_id``, ``source``, ``section``, and ``pages``
  so every citation is traceable back to its exact database chunk.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import List, Optional, Sequence

from app.llm.base import ChatMessage
from app.prompts.chat_placeholder import DEFAULT_REPLY_LANGUAGE, build_reply_language_rule
from app.services.chat.protocols import PromptBundle, RoutingDecision
from app.services.language import ReplyLanguage, resolve_reply_language
from app.services.retrieval import RetrievedChunk

# v2 (Task 3.9): rule 5 states the per-turn resolved reply language (with the
# Modern Standard Arabic rule) and only reply-language few-shot examples are shown.
ADVISING_PROMPT_VERSION = "advising-v2"

# Fallback messages when context does not cover the question (aligned with
# chat_placeholder.py so empty-retrieval and insufficient-context phrasing match).
ADVISING_INSUFFICIENT_CONTEXT_EN = (
    "The available academic advising documents do not contain enough information "
    "to answer this question. Please consult your academic advisor or the "
    "official faculty bylaws."
)

ADVISING_INSUFFICIENT_CONTEXT_AR = (
    "عذراً، لا تتضمن وثائق الإرشاد الأكاديمي واللوائح المتاحة في السياق معلومات "
    "كافية للإجابة على هذا السؤال. يُرجى مراجعة المرشد الأكاديمي أو اللائحة "
    "الرسمية للكلية."
)

# Regex detecting explicit Arabic/English article or markdown section headings
# inside chunk content when RetrievedChunk.section is None.
_ARTICLE_HEADING_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,6}\s*)?"
    r"("
    r"(?:ال)?ماد[ةه]\s*[\(\)0-9٠-٩]+[^\n]*"
    r"|"
    r"Article\s*\(?[0-9]+\)?[^\n]*"
    r")",
    re.IGNORECASE,
)
_MARKDOWN_HEADING_RE = re.compile(r"(?:^|\n)\s*#{1,6}\s+([^\n]+)")
_PAGE_COMMENT_RE = re.compile(r"^\s*<!--\s*Page\s+\d+\s*-->\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class FewShotExample:
    """Bilingual few-shot example demonstrating strict citation grounding."""

    language: str
    context: str
    question: str
    answer: str


ADVISING_FEW_SHOT_EXAMPLES: tuple[FewShotExample, ...] = (
    FewShotExample(
        language="ar",
        context=(
            "[1] chunk_id=bylaws_2025_shared_front.md#0018 | "
            "source=bylaws_2025_shared_front.md | "
            "section=مادة (10): شروط التسجيل | pages=9\n"
            "## مادة (10): شروط التسجيل\n"
            "الحد الأقصى للساعات المسجلة كالآتي:\n"
            "- أولا الفصول الدراسية الرئيسية (خريف – ربيع):\n"
            "- 21 ساعة معتمدة للطلاب الحاصلين على معدل تراكمي CGPA أعلى من أو يساوى 3.3 "
            "وكذلك في حالة تخرج الطالب في ذات العام الجامعي.\n"
            "- 18 ساعة معتمدة للطلاب المستجدين في الفصل الدراسي الأول.\n"
            "- 12 ساعة معتمدة للطلاب الحاصلين على معدل تراكمي CGPA أقل من 2."
        ),
        question="ما هو الحد الأقصى للساعات المعتمدة للتسجيل في فصل الخريف لطالب معدله التراكمي 3.5؟",
        answer=(
            "وفقاً لوثيقة `bylaws_2025_shared_front.md`، **مادة (10): شروط التسجيل** [1]، "
            "فإن الحد الأقصى للساعات المسجلة في الفصول الدراسية الرئيسية (الخريف والربيع) "
            "هو **21 ساعة معتمدة** للطلاب الحاصلين على معدل تراكمي (CGPA) أعلى من أو "
            "يساوي 3.3 (وكذلك في حالة تخرج الطالب في ذات العام الجامعي) [1]."
        ),
    ),
    FewShotExample(
        language="en",
        context=(
            "[1] chunk_id=bylaws_2025_cs.md#0012 | "
            "source=bylaws_2025_cs.md | "
            "section=Basic Computing Sciences (38 credit hours) | pages=25\n"
            "| Course Code | Course Title | Credit Hours | Prerequisite |\n"
            "| --- | --- | --- | --- |\n"
            "| AIS 201 | Introduction to Artificial Intelligence | 3 | "
            "CSC 204 Data Structures and Algorithms, MATH 202 Probability and Statistics |"
        ),
        question="What are the prerequisites and credit hours for AIS 201 Introduction to Artificial Intelligence?",
        answer=(
            "According to `bylaws_2025_cs.md` (**section: Basic Computing Sciences "
            "(38 credit hours)**, page 25) [1], **AIS 201 (Introduction to Artificial "
            "Intelligence)** carries **3 credit hours** and requires completing two "
            "prerequisites: **CSC 204 (Data Structures and Algorithms)** and "
            "**MATH 202 (Probability and Statistics)** [1]."
        ),
    ),
    FewShotExample(
        language="ar",
        context=(
            "[1] chunk_id=bylaws_2025_shared_front.md#0014 | "
            "source=bylaws_2025_shared_front.md | "
            "section=مادة (7): مواعيد الدراسة والتسجيل والقيد | pages=8\n"
            "## مادة (7): مواعيد الدراسة والتسجيل والقيد\n"
            "- الفصل الأول (فصل الخريف): لمدة 15 أسبوع.\n"
            "- الفصل الثاني (فصل الربيع): لمدة 15 أسبوع.\n"
            "- الفصل الصيفي: ولمدة 6 أسابيع."
        ),
        question="ما هي قيمة غرامة التأخير عن سداد المصروفات الدراسية؟",
        answer=(
            "عذراً، لا تتضمن وثائق الإرشاد الأكاديمي واللوائح المتاحة في السياق "
            "معلومات حول قيمة غرامة التأخير عن سداد المصروفات الدراسية (المتوفر فقط "
            "في `bylaws_2025_shared_front.md`، **مادة (7)** [1] يتعلق بمدة الفصول "
            "الدراسية ومواعيد التسجيل)."
        ),
    ),
    FewShotExample(
        language="en",
        context=(
            "[1] chunk_id=bylaws_2025_cs.md#0020 | "
            "source=bylaws_2025_cs.md | "
            "section=Industrial/Research Training and Graduation Project | pages=28\n"
            "| Course Code | Course Title | Credit Hours | Prerequisite |\n"
            "| --- | --- | --- | --- |\n"
            "| CSC 493 | Senior Project I | 3 | Completing 87 Credit Hours or more. |\n"
            "| CSC 494 | Senior Project II | 3 | CSC 493 Senior Project I |"
        ),
        question="What is the minimum GPA required to qualify for a tuition merit scholarship?",
        answer=(
            "The supplied academic advising context does not contain information about "
            "tuition merit scholarship GPA thresholds (the available excerpt from "
            "`bylaws_2025_cs.md`, **section: Industrial/Research Training and "
            "Graduation Project** [1], only covers Senior Project I and II prerequisites)."
        ),
    ),
)

ADVISING_SYSTEM_INSTRUCTIONS = """You are the Smart Campus Academic Advising Assistant for Nile University's School of Information Technology and Computer Science (ITCS).

STRICT GROUNDING & CITATION RULES (MANDATORY):
1. SOURCE-ONLY ANSWERS: Answer the user's question ONLY using facts explicitly stated in the numbered Context blocks below. Do NOT use outside knowledge, assumptions, or extrapolation.
2. TRACEABLE CITATIONS FOR EVERY RULE: For every academic rule, credit-hour limit, GPA threshold, prerequisite, grade policy, or degree requirement you state, you MUST cite:
   - The bracketed context block index (e.g., `[1]`, `[2]`),
   - The source document name (`source=...`), and
   - The exact article or section heading (`المادة (N)` / `Article N` / `section=...`) when present in that context block.
3. ZERO INVENTED ARTICLE NUMBERS: NEVER invent, guess, or fabricate an article number (`مادة` / `Article`), section title, course code, or page number. If a context block is a course table or paragraph without an article number (`section=N/A` or a table heading), cite the document name, table/section label, and block index `[n]` without inventing an article number.
4. INSUFFICIENT CONTEXT ABSTENTION: If the provided context blocks do not contain enough information to answer the question (or part of it), state clearly that the available documents do not cover it. Never guess or fill in missing rules."""

# Rule 5 is rendered per turn by build_reply_language_rule() (Task 3.9).
ADVISING_KEEP_FORMS = (
    "official course codes (e.g., `CSC 204`, `AIS 301`, `MATH 202`, `CSEC 341`), "
    "grade symbols (`A`, `B`, `CGPA`, `INC`, `W`) and article numbers "
    "(`المادة (N)` / `Article N`)"
)


def build_advising_language_rule(reply_language: ReplyLanguage) -> str:
    """Rule 5 of the advising prompt for the resolved reply language."""
    return "5. " + build_reply_language_rule(
        reply_language, keep_forms=ADVISING_KEEP_FORMS
    )


def few_shot_examples_for(
    examples: Sequence["FewShotExample"], language: str
) -> tuple["FewShotExample", ...]:
    """Examples written in ``language``; all examples if none match."""
    selected = tuple(ex for ex in examples if ex.language == language)
    return selected or tuple(examples)


def infer_chunk_section(chunk: RetrievedChunk) -> Optional[str]:
    """Return ``chunk.section`` if set, or extract an explicit heading from ``chunk.content``.

    Never fabricates a section or article number: returns ``None`` if neither
    ``chunk.section`` nor an explicit ``مادة (...)`` / ``Article ...`` / Markdown
    heading is present in the chunk.
    """
    if chunk.section and chunk.section.strip():
        return chunk.section.strip()

    hierarchy = getattr(chunk, "section_hierarchy", None)
    if isinstance(hierarchy, (list, tuple)) and hierarchy:
        joined = " > ".join(str(part).strip() for part in hierarchy if str(part).strip())
        if joined:
            return joined
    elif isinstance(hierarchy, str) and hierarchy.strip():
        return hierarchy.strip()

    article_match = _ARTICLE_HEADING_RE.search(chunk.content)
    if article_match:
        cleaned = " ".join(article_match.group(1).replace(")", ")").split()).strip(" :-")
        # Normalize reversed parentheses from PDF extraction e.g. "مادة )10(" -> "مادة (10)"
        cleaned = re.sub(r"\)\s*(\d+)\s*\(", r"(\1)", cleaned)
        return cleaned

    md_match = _MARKDOWN_HEADING_RE.search(chunk.content)
    if md_match:
        heading = " ".join(md_match.group(1).split()).strip()
        heading = re.sub(r"\)\s*(\d+)\s*\(", r"(\1)", heading)
        if heading and not _PAGE_COMMENT_RE.match(heading):
            return heading

    return None


def _format_chunk_pages(chunk: RetrievedChunk) -> str:
    """Format page numbers from ``page_numbers`` or ``page_start``/``page_end``."""
    raw_pages = getattr(chunk, "page_numbers", None)
    if isinstance(raw_pages, (list, tuple)) and raw_pages:
        return ", ".join(str(p) for p in raw_pages)

    page_start = getattr(chunk, "page_start", None)
    page_end = getattr(chunk, "page_end", None)
    if page_start is not None and page_end is not None:
        return str(page_start) if page_start == page_end else f"{page_start}-{page_end}"
    if page_start is not None:
        return str(page_start)
    if page_end is not None:
        return str(page_end)
    return "N/A"


def format_advising_context_blocks(chunks: Sequence[RetrievedChunk]) -> str:
    """Format retrieved chunks into traceable numbered blocks carrying ``chunk_id``, ``source``, and ``section``."""
    if not chunks:
        return "Context:\n(none)"

    blocks: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        section = infer_chunk_section(chunk)
        section_label = section if section else "N/A"
        pages_label = _format_chunk_pages(chunk)

        header = (
            f"[{idx}] chunk_id={chunk.chunk_id} | "
            f"source={chunk.source_file} | "
            f"section={section_label} | "
            f"pages={pages_label}"
        )
        blocks.append(f"{header}\n{chunk.content.strip()}")

    return "Context:\n" + "\n\n".join(blocks)


def format_few_shot_examples(
    examples: Sequence[FewShotExample] = ADVISING_FEW_SHOT_EXAMPLES,
) -> str:
    """Render bilingual few-shot examples for the advising system prompt."""
    rendered: list[str] = []
    for idx, ex in enumerate(examples, start=1):
        rendered.append(
            f"Example {idx} ({ex.language.upper()}):\n"
            f"{ex.context}\n"
            f"User: {ex.question}\n"
            f"Assistant: {ex.answer}"
        )
    return "FEW-SHOT EXAMPLES:\n\n" + "\n\n---\n\n".join(rendered)


def build_advising_system_prompt(
    chunks: Sequence[RetrievedChunk],
    reply_language: Optional[ReplyLanguage] = None,
) -> str:
    """Assemble the advising system prompt: instructions, reply-language rule,
    reply-language few-shot examples, and context blocks."""
    language = reply_language or DEFAULT_REPLY_LANGUAGE
    examples = few_shot_examples_for(ADVISING_FEW_SHOT_EXAMPLES, language.language)
    return (
        f"{ADVISING_SYSTEM_INSTRUCTIONS}\n"
        f"{build_advising_language_rule(language)}\n\n"
        f"{format_few_shot_examples(examples)}\n\n"
        f"{format_advising_context_blocks(chunks)}"
    )


class AdvisingPromptBuilder:
    """Native Python :class:`PromptBuilder` for the academic advising RAG pipeline (Task 3.2)."""

    def __init__(self, prompt_version: str = ADVISING_PROMPT_VERSION) -> None:
        self.prompt_version = prompt_version

    def build(
        self,
        decision: RoutingDecision,
        history: Sequence[ChatMessage],
        chunks: Sequence[RetrievedChunk],
        message: str,
    ) -> PromptBundle:
        """Build a :class:`PromptBundle` with the advising system prompt, conversation history, and user turn."""
        _ = decision
        system_prompt = build_advising_system_prompt(
            chunks, resolve_reply_language(message)
        )
        messages: List[ChatMessage] = [
            ChatMessage(role=turn.role, content=turn.content)
            for turn in history
            if turn.role in ("user", "assistant") and turn.content.strip()
        ]
        messages.append(ChatMessage(role="user", content=message))
        return PromptBundle(
            system=system_prompt,
            messages=messages,
            prompt_version=self.prompt_version,
        )
