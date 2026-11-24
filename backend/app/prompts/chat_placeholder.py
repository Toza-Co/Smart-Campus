"""General/unrouted fallback system prompt and context formatting (Task 7.2).

Serves as the fallback prompt for unrouted or ``general`` chat turns alongside
the dedicated advising (Task 3.2) and internships (Task 3.3) prompts.
"""

from __future__ import annotations

from typing import Sequence

from app.services.retrieval import RetrievedChunk

# Fallback prompt version for unrouted/general turns (advising and internships
# use dedicated prompts from Tasks 3.2 and 3.3).
PLACEHOLDER_PROMPT_VERSION = "placeholder-v0"

PLACEHOLDER_SYSTEM_INSTRUCTIONS = (
    "You are the Smart Campus academic and internships assistant. "
    "Answer the user's question ONLY using the numbered context blocks below. "
    "Cite every factual claim with its bracketed block number such as [1] or [2]. "
    "Always reply in the same language as the user's question (Arabic or English). "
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


def build_placeholder_system_prompt(chunks: Sequence[RetrievedChunk]) -> str:
    """Combine the placeholder instructions with numbered context blocks."""
    return f"{PLACEHOLDER_SYSTEM_INSTRUCTIONS}\n\n{format_context_blocks(chunks)}"
