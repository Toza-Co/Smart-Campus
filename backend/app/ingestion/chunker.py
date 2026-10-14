"""Semantic chunking for the Smart Campus RAG ingestion pipeline.

Splits already-parsed text (Markdown / plain text) into chunks of roughly
``CHUNK_TOKENS`` tokens with ``CHUNK_OVERLAP_TOKENS`` tokens of overlap between
consecutive chunks of the same file.

Tokenization uses the *bge-m3* tokenizer
(``transformers.AutoTokenizer.from_pretrained("BAAI/bge-m3")``) with
``add_special_tokens=False``, because Arabic tokenizes very differently from
English (and very differently from tiktoken). The tokenizer is loaded lazily:
unit tests inject a tiny fake tokenizer and never download the model.

Split hierarchy (first match wins):

1. headings / sections (Markdown ``#`` lines),
2. paragraphs (blank-line separated blocks; tables and lists are kept intact),
3. sentences (delimiters include Arabic ``؟`` / ``۔`` and newlines),
4. a hard token-window split at word boundaries (never mid-word).

A chunk's ``content`` is always a verbatim slice of the original input text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from app.ingestion.normalize import Language, detect_language


class TokenCounter(Protocol):
    """Anything that can count tokens in a string (bge-m3 tokenizer or a fake)."""

    def count_tokens(self, text: str) -> int:
        """Return the number of model tokens in ``text``."""
        ...


@dataclass(frozen=True)
class Chunk:
    """A single chunk produced by :func:`chunk_text`.

    ``content`` is the original, unmodified text (a verbatim slice of the
    source file). ``token_count`` is the count produced by the tokenizer.
    """

    index: int
    content: str
    token_count: int

    @property
    def language(self) -> Language:
        """Detected language of this chunk ('ar' | 'en' | 'mixed')."""
        return detect_language(self.content)


_DEFAULT_TOLERANCE = 0.10

# Markdown heading: optional list/blockquote whitespace then 1-6 ``#``.
_HEADING_RE = re.compile(r"^\s{0,3}#+\s", re.MULTILINE)
# A blank line (used to split paragraphs / blocks).
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")
# Sentence-ending punctuation, including the Arabic question mark (؟) and the
# Arabic/Urdu full stop (۔).
_SENTENCE_END_CHARS = ".!?؟۔"
# Word (non-whitespace run) plus any trailing whitespace, so re-joining the
# captured slices reproduces the original text.
_WORD_RE = re.compile(r"\S+\s*")
# Table row (Markdown pipe table) OR list item (``- `` / ``* `` / ``1. `` ...).
_TABLE_OR_LIST_RE = re.compile(r"^\s*(\||[-*+] |\d+[.)] )", re.MULTILINE)


class BgeM3Tokenizer:
    """Lazily-loading bge-m3 tokenizer (``BAAI/bge-m3``).

    Loads ``transformers.AutoTokenizer`` on first use so that importing this
    module never pulls in ``transformers``/PyTorch or downloads any model.
    """

    def __init__(self) -> None:
        self._tokenizer: object | None = None

    def _load(self) -> object:
        # Imported lazily so unit tests and CI never import transformers.
        from transformers import AutoTokenizer

        return AutoTokenizer.from_pretrained("BAAI/bge-m3")

    def count_tokens(self, text: str) -> int:
        """Count bge-m3 tokens in ``text`` (``add_special_tokens=False``)."""
        if self._tokenizer is None:
            self._tokenizer = self._load()
        # AutoTokenizer.__call__ returns a BatchEncoding with ``input_ids``.
        encoding = self._tokenizer(  # type: ignore[operator]
            text, add_special_tokens=False
        )
        return len(encoding["input_ids"])


# --------------------------------------------------------------------------- #
# Splitting helpers (each returns a contiguous partition of its input)
# --------------------------------------------------------------------------- #
def split_blocks(text: str) -> list[str]:
    """Split ``text`` into blank-line-delimited blocks (contiguous slices).

    Blank lines are attached to the preceding block so concatenating the blocks
    reproduces the original text. Block detection (headings, tables, lists)
    therefore works on any non-blank content.
    """
    blocks: list[str] = []
    current: list[str] = []
    for line in text.splitlines(keepends=True):
        if not line.strip():
            # Blank line: close the current block (and keep the blank line).
            current.append(line)
            if any(part.strip() for part in current):
                blocks.append("".join(current))
            current = []
        else:
            current.append(line)
    if any(part.strip() for part in current):
        blocks.append("".join(current))
    return blocks


def split_sentences(text: str) -> list[str]:
    """Split prose ``text`` at sentence boundaries (contiguous slices).

    Sentence delimiters are ``. ! ?`` plus the Arabic ``؟`` (U+061F) and the
    Arabic/Urdu full stop ``۔`` (U+06D4), and a newline is always a boundary.
    The delimiter and any following whitespace stay with the preceding
    sentence, so concatenating the result reproduces ``text`` verbatim.
    """
    if not text:
        return []
    parts: list[str] = []
    start = 0
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in _SENTENCE_END_CHARS:
            # Break here only when followed by whitespace/end (ignores "3.0").
            if i + 1 >= n or text[i + 1].isspace():
                j = i + 1
                while j < n and text[j].isspace():
                    j += 1
                parts.append(text[start:j])
                start = j
                i = j
                continue
        elif ch == "\n":
            parts.append(text[start : i + 1])
            start = i + 1
        i += 1
    if start < n:
        parts.append(text[start:])
    return [p for p in parts if p]


def _split_word_windows(text: str, tokenizer: TokenCounter, limit: int) -> list[str]:
    """Hard fallback: split ``text`` into token windows at word boundaries.

    Never cuts mid-word. Each window is at most ``limit`` tokens (except a
    single word longer than ``limit``, which is left alone).
    """
    words = _WORD_RE.findall(text)
    if not words:
        return [text] if text else []
    windows: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for word in words:
        wc = tokenizer.count_tokens(word)
        if current and current_tokens + wc > limit:
            windows.append("".join(current))
            current = []
            current_tokens = 0
        current.append(word)
        current_tokens += wc
    if current:
        windows.append("".join(current))
    return windows


def _split_lines_greedy(text: str, tokenizer: TokenCounter, limit: int) -> list[str]:
    """Group consecutive lines into sub-blocks of at most ``limit`` tokens.

    Used for tables/lists so that rows and list items stay together whenever
    they fit within the token limit.
    """
    lines = text.splitlines(keepends=True)
    groups: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for line in lines:
        lc = tokenizer.count_tokens(line)
        if current and current_tokens + lc > limit:
            groups.append("".join(current))
            current = []
            current_tokens = 0
        current.append(line)
        current_tokens += lc
    if current:
        groups.append("".join(current))
    return groups


def build_units(text: str, tokenizer: TokenCounter, target: int) -> list[str]:
    """Partition ``text`` into unit slices ready for greedy chunk packing.

    Each returned unit is at most ``target`` tokens (within tolerance applied
    later) and is a verbatim slice of ``text``.
    """
    units: list[str] = []
    for block in split_blocks(text):
        if tokenizer.count_tokens(block) <= target:
            units.append(block)
        elif _HEADING_RE.match(block.lstrip("\n")):
            # Headings are short; keep them atomic.
            units.append(block)
        elif _TABLE_OR_LIST_RE.search(block):
            units.extend(_split_lines_greedy(block, tokenizer, target))
        else:
            for sentence in split_sentences(block):
                if tokenizer.count_tokens(sentence) <= target:
                    units.append(sentence)
                else:
                    units.extend(_split_word_windows(sentence, tokenizer, target))
    return [u for u in units if u]


def _overlap_prefix(text: str, tokenizer: TokenCounter, n_tokens: int) -> str:
    """Return the trailing ~``n_tokens`` tokens of ``text`` (word-aligned).

    Returns *at most* ``n_tokens`` tokens; never cuts mid-word.
    """
    if not text or n_tokens <= 0:
        return ""
    if tokenizer.count_tokens(text) <= n_tokens:
        return text
    words = _WORD_RE.findall(text)
    taken: list[str] = []
    total = 0
    for word in reversed(words):
        word_tokens = tokenizer.count_tokens(word)
        if total + word_tokens > n_tokens:
            break
        total += word_tokens
        taken.append(word)
    return "".join(reversed(taken))


def chunk_text(
    text: str,
    tokenizer: TokenCounter,
    chunk_tokens: int,
    overlap_tokens: int,
    tolerance: float = _DEFAULT_TOLERANCE,
) -> list[Chunk]:
    """Chunk ``text`` into :class:`Chunk` objects.

    Args:
        text: Original input text.
        tokenizer: Token counter (real bge-m3 tokenizer or a fake).
        chunk_tokens: Target token count per chunk.
        overlap_tokens: Tokens of overlap between consecutive chunks.
        tolerance: Relative size tolerance (a chunk may exceed ``chunk_tokens``
            by at most ``chunk_tokens * tolerance``, enforced by the caller's
            unit splitting; used only to report the configured hard cap).

    Returns:
        Ordered list of chunks. ``chunk[0].content`` starts the file; each
        subsequent chunk begins with the overlap of the previous chunk.
    """
    if chunk_tokens <= 0:
        raise ValueError("chunk_tokens must be positive")
    units = build_units(text, tokenizer, chunk_tokens)

    chunks: list[Chunk] = []
    prefix = ""
    prefix_tokens = 0
    current: list[str] = []
    current_tokens = 0

    def _emit() -> None:
        chunks.append(
            Chunk(
                len(chunks), prefix + "".join(current), prefix_tokens + current_tokens
            )
        )

    for unit in units:
        unit_tokens = tokenizer.count_tokens(unit)
        if current and prefix_tokens + current_tokens + unit_tokens > chunk_tokens:
            _emit()
            prefix = _overlap_prefix(
                prefix + "".join(current), tokenizer, overlap_tokens
            )
            prefix_tokens = tokenizer.count_tokens(prefix)
            current = []
            current_tokens = 0
        current.append(unit)
        current_tokens += unit_tokens
    if current:
        _emit()
    return chunks
