"""Versioned prompt templates and builders for Smart Campus RAG pipelines."""

from app.prompts.advising import (
    ADVISING_FEW_SHOT_EXAMPLES,
    ADVISING_INSUFFICIENT_CONTEXT_AR,
    ADVISING_INSUFFICIENT_CONTEXT_EN,
    ADVISING_PROMPT_VERSION,
    ADVISING_SYSTEM_INSTRUCTIONS,
    AdvisingPromptBuilder,
    FewShotExample,
    build_advising_system_prompt,
    format_advising_context_blocks,
    format_few_shot_examples,
    infer_chunk_section,
)
from app.prompts.chat_placeholder import (
    FALLBACK_NOT_FOUND_AR,
    FALLBACK_NOT_FOUND_EN,
    PLACEHOLDER_PROMPT_VERSION,
    PLACEHOLDER_SYSTEM_INSTRUCTIONS,
    build_placeholder_system_prompt,
    format_context_blocks,
)

__all__ = [
    "ADVISING_FEW_SHOT_EXAMPLES",
    "ADVISING_INSUFFICIENT_CONTEXT_AR",
    "ADVISING_INSUFFICIENT_CONTEXT_EN",
    "ADVISING_PROMPT_VERSION",
    "ADVISING_SYSTEM_INSTRUCTIONS",
    "AdvisingPromptBuilder",
    "FALLBACK_NOT_FOUND_AR",
    "FALLBACK_NOT_FOUND_EN",
    "FewShotExample",
    "PLACEHOLDER_PROMPT_VERSION",
    "PLACEHOLDER_SYSTEM_INSTRUCTIONS",
    "build_advising_system_prompt",
    "build_placeholder_system_prompt",
    "format_advising_context_blocks",
    "format_context_blocks",
    "format_few_shot_examples",
    "infer_chunk_section",
]

