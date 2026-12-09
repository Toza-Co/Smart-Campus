"""General/unrouted fallback system prompt and context formatting (Task 7.2).

Serves as the fallback prompt for unrouted or ``general`` chat turns alongside
the dedicated advising (Task 3.2) and internships (Task 3.3) prompts.
"""

from __future__ import annotations

from typing import Optional, Sequence

from app.services.language import ReplyLanguage, resolve_reply_language
from app.services.retrieval import RetrievedChunk

# Fallback prompt version for unrouted/general turns (advising and internships
# use dedicated prompts from Tasks 3.2 and 3.3). v1 (Task 3.9): the reply
# language is resolved per turn and stated in the system prompt.
PLACEHOLDER_PROMPT_VERSION = "placeholder-v1"

DEFAULT_REPLY_LANGUAGE = ReplyLanguage(language="en", reason="no_letters")

PLACEHOLDER_SYSTEM_INSTRUCTIONS = (
    "You are the Smart Campus academic and internships assistant. "
    "Answer the user's question ONLY using the numbered context blocks below. "
    "Cite every factual claim with its bracketed block number such as [1] or [2]. "
    "If the provided context blocks do not contain enough information to answer "
    "the question, state clearly that you cannot find the information in the "
    "available campus documents."
)

FALLBACK_NOT_FOUND_EN = (
    "I could not find relevant information in the available campus documents "
    "to answer your question."
)

FALLBACK_NOT_FOUND_AR = (
    "عذراً، لم أتمكن من العثور على معلومات ذات صلة في الوثائق الجامعية المتاحة "
    "للإجابة على سؤالك."
)


def build_reply_language_rule(
    reply_language: ReplyLanguage,
    *,
    keep_forms: str = "course codes, grade symbols and article numbers",
    label: str = "REPLY LANGUAGE",
) -> str:
    """Render the per-turn reply-language rule placed inside the system prompt.

    States the resolved language by name, the Modern Standard Arabic rule, the
    rule to keep codes and symbols in standard form, and that cited document
    names and headings are copied from the context blocks, not translated.
    """
    return (
        f"{label}: Write your entire answer in {reply_language.name}, even when "
        "the context blocks are in a different language (translate their "
        "content, do not quote it in the other language). "
        "Whenever you answer in Arabic, use Modern Standard Arabic (الفصحى), "
        "even if the question is written in Egyptian or another dialect. "
        f"Keep {keep_forms} in their standard form. "
        "Cite source document names (`source=...`) and section or article "
        "headings exactly as they appear in the context blocks, without "
        "translating them."
    )


def fallback_not_found_message(text: str) -> str:
    """Not-found fallback in the reply language resolved from ``text``."""
    if resolve_reply_language(text).language == "ar":
        return FALLBACK_NOT_FOUND_AR
    return FALLBACK_NOT_FOUND_EN


def format_context_blocks(chunks: Sequence[RetrievedChunk]) -> str:
    """Format retrieved chunks as numbered ``[1]``, ``[2]``, ... blocks."""
    if not chunks:
        return "Context:\n(none)"

    blocks: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        section = chunk.section
        if section is None:
            hierarchy = getattr(chunk, "section_hierarchy", None)
            if isinstance(hierarchy, (list, tuple)) and hierarchy:
                section = " > ".join(str(part) for part in hierarchy if str(part))
            elif isinstance(hierarchy, str) and hierarchy.strip():
                section = hierarchy.strip()
        section_label = section if section else "N/A"

        raw_pages = getattr(chunk, "page_numbers", None)
        if isinstance(raw_pages, (list, tuple)) and raw_pages:
            pages_label = ", ".join(str(p) for p in raw_pages)
        else:
            pages_label = "N/A"

        header = (
            f"[{idx}] source={chunk.source_file} | "
            f"section={section_label} | pages={pages_label}"
        )
        blocks.append(f"{header}\n{chunk.content.strip()}")

    return "Context:\n" + "\n\n".join(blocks)


def build_placeholder_system_prompt(
    chunks: Sequence[RetrievedChunk],
    reply_language: Optional[ReplyLanguage] = None,
) -> str:
    """Combine the placeholder instructions, the reply-language rule and the context blocks."""
    rule = build_reply_language_rule(reply_language or DEFAULT_REPLY_LANGUAGE)
    return (
        f"{PLACEHOLDER_SYSTEM_INSTRUCTIONS}\n{rule}\n\n"
        f"{format_context_blocks(chunks)}"
    )
