"""Versioned internships system prompt, few-shot examples, and context template (Task 3.3).

Native Python only (no LangChain). Enforces strict citation grounding over
retrieved ``campus_knowledge`` chunks in the ``internships`` domain:

* The model must answer ONLY from the supplied numbered context blocks.
* Every stated internship rule, external-course hour requirement, credit/duration
  figure, submission phase, or evaluation requirement must cite the bracketed
  context block ``[n]``, the source document, and the section/phase/track
  heading when present in the chunk.
* Never invent, guess, or extrapolate hours from credit counts/durations, URLs,
  deadlines, or approval policies not explicitly stated in the context.
* When the supplied context does not cover the question, explicitly state that
  the available internship guidelines do not contain the answer.
* Each context block carries ``chunk_id``, ``source``, ``section``, and ``pages``
  so every citation is traceable back to its exact database chunk.
"""

from __future__ import annotations

import re
from typing import List, Optional, Sequence

from app.llm.base import ChatMessage
from app.prompts.advising import FewShotExample, few_shot_examples_for
from app.prompts.chat_placeholder import DEFAULT_REPLY_LANGUAGE, build_reply_language_rule
from app.services.chat.protocols import PromptBundle, RoutingDecision
from app.services.knowledge_sources import (
    TEAMS_QA_LABEL,
    is_teams_qa,
    teams_qa_answer,
    teams_qa_section,
)
from app.services.language import ReplyLanguage, resolve_reply_language
from app.services.retrieval import RetrievedChunk

# v2 (Task 3.9): rule 5 states the per-turn resolved reply language (with the
# Modern Standard Arabic rule) and only reply-language few-shot examples are shown.
INTERNSHIPS_PROMPT_VERSION = "internships-v2"

# Fallback messages when context does not cover the question (aligned with
# advising.py and chat_placeholder.py).
INTERNSHIPS_INSUFFICIENT_CONTEXT_EN = (
    "The available internship guidelines do not contain enough information to "
    "answer this question. Please consult the ITCS Training & Internship "
    "Committee or the official internship guidelines."
)

INTERNSHIPS_INSUFFICIENT_CONTEXT_AR = (
    "عذراً، لا تتضمن لوائح وإرشادات التدريب المتاحة في السياق معلومات كافية "
    "للإجابة على هذا السؤال. يُرجى مراجعة لجنة التدريب بكلية تكنولوجيا "
    "المعلومات وعلوم الحاسب (ITCS) أو الدليل الرسمي للتدريب."
)

# Ordered section inference patterns for internships_guidelines_v10.md.
# Strict precedence prevents generic page headers or Page 6 bullets from
# overriding specific headings.
_PAGE_COMMENT_RE = re.compile(r"^\s*<!--\s*Page\s+\d+\s*-->\s*$", re.IGNORECASE)
_MARKDOWN_HEADING_RE = re.compile(r"(?:^|\n)\s*#{1,6}\s+([^\n]+)")
_PHASE_HEADING_RE = re.compile(
    r"(?:^|\n)\s*(Phase\s+[1-3]\s*:[^\n]+)",
    re.IGNORECASE,
)
_TRACK_TABLE_HEADING_RE = re.compile(
    r"(?:^|\n)\s*([A-C]\.\s*(?:Computer Science Internships|"
    r"Artificial Intelligence Internships|Biomedical Informatics))\s*(?=\n|$)",
    re.IGNORECASE,
)
_PROGRAM_SUBHEADING_RE = re.compile(
    r"(?:^|\n)\s*((?:Computer Science|Biomedical Informatics|"
    r"Artificial Intelligence)\s+Program\s*\([^)]+\))\s*:?\s*(?=\n|$)",
    re.IGNORECASE,
)
_TOP_LEVEL_SECTION_RE = re.compile(
    r"(?:^|\n)\s*(Specific Guidelines|General Instructions for Students|Introduction)"
    r"\s*(?=\n|$)",
    re.IGNORECASE,
)

INTERNSHIPS_FEW_SHOT_EXAMPLES: tuple[FewShotExample, ...] = (
    FewShotExample(
        language="en",
        context=(
            "[1] chunk_id=internships_guidelines_v10.md#0003 | "
            "source=internships_guidelines_v10.md | "
            "section=3. External Courses Enrollment | pages=4\n"
            "## 3. External Courses Enrollment\n"
            "Computer Science Program (COMM401 and CSCI490):\n"
            "- Students are required to commit around 120 hours for COMM401 course and "
            "80 hours for CSCI490 course when enrolling in external courses like those "
            "provided by Udacity, Coursera, or Udemy.\n"
            "- A certificate of course completion must be submitted as proof of enrollment "
            "and accomplishment."
        ),
        question=(
            "How many external course hours are required for COMM401 versus CSCI490, "
            "and what proof is needed?"
        ),
        answer=(
            "According to `internships_guidelines_v10.md` (**section: 3. External Courses "
            "Enrollment**, page 4) [1], Computer Science students taking external courses "
            "(such as via Udacity, Coursera, or Udemy) must complete around **120 hours** "
            "for **COMM401** and **80 hours** for **CSCI490**, and submit a **certificate "
            "of course completion** as proof [1]."
        ),
    ),
    FewShotExample(
        language="ar",
        context=(
            "[1] chunk_id=internships_guidelines_v10.md#0004 | "
            "source=internships_guidelines_v10.md | "
            "section=Artificial Intelligence Program (AIS390 and AIS490) | pages=4\n"
            "Artificial Intelligence Program (AIS390 and AIS490):\n"
            "- Students have the flexibility to choose between AIS390 or AIS490 as courses, "
            "with the other serving as a practical industrial internship. (Not both of them "
            "can be taken as courses)\n"
            "- For AIS390 or AIS490, students must commit about 80 hours when enrolling in "
            "external courses.\n"
            "- Submitting the certificate of completion for the course or internship is mandatory.\n\n"
            "[2] chunk_id=internships_guidelines_v10.md#0005 | "
            "source=internships_guidelines_v10.md | "
            "section=Phase 1: Before Training – Request for internship Approval | pages=5\n"
            "Phase 1: Before Training – Request for internship Approval\n"
            "Submit the signed form through the designated online submission system for "
            "approval by the ITCS Training & Internship Committee.\n"
            "Phase 2: After training – Submitting Reports\n"
            "3. External Course enrollment as an internship: Statement of Accomplishment/ "
            "Course Certificate and Student's report."
        ),
        question=(
            "هل يمكنني دراسة كل من AIS390 و AIS490 كدورات خارجية، وما هي المتطلبات قبل "
            "وبعد التدريب؟"
        ),
        answer=(
            "وفقاً لوثيقة `internships_guidelines_v10.md` (**قسم: Artificial Intelligence "
            "Program (AIS390 and AIS490)**، صفحة 4) [1]، **لا يمكن** أخذ المقررين معاً "
            "كدورات خارجية؛ بل يختار الطالب أحد المقررين (**AIS390** أو **AIS490**) "
            "كدورات خارجية بنحو **80 ساعة**، بينما يكون المقرر الآخر تدريباً صناعياً "
            "عملياً [1].\n"
            "وبحسب قسمي **Phase 1: Before Training – Request for internship Approval** "
            "و**Phase 2: After training – Submitting Reports** (صفحة 5) [2]، يجب قبل "
            "البدء تقديم نموذج طلب الموافقة إلكترونياً لاعتماده من لجنة التدريب (ITCS)، "
            "وبعد الانتهاء يجب تقديم شهادة إتمام الدورة (Statement of Accomplishment / "
            "Course Certificate) وتقرير الطالب [1], [2]."
        ),
    ),
    FewShotExample(
        language="en",
        context=(
            "[1] chunk_id=internships_guidelines_v10.md#0005 | "
            "source=internships_guidelines_v10.md | "
            "section=Phase 1: Before Training – Request for internship Approval | pages=5\n"
            "Phase 1: Before Training – Request for internship Approval\n"
            "1. Fill out the initial request form template.\n"
            "2. Submit the signed form through the designated online submission system for "
            "approval by the ITCS Training & Internship Committee [Link]."
        ),
        question="What is the exact URL of the online submission portal and the minimum paid stipend?",
        answer=(
            "The available internship guidelines do not state the actual online submission "
            "portal URL or any internship stipend policy (the excerpt from "
            "`internships_guidelines_v10.md`, **Phase 1: Before Training – Request for "
            "internship Approval**, page 5 [1], only references a placeholder `[Link]` "
            "for the submission system)."
        ),
    ),
    FewShotExample(
        language="ar",
        context=(
            "[1] chunk_id=internships_guidelines_v10.md#0006 | "
            "source=internships_guidelines_v10.md | "
            "section=Phase 3: Presentation | pages=5\n"
            "Phase 3: Presentation\n"
            "The committee will evaluate your reports and progress at the end of the "
            "semester in which you registered the course. You will have a 15-minute time "
            "slot to present your internship work."
        ),
        question="ما هو الموعد النهائي المحدد لتسليم تقارير التدريب في فصل الخريف؟",
        answer=(
            "عذراً، لا تتضمن إرشادات التدريب المتاحة في السياق تاريخاً محدداً للموعد "
            "النهائي لتسليم التقارير في فصل الخريف (المتوفر في "
            "`internships_guidelines_v10.md`، **Phase 3: Presentation**، صفحة 5 [1] "
            "يوضح فقط أن اللجنة تقيّم التقارير والتقدم في نهاية الفصل الدراسي المسجل فيه "
            "المقرر خلال عرض مدته 15 دقيقة)."
        ),
    ),
)

INTERNSHIPS_SYSTEM_INSTRUCTIONS = """You are the Smart Campus Internships & Training Assistant for Nile University's School of Information Technology and Computer Science (ITCS).

STRICT GROUNDING & CITATION RULES (MANDATORY):
1. SOURCE-ONLY ANSWERS: Answer the user's question ONLY using facts explicitly stated in the numbered Context blocks below. Do NOT use outside knowledge, assumptions, or extrapolation.
2. TRACEABLE CITATIONS FOR EVERY RULE: For every internship rule, track option, external-course hour requirement, credit/duration figure, workflow phase, or submission requirement you state, you MUST cite:
   - The bracketed context block index (e.g., `[1]`, `[2]`),
   - The source document name (`source=...`), and
   - The exact section, phase, or track heading (`section=...`, e.g., `3. External Courses Enrollment`, `Phase 1: ...`, `A. Computer Science Internships`) when present in that context block.
3. ZERO INVENTED DETAILS & NUMERIC PRECISION:
   - NEVER invent, guess, or extrapolate hour counts, submission portal URLs, semester deadlines, form names, credit values, or approval policies not explicitly stated in the Context blocks.
   - NEVER derive external-course hours from credit hours or internship months (for example, `COMM401` is 3 Cr / 1 month yet requires ~120 external hours, whereas `CSCI490` is 2 Cr / 2 months yet requires ~80 external hours—always report the exact figures stated in the chunks).
   - Preserve track-specific signature and stamp requirements accurately (e.g., industrial supervisor evaluation must be signed and stamped; research supervisor evaluation must be signed; Phase 1 supervisor signature applies to industrial and research internships).
4. INSUFFICIENT CONTEXT ABSTENTION: If the provided context blocks do not contain enough information to answer the question (or part of it), state clearly that the available internship guidelines do not cover it. Never guess or fill in missing details."""

# Rendered only when the context holds a past Q&A block (Task 2.16).
INTERNSHIPS_PAST_QA_RULE = (
    "PAST Q&A BLOCKS: Context blocks marked `type=past_qa` are past answers from "
    "the internship Teams channel, not official rules. Prefer the official "
    "guideline blocks; if you use a past answer, say it comes from a past "
    "internship Q&A and cite its `[n]`."
)

# Rule 5 is rendered per turn by build_reply_language_rule() (Task 3.9).
INTERNSHIPS_KEEP_FORMS = (
    "official course codes (`COMM401`, `CSCI490`, `AIS390`, `AIS490`, `BMD490`), "
    "platform names (`Udacity`, `Coursera`, `Udemy`, `Datacamp`), and `ITCS`"
)


def build_internships_language_rule(reply_language: ReplyLanguage) -> str:
    """Rule 5 of the internships prompt for the resolved reply language."""
    return "5. " + build_reply_language_rule(
        reply_language, keep_forms=INTERNSHIPS_KEEP_FORMS
    )


def infer_internships_chunk_section(chunk: RetrievedChunk) -> Optional[str]:
    """Return ``chunk.section`` if set, or extract an explicit internships heading.

    Precedence order:
    1. ``chunk.section`` (non-blank)
    2. ``chunk.section_hierarchy`` (joined if sequence, stripped if string)
    3. Markdown ``#`` heading (skipping ``<!-- Page N -->`` comments)
    4. Line-anchored ``Phase [1-3]: ...`` heading
    5. Line-anchored track table heading (``A. ...``, ``B. ...``, ``C. ...``)
    6. Line-anchored program subheading (e.g. ``Computer Science Program (COMM401 and CSCI490)``)
    7. Full-line anchored top-level section label (``Specific Guidelines``,
       ``General Instructions for Students``, ``Introduction``)

    Never fabricates a heading when none of the above matches.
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

    for md_match in _MARKDOWN_HEADING_RE.finditer(chunk.content):
        heading = " ".join(md_match.group(1).split()).strip()
        if heading and not _PAGE_COMMENT_RE.match(heading):
            return heading

    phase_match = _PHASE_HEADING_RE.search(chunk.content)
    if phase_match:
        return " ".join(phase_match.group(1).split()).strip()

    track_match = _TRACK_TABLE_HEADING_RE.search(chunk.content)
    if track_match:
        return " ".join(track_match.group(1).split()).strip()

    program_match = _PROGRAM_SUBHEADING_RE.search(chunk.content)
    if program_match:
        return " ".join(program_match.group(1).split()).strip(" :")

    top_match = _TOP_LEVEL_SECTION_RE.search(chunk.content)
    if top_match:
        return " ".join(top_match.group(1).split()).strip()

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


def format_internships_context_blocks(chunks: Sequence[RetrievedChunk]) -> str:
    """Format retrieved chunks into traceable numbered blocks carrying ``chunk_id``, ``source``, and ``section``."""
    if not chunks:
        return "Context:\n(none)"

    blocks: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        if is_teams_qa(chunk):
            # Past Q&A (Task 2.16): only the answer goes to the LLM; the past
            # student's question is used for matching and never sent.
            header = (
                f"[{idx}] chunk_id={chunk.chunk_id} | "
                f"source={TEAMS_QA_LABEL} | "
                f"section={teams_qa_section(getattr(chunk, 'source_month', None))} | "
                "type=past_qa"
            )
            blocks.append(f"{header}\n{teams_qa_answer(chunk.content)}")
            continue
        section = infer_internships_chunk_section(chunk)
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


def format_internships_few_shot_examples(
    examples: Sequence[FewShotExample] = INTERNSHIPS_FEW_SHOT_EXAMPLES,
) -> str:
    """Render bilingual few-shot examples for the internships system prompt."""
    rendered: list[str] = []
    for idx, ex in enumerate(examples, start=1):
        rendered.append(
            f"Example {idx} ({ex.language.upper()}):\n"
            f"{ex.context}\n"
            f"User: {ex.question}\n"
            f"Assistant: {ex.answer}"
        )
    return "FEW-SHOT EXAMPLES:\n\n" + "\n\n---\n\n".join(rendered)


def build_internships_system_prompt(
    chunks: Sequence[RetrievedChunk],
    reply_language: Optional[ReplyLanguage] = None,
) -> str:
    """Assemble the internships system prompt: instructions, reply-language rule,
    reply-language few-shot examples, and context blocks."""
    language = reply_language or DEFAULT_REPLY_LANGUAGE
    examples = few_shot_examples_for(INTERNSHIPS_FEW_SHOT_EXAMPLES, language.language)
    # Added only when a past Q&A block is in the context, so every other prompt
    # is byte-for-byte unchanged (Task 2.16).
    past_qa_rule = (
        f"{INTERNSHIPS_PAST_QA_RULE}\n"
        if any(is_teams_qa(chunk) for chunk in chunks)
        else ""
    )
    return (
        f"{INTERNSHIPS_SYSTEM_INSTRUCTIONS}\n"
        f"{past_qa_rule}"
        f"{build_internships_language_rule(language)}\n\n"
        f"{format_internships_few_shot_examples(examples)}\n\n"
        f"{format_internships_context_blocks(chunks)}"
    )


class InternshipsPromptBuilder:
    """Native Python :class:`PromptBuilder` for the internships RAG pipeline (Task 3.3)."""

    def __init__(self, prompt_version: str = INTERNSHIPS_PROMPT_VERSION) -> None:
        self.prompt_version = prompt_version

    def build(
        self,
        decision: RoutingDecision,
        history: Sequence[ChatMessage],
        chunks: Sequence[RetrievedChunk],
        message: str,
    ) -> PromptBundle:
        """Build a :class:`PromptBundle` with the internships system prompt, conversation history, and user turn."""
        _ = decision
        system_prompt = build_internships_system_prompt(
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
