"""Knowledge sources in ``campus_knowledge`` (``source_type`` column, Task 2.16).

``document`` rows are official text (bylaws, guidelines). ``teams_qa`` rows are
reviewed past internship Q&A pairs from Teams: reference text, not official
rules. This module is the one place that knows how a Teams Q&A row is stored
and shown, so ingestion, citations and prompts agree.

Privacy: a stored pair is ``"Question: <q>\\n\\nAnswer: <a>"``. The question is a
past student's message and is used only for matching (its embedding). Only
the answer is shown: in citation snippets and in the LLM context.
"""

from __future__ import annotations

from typing import Any, Optional

SOURCE_DOCUMENT = "document"
SOURCE_TEAMS_QA = "teams_qa"
SOURCE_TYPES = (SOURCE_DOCUMENT, SOURCE_TEAMS_QA)

TEAMS_QA_LABEL = "Past internship Q&A (Teams)"
TEAMS_QA_SECTION = "Past internship Q&A"
QUESTION_PREFIX = "Question: "
ANSWER_SEPARATOR = "\n\nAnswer: "


def is_teams_qa(chunk: Any) -> bool:
    return getattr(chunk, "source_type", SOURCE_DOCUMENT) == SOURCE_TEAMS_QA


def format_teams_qa_content(question: str, answer: str) -> str:
    return f"{QUESTION_PREFIX}{question.strip()}{ANSWER_SEPARATOR}{answer.strip()}"


def teams_qa_answer(content: str) -> str:
    """The answer part of a stored pair; never the question."""
    _, sep, answer = content.partition(ANSWER_SEPARATOR)
    return answer.strip() if sep else ""


def teams_qa_section(month: Optional[str]) -> str:
    """Citation section label: the month at most, never a finer date or a name."""
    return f"{TEAMS_QA_SECTION}, {month}" if month else TEAMS_QA_SECTION
