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

1. page boundaries (``<!-- Page N -->`` markers). A jump to a non-contiguous
   page (for example page 64 -> page 106 in a concatenated source file) is a
   hard boundary: overlap never bridges it.
2. headings / sections (Markdown ``#`` lines); a heading is always packed with
   the first unit that follows it.
3. paragraphs (blank-line separated blocks).
4. tables (Markdown pipe tables): rows are kept intact and the header row is
   repeated at the start of every continuation chunk.
5. lists (one line per item) and prose sentences.
6. a hard token-window split at word boundaries (never mid-word).

A chunk's ``content`` is normally a verbatim slice of the original input text.
The only exceptions are (a) the overlap prefix shared with the previous chunk
and (b) repeated table header rows, which are duplicated on purpose so every
table continuation is self-describing.
"""

from __future__ import annotations

import functools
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

    ``content`` is the original text (a verbatim slice, plus any intentional
    overlap / repeated table header). ``token_count`` is the count produced by
    the tokenizer. ``page_start`` / ``page_end`` are the 1-based PDF page
    numbers covered by the chunk's own (non-overlap) content, when the source
    carries ``<!-- Page N -->`` markers.
    """

    index: int
    content: str
    token_count: int
    page_start: int | None = None
    page_end: int | None = None

    @property
    def language(self) -> Language:
        """Detected language of this chunk ('ar' | 'en' | 'mixed')."""
        return detect_language(self.content)

    @property
    def embedding_text(self) -> str:
        """Text sent to the embedder.

        Page markers are removed.  For table chunks, single-cell label rows
        and the short title prose above the table are hoisted to the top as one
        plain sentence.  A raw table is mostly pipes, course codes and numbers;
        the hoisted sentence gives the embedder the natural-language signal the
        table body lacks.  Stored ``content`` is unchanged.
        """
        body = _PAGE_MARKER_RE.sub("", self.content).strip()
        labels = _embedding_label_lines(self.content)
        if not labels:
            return body
        sentence = _labels_to_sentence(labels)
        if not sentence:
            return body
        return f"{sentence}\n\n{body}"


# Chunk *content* budget, not the model window.  ``EMBED_MAX_SEQ_LENGTH`` is
# 768: 600 content tokens + the hoisted label sentence (at most
# ``_EMBED_SENTENCE_MAX_WORDS`` = 48 words) + ``<s>``/``</s>`` must fit inside
# it.  Keeping this below the window is what prevents silent tail truncation;
# raising it requires raising the window too (see test_embedder.py).
_EMBEDDER_MAX_TOKENS = 600

# A short prose run directly above a table is a title/label for that table
# (e.g. ``Basic Computing Sciences (38 credit hours)`` /
# ``Compulsory: 38 credit hours``).  Longer prose is a real paragraph and must
# not be dragged into the table.
_TABLE_TITLE_MAX_TOKENS = 40

# Markdown heading: optional list/blockquote whitespace then 1-6 ``#``.
_HEADING_RE = re.compile(r"^\s{0,3}#+\s", re.MULTILINE)
# A blank line (used to split paragraphs / blocks).
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")
# Sentence-ending punctuation, including the Arabic question mark (؟) and the
# Arabic/Urdu full stop (۔).
_SENTENCE_END_CHARS = ".!?؟۔"
# Abbreviations whose trailing period does not end a sentence.  Without this,
# "See Art. 5" and "Univ. policy" split into two units (harmless for packing,
# but noisy for overlap and sentence-based splitting).
_ABBREVIATIONS = frozenset(
    {
        "art",
        "ch",
        "dr",
        "eq",
        "etc",
        "fig",
        "mr",
        "mrs",
        "ms",
        "no",
        "p",
        "pp",
        "prof",
        "sec",
        "univ",
        "vol",
        "vs",
    }
)
# Word (non-whitespace run) plus any trailing whitespace, so re-joining the
# captured slices reproduces the original text.
_WORD_RE = re.compile(r"\S+\s*")
# List item (``- `` / ``* `` / ``1. `` ...).
_LIST_LINE_RE = re.compile(r"^\s*([-*+] |\d+[.)] )", re.MULTILINE)
# Markdown pipe-table row and its separator row.
_TABLE_ROW_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_LINE_RE = re.compile(r"^\s*\|(?:\s*:?-{3,}:?\s*\|)+\s*$")
# Page marker written by ``document_parser.render_markdown``.  Blank and
# failed pages carry a suffix (``<!-- Page 3: no extractable text -->``), so
# the suffix must be optional or page contiguity would break around them.
_PAGE_MARKER_RE = re.compile(r"<!--\s*Page\s+(\d+)(?::[^>]*?)?\s*-->")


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

    @functools.lru_cache(maxsize=8192)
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


def _is_abbreviation(text: str, start: int, dot_index: int) -> bool:
    """True when the period at ``dot_index`` ends a known abbreviation."""
    j = dot_index - 1
    while j >= start and text[j].isalpha():
        j -= 1
    return text[j + 1 : dot_index].lower() in _ABBREVIATIONS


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
                if ch == "." and _is_abbreviation(text, start, i):
                    i += 1
                    continue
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

    Used for lists so that list items stay together whenever they fit within
    the token limit.  A single line longer than ``limit`` is itself split at
    word boundaries (table rows are never split here; they are handled by
    :func:`_split_table_run`).
    """
    lines = text.splitlines(keepends=True)
    groups: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for line in lines:
        line_tokens = tokenizer.count_tokens(line)
        if line_tokens > limit and not _is_table_row(line):
            if current:
                groups.append("".join(current))
                current = []
                current_tokens = 0
            groups.extend(_split_word_windows(line, tokenizer, limit))
            continue
        if current and current_tokens + line_tokens > limit:
            groups.append("".join(current))
            current = []
            current_tokens = 0
        current.append(line)
        current_tokens += line_tokens
    if current:
        groups.append("".join(current))
    return groups


def _is_table_row(line: str) -> bool:
    return bool(_TABLE_ROW_LINE_RE.match(line))


def _is_table_separator(line: str) -> bool:
    return bool(_TABLE_SEP_LINE_RE.match(line))


_COURSE_CODE_CELL_RE = re.compile(
    r"^[A-Z]{2,5}(?:\s*/\s*[A-Z]{2,5})?\s*\d{1,4}(?:xx)?$"
)


def _table_cells(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]


def _is_table_label_row(line: str) -> bool:
    """True for a single-cell table row that labels the rows below it.

    The parser lifts section titles out of requirement tables, but labels such
    as ``Select 15 credit hours`` and ``Pool 1 – General Pool`` remain
    single-cell rows inside the table body.
    """
    if not _is_table_row(line) or _is_table_separator(line):
        return False
    return sum(1 for cell in _table_cells(line) if cell.strip()) == 1


_GROUP_LABEL_RE = re.compile(
    r"(?i)\b(?:pool|track)\s*\d|compulsory|elective"
)

# A hoisted label must be short.  A long single-cell row is usually a merged
# paragraph cell (for example a course aim), not a section label, and hoisting
# it would duplicate most of the chunk and push the body past the embedder's
# 600-token window.
_EMBED_LABEL_MAX_WORDS = 12
_EMBED_TITLE_RUN_MAX = 3
_EMBED_SENTENCE_MAX_WORDS = 48
_EMBED_SKIP_LABELS = {
    "course code",
    "course title",
    "course aim",
    "course contents",
    "prerequisite",
    "prerequisites",
    "credit hours",
    "contact hours",
    "lecture",
    "tutorial",
    "lab",
    "description",
    "notes",
}


def _plain_label(text: str) -> str:
    return " ".join(text.split())


def _clean_label_part(text: str) -> str:
    """Trim a label and drop trailing punctuation before joining."""
    return _plain_label(text).rstrip(".:;،؟۔").strip()


def _label_key(text: str) -> str:
    return _clean_label_part(text).casefold()


def _is_group_label(text: str) -> bool:
    return bool(_GROUP_LABEL_RE.search(text))


# A chunk with no data row and no prose is table scaffolding: a repeated
# header, a section title, or a totals row.  Defect A deliberately starts a
# new chunk at every label block, so a block that is not followed by data can
# become a tiny chunk that matches queries loosely.  Such fragments are merged
# into a neighbour (see ``_merge_content_free_chunks``).
_SCAFFOLD_WORDS = frozenset(
    {
        "total",
        "credit",
        "credits",
        "hour",
        "hours",
        "course",
        "courses",
        "code",
        "title",
        "titles",
        "prerequisite",
        "prerequisites",
        "contact",
        "lecture",
        "lectures",
        "tutorial",
        "tutorials",
        "lab",
        "labs",
        "semester",
        "year",
        "first",
        "second",
        "third",
        "fourth",
        "summer",
        "fall",
        "spring",
        "and",
        "or",
        "of",
        "the",
        "in",
        "for",
        "i",
        "ii",
        "iii",
        "iv",
        "v",
        "vi",
        "vii",
        "viii",
        "ix",
        "x",
    }
)
_TOTALS_CELL_RE = re.compile(
    r"(?i)^(?:total|total\s+credits?|total\s+hours|hours?)$"
)
_CREDIT_CELL_RE = re.compile(r"(?i)^credits?$")
_COURSE_CODE_ANY_RE = re.compile(r"\b[A-Z]{2,5}\s*\d{2,4}\b")


def _is_scaffold_cell(cell: str) -> bool:
    """True for a cell that carries no meaning beyond table structure."""
    text = _plain_label(cell)
    if not text:
        return True
    if _COURSE_CODE_ANY_RE.search(text):
        return False
    words = [word.strip(".-/") for word in text.split()]
    if not words:
        return True
    return all(
        word.casefold() in _SCAFFOLD_WORDS or word.isdigit() for word in words
    )


def _has_data_row(content: str) -> bool:
    """True when a table row carries at least one non-structural value."""
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or _PAGE_MARKER_RE.fullmatch(stripped):
            continue
        if not _is_table_row(stripped) or _is_table_separator(stripped):
            continue
        cells = [cell for cell in _table_cells(stripped) if cell.strip()]
        if len(cells) >= 2 and any(
            not _is_scaffold_cell(cell) for cell in cells
        ):
            return True
    return False


def _has_prose_line(content: str) -> bool:
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or _PAGE_MARKER_RE.fullmatch(stripped):
            continue
        if _is_table_row(stripped):
            continue
        return True
    return False


def _is_content_free(content: str) -> bool:
    """True for a chunk made only of table scaffolding (no data, no prose)."""
    return not _has_data_row(content) and not _has_prose_line(content)


def _is_totals_fragment(content: str) -> bool:
    """True when a content-free chunk ends a table (TOTAL / CREDIT / HOURS)."""
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or not _is_table_row(stripped):
            continue
        if _is_table_separator(stripped):
            continue
        cells = [cell.strip() for cell in _table_cells(stripped)]
        if any(_TOTALS_CELL_RE.fullmatch(cell) for cell in cells):
            return True
        # ``|  | CREDIT | 18 |`` is a totals row; a header's ``Credits`` cell
        # has no numeric sibling and is not.
        if any(_CREDIT_CELL_RE.fullmatch(cell) for cell in cells) and any(
            cell.isdigit() for cell in cells
        ):
            return True
    return False


def _content_free_kind(content: str) -> str | None:
    if not _is_content_free(content):
        return None
    return "tail" if _is_totals_fragment(content) else "head"


def _leading_table_header(content: str) -> tuple[str, str]:
    """Return ``(header, body)`` for a leading header row plus separator."""
    lines = content.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped and not _PAGE_MARKER_RE.fullmatch(stripped):
            break
        index += 1
    if (
        index + 1 < len(lines)
        and _is_table_row(lines[index])
        and _is_table_separator(lines[index + 1])
    ):
        return "".join(lines[: index + 2]), "".join(lines[index + 2 :])
    return "", content


def _strip_overlap(
    body: str, previous: str, tokenizer: TokenCounter, n_tokens: int
) -> str:
    if not body or n_tokens <= 0:
        return body
    prefix = _overlap_prefix(previous, tokenizer, n_tokens)
    if prefix and body.startswith(prefix):
        return body[len(prefix) :]
    return body


def _min_page(left: int | None, right: int | None) -> int | None:
    if left is None:
        return right
    if right is None:
        return left
    return min(left, right)


def _max_page(left: int | None, right: int | None) -> int | None:
    if left is None:
        return right
    if right is None:
        return left
    return max(left, right)


def _merge_content_free_chunks(
    chunks: list["Chunk"],
    tokenizer: TokenCounter,
    overlap_tokens: int,
    hard_cap: int,
) -> list["Chunk"]:
    """Absorb table-scaffolding chunks into a neighbouring chunk.

    Totals fragments (``TOTAL`` / ``CREDIT`` / ``HOURS``) join the previous
    chunk; title/header fragments join the next one.  A merge is skipped when
    it would exceed ``hard_cap``, so the fragment stays separate rather than
    producing an over-cap chunk.
    """
    if len(chunks) < 2:
        return chunks
    kinds = [_content_free_kind(chunk.content) for chunk in chunks]
    if not any(kind is not None for kind in kinds):
        return chunks

    def resolve(index: int) -> int | None:
        """Follow content-free chunks to a substantive target."""
        seen: set[int] = set()
        current = index
        while kinds[current] is not None:
            if current in seen:
                return None
            seen.add(current)
            neighbour = (
                current - 1 if kinds[current] == "tail" else current + 1
            )
            if neighbour < 0 or neighbour >= len(chunks):
                neighbour = (
                    current + 1 if kinds[current] == "tail" else current - 1
                )
            if neighbour < 0 or neighbour >= len(chunks):
                return None
            current = neighbour
        return current

    groups: dict[int, list[int]] = {}
    for index in range(len(chunks)):
        if kinds[index] is None:
            groups.setdefault(index, [index])
    for index in range(len(chunks)):
        if kinds[index] is None:
            continue
        target = resolve(index)
        if target is None:
            groups.setdefault(index, [index])
        else:
            groups.setdefault(target, [target]).append(index)

    merged: list[Chunk] = []
    for members in (
        sorted(members) for _, members in sorted(groups.items())
    ):
        if len(members) == 1:
            merged.append(chunks[members[0]])
            continue
        base = chunks[members[0]]
        content = base.content
        page_start, page_end = base.page_start, base.page_end
        for member in members[1:]:
            piece = chunks[member]
            body = piece.content
            header, rest = _leading_table_header(body)
            if header.strip() and header.strip() in content:
                # The fragment repeats a header the target already carries.
                body = rest
            body = _strip_overlap(body, content, tokenizer, overlap_tokens)
            candidate = content + body
            if tokenizer.count_tokens(candidate) > hard_cap:
                merged.append(
                    Chunk(
                        0,
                        content,
                        tokenizer.count_tokens(content),
                        page_start,
                        page_end,
                    )
                )
                content = piece.content
                page_start, page_end = piece.page_start, piece.page_end
            else:
                content = candidate
                page_start = _min_page(page_start, piece.page_start)
                page_end = _max_page(page_end, piece.page_end)
        merged.append(
            Chunk(
                0,
                content,
                tokenizer.count_tokens(content),
                page_start,
                page_end,
            )
        )
    return [
        Chunk(index, chunk.content, chunk.token_count, chunk.page_start, chunk.page_end)
        for index, chunk in enumerate(merged)
    ]


def _is_hoistable_label(text: str) -> bool:
    """True for a short label that is not a generic table field name."""
    words = text.split()
    if not words or len(words) > _EMBED_LABEL_MAX_WORDS:
        return False
    return _label_key(text) not in _EMBED_SKIP_LABELS


def _short_title_run_reaches_table(lines: list[str], index: int) -> bool:
    """True when a short prose run after ``index`` ends at a table row.

    The parser emits section titles as prose above a table, often as two or
    three short lines.  Limiting the run keeps course-aim paragraphs (which can
    be hundreds of words) out of the hoisted sentence.
    """
    seen = 0
    cursor = index + 1
    while cursor < len(lines) and seen < _EMBED_TITLE_RUN_MAX:
        candidate = lines[cursor].strip()
        if not candidate or _PAGE_MARKER_RE.fullmatch(candidate):
            cursor += 1
            continue
        if _is_table_row(candidate):
            return True
        if _is_heading_unit(candidate) or _LIST_LINE_RE.match(candidate):
            return False
        if len(candidate.split()) > _EMBED_LABEL_MAX_WORDS:
            return False
        seen += 1
        cursor += 1
    return False


def _embedding_label_lines(content: str) -> list[str]:
    """Return the short table labels and titles to hoist for the embedder.

    Labels are single-cell table rows; titles are short prose or heading lines
    that introduce a table.  Long single-cell rows (merged paragraph cells such
    as a course aim) and generic field names are skipped.  The result is
    deduplicated and kept in source order so the sentence is deterministic.
    """
    lines = content.splitlines()
    collected: list[str] = []
    for index, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or _PAGE_MARKER_RE.fullmatch(stripped):
            continue
        if _is_table_label_row(stripped):
            label = next(cell for cell in _table_cells(stripped) if cell.strip())
            label = _plain_label(label)
            if _is_hoistable_label(label):
                collected.append(label)
            continue
        if _is_table_row(stripped):
            continue
        if _is_heading_unit(stripped):
            heading = _plain_label(stripped.lstrip("#").strip())
            if _is_hoistable_label(heading):
                collected.append(heading)
            continue
        if _LIST_LINE_RE.match(stripped):
            continue
        plain = _plain_label(stripped)
        if _is_hoistable_label(plain) and _short_title_run_reaches_table(lines, index):
            collected.append(plain)

    seen: set[str] = set()
    unique: list[str] = []
    for line in collected:
        key = line.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(line)
    return unique


def _labels_to_sentence(labels: list[str]) -> str:
    """Join label/title lines into one deterministic plain sentence.

    The sentence is capped at ``_EMBED_SENTENCE_MAX_WORDS`` so it stays a short
    natural-language preamble instead of duplicating the table body.  Whole
    labels are kept; the cap never cuts a label in half.
    """
    parts: list[str] = []
    total_words = 0
    for label in labels:
        label = _clean_label_part(label)
        if not label:
            continue
        if (
            parts
            and label.casefold().startswith("select ")
            and _is_group_label(parts[-1])
        ):
            combined = f"{_clean_label_part(parts[-1])}: {label}"
            delta = len(combined.split()) - len(parts[-1].split())
            if total_words + delta > _EMBED_SENTENCE_MAX_WORDS:
                break
            parts[-1] = combined
            total_words += delta
        else:
            words = len(label.split())
            if total_words + words > _EMBED_SENTENCE_MAX_WORDS:
                break
            parts.append(label)
            total_words += words
    sentence = ". ".join(parts)
    if sentence and not sentence.endswith((".", "!", "?", ":", "؟", "۔")):
        sentence += "."
    return sentence


def _is_repeatable_table_header(line: str) -> bool:
    """True when the first table row is real column labels.

    A blank placeholder header (issue #1) or a course data row must never be
    copied onto continuation chunks.  Only a genuine label row is repeated.
    """
    cells = _table_cells(line)
    if not any(cells):
        return False
    return not bool(_COURSE_CODE_CELL_RE.fullmatch(cells[0]))


def _is_heading_unit(unit: str) -> bool:
    return bool(_HEADING_RE.match(unit.lstrip("\n")))


def _is_page_marker_unit(unit: str) -> bool:
    """True when a unit consists only of one or more page-marker lines.

    Empty pages produce consecutive markers (``<!-- Page 30 -->`` /
    ``<!-- Page 31 -->``).  ``split_blocks`` groups them into one unit, so a
    single ``fullmatch`` on the whole unit would miss them.
    """
    lines = [line.strip() for line in unit.splitlines() if line.strip()]
    return bool(lines) and all(_PAGE_MARKER_RE.fullmatch(line) for line in lines)


def _split_table_run(
    run: str, tokenizer: TokenCounter, limit: int
) -> list[str]:
    """Split a Markdown table at row boundaries, repeating its header.

    A real header (first row plus the ``| --- |`` separator) is prepended to
    every continuation group.  A blank placeholder header (issue #1) is
    dropped instead, so such a table's chunks start with its first data row.
    A single row longer than ``limit`` is kept intact (rows are never cut
    mid-cell).
    """
    all_lines = run.splitlines(keepends=True)
    nonblank = [i for i, line in enumerate(all_lines) if line.strip()]
    if not nonblank:
        return []

    # Issue #1 renders a table that starts with course data using a blank
    # placeholder header.  It carries no labels, so drop it (and its
    # separator) instead of starting a chunk with a meaningless row.
    while nonblank:
        start = nonblank[0]
        if not _is_table_row(all_lines[start]):
            break
        cells = _table_cells(all_lines[start])
        if any(cell.strip() for cell in cells):
            break
        end = start + 1
        if len(nonblank) >= 2 and _is_table_separator(all_lines[nonblank[1]]):
            end = nonblank[1] + 1
        all_lines = all_lines[:start] + all_lines[end:]
        nonblank = [i for i, line in enumerate(all_lines) if line.strip()]
    if not nonblank:
        return []

    if (
        len(nonblank) >= 2
        and _is_table_separator(all_lines[nonblank[1]])
        and _is_repeatable_table_header(all_lines[nonblank[0]])
    ):
        header_end = nonblank[1] + 1
        header = all_lines[:header_end]
        body = all_lines[header_end:]
    else:
        # No separator row: this is a continuation table whose header lives on
        # an earlier page. Do not invent a header from a data row.
        header = []
        body = all_lines
    if not any(line.strip() for line in body):
        return ["".join(header)] if header else []

    header_tokens = tokenizer.count_tokens("".join(header))
    budget = max(1, limit - header_tokens)

    groups: list[str] = []
    current: list[str] = []
    current_tokens = 0
    leading: list[str] = []
    previous_was_label = False
    for line in body:
        if not line.strip():
            # Blank lines are not rows, but they are part of the source slice.
            # Keep them attached to the preceding group so the chunk content
            # stays verbatim instead of silently dropping paragraph breaks.
            if current:
                current.append(line)
            elif groups:
                groups[-1] += line
            elif header:
                header.append(line)
            else:
                leading.append(line)
            continue
        line_tokens = tokenizer.count_tokens(line)
        is_label = _is_table_label_row(line)
        # A run of consecutive label rows is one label block.  Start a new
        # group at the first row of the block, and keep the block with the
        # rows that follow it.
        starts_label_block = is_label and not previous_was_label
        if current and (
            starts_label_block or current_tokens + line_tokens > budget
        ):
            groups.append("".join(header) + "".join(current))
            current = []
            current_tokens = 0
        current.append(line)
        current_tokens += line_tokens
        previous_was_label = is_label
    if current:
        groups.append("".join(header) + "".join(current))
    if groups and leading:
        groups[0] = "".join(leading) + groups[0]
    return groups


def _split_mixed_block(block: str) -> list[tuple[str, str]]:
    """Split a block into contiguous ``("table" | "prose", text)`` runs.

    A block that mixes prose and a table is split at the table boundary first,
    so the prose packer never line-splits table rows and the table splitter
    never treats prose as a row. Blank lines stay with the preceding run.
    """
    runs: list[tuple[str, str]] = []
    current: list[str] = []
    current_kind: str | None = None
    for line in block.splitlines(keepends=True):
        if not line.strip():
            current.append(line)
            continue
        kind = "table" if _is_table_row(line) else "prose"
        if current_kind is None:
            current_kind = kind
        elif kind != current_kind:
            runs.append((current_kind, "".join(current)))
            current = []
            current_kind = kind
        current.append(line)
    if current and current_kind is not None:
        runs.append((current_kind, "".join(current)))
    return runs


def _split_sentences_or_windows(
    text: str, tokenizer: TokenCounter, limit: int
) -> list[str]:
    """Split prose at sentence boundaries, falling back to word windows."""
    units: list[str] = []
    for sentence in split_sentences(text):
        if tokenizer.count_tokens(sentence) <= limit or _is_heading_unit(sentence):
            units.append(sentence)
        else:
            units.extend(_split_word_windows(sentence, tokenizer, limit))
    return units


def _split_prose_run(
    run: str, tokenizer: TokenCounter, limit: int
) -> list[str]:
    """Split a prose run, keeping list lines together and prose sentence-split.

    A run that contains one bullet line must not force *every* line through the
    list packer: long prose lines still need sentence/word splitting.  The run
    is therefore segmented into contiguous list-line and prose-line spans.
    """
    if not _LIST_LINE_RE.search(run):
        return _split_sentences_or_windows(run, tokenizer, limit)

    units: list[str] = []
    current_list: list[str] = []
    current_prose: list[str] = []

    def _flush_list() -> None:
        if current_list:
            units.extend(_split_lines_greedy("".join(current_list), tokenizer, limit))
            current_list.clear()

    def _flush_prose() -> None:
        if current_prose:
            units.extend(
                _split_sentences_or_windows(
                    "".join(current_prose), tokenizer, limit
                )
            )
            current_prose.clear()

    for line in run.splitlines(keepends=True):
        if _LIST_LINE_RE.match(line):
            _flush_prose()
            current_list.append(line)
        else:
            _flush_list()
            current_prose.append(line)
    _flush_list()
    _flush_prose()
    return units


def _merge_headings_with_next(units: list[str]) -> list[str]:
    """Attach every heading run to the first non-heading unit that follows it.

    Consecutive headings (``# Chapter 1`` then ``## Article 5``) are a common
    Arabic-bylaws pattern.  Merging only the first heading with the second
    would leave the body in its own unit, so the chunk packer could still end a
    chunk on the second heading.  Collect the whole heading run instead.

    A heading at the very end of a page/segment cannot be merged; it is left
    alone rather than dropped. Page markers are never merged into a heading,
    because the heading's body may live on the next page.
    """
    merged: list[str] = []
    i = 0
    while i < len(units):
        unit = units[i]
        if not _is_heading_unit(unit):
            merged.append(unit)
            i += 1
            continue

        heading = unit
        j = i + 1
        while j < len(units) and _is_heading_unit(units[j]):
            heading += units[j]
            j += 1
        # A page marker between the heading and its body must not separate
        # them: the heading is packed with the marker *and* the first body unit
        # that follows it, so it cannot be stranded at the end of a chunk.
        k = j
        while k < len(units) and _is_page_marker_unit(units[k]):
            k += 1
        if k < len(units):
            heading += "".join(units[j : k + 1])
            j = k + 1
        elif k > j:
            # Only page markers remain (empty trailing pages): keep them with
            # the heading rather than emitting a marker-only chunk.
            heading += "".join(units[j:k])
            j = k
        merged.append(heading)
        i = j
    return merged


def _merge_page_markers_with_next(units: list[str]) -> list[str]:
    """Attach every page marker to the unit that follows it.

    A marker is a tiny unit, so it can otherwise fit at the end of a nearly
    full chunk while the page's text spills into the next chunk.  The marker
    would then report a page that has no content from that page.
    """
    merged: list[str] = []
    i = 0
    while i < len(units):
        unit = units[i]
        if _is_page_marker_unit(unit) and i + 1 < len(units):
            merged.append(unit + units[i + 1])
            i += 2
            continue
        merged.append(unit)
        i += 1
    return merged


def _is_table_title_unit(unit: str, tokenizer: TokenCounter) -> bool:
    """True for a short prose run that labels the table below it.

    The parser emits requirement-table titles and credit labels as prose
    blocks above the table (``Basic Computing Sciences (38 credit hours)``,
    ``Compulsory: 38 credit hours``).  They are not headings, so without this
    check greedy packing leaves them at the end of the *previous* chunk.
    """
    if _is_page_marker_unit(unit):
        return False
    if any(_is_table_row(line) for line in unit.splitlines() if line.strip()):
        return False
    return tokenizer.count_tokens(unit) <= _TABLE_TITLE_MAX_TOKENS


def _ends_with_page_marker(unit: str) -> bool:
    """True when the last non-blank line of ``unit`` is a page marker."""
    lines = [line.strip() for line in unit.splitlines() if line.strip()]
    return bool(lines) and bool(_PAGE_MARKER_RE.fullmatch(lines[-1]))


def _merge_table_titles_with_next(
    units: list[str], tokenizer: TokenCounter
) -> list[str]:
    """Attach a short title/label run to the table it introduces.

    Keeping the label and its table in one unit means the packer cannot strand
    the label at the end of a chunk whose rows come from a different table.
    A run is merged only when a table unit immediately follows it; a title at
    the end of a section is left alone.

    A very short unit ending in a page marker is absorbed too.  The parser can
    leave the last row of a table glued to the next page's marker
    (``| ... |\n<!-- Page 39 -->``); without this the row becomes a tiny
    chunk of its own once the title and table are merged into one large unit.
    """
    merged: list[str] = []
    i = 0
    while i < len(units):
        if not _is_table_title_unit(units[i], tokenizer):
            merged.append(units[i])
            i += 1
            continue
        j = i
        while j < len(units) and _is_table_title_unit(units[j], tokenizer):
            j += 1
        if j < len(units) and _starts_with_table(units[j]):
            prefix = ""
            if (
                merged
                and _ends_with_page_marker(merged[-1])
                and tokenizer.count_tokens(merged[-1]) <= _TABLE_TITLE_MAX_TOKENS
            ):
                prefix = merged.pop()
            merged.append(prefix + "".join(units[i:j]) + units[j])
            i = j + 1
        else:
            merged.extend(units[i:j])
            i = j
    return merged


def _strip_leading_blank_table_header(unit: str) -> str:
    """Drop a blank placeholder header (issue #1) at the start of a unit.

    Such a row carries no labels, so it only adds noise to the first chunk of
    a table.  Leading blank lines and page markers are preserved.
    """
    lines = unit.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped or _PAGE_MARKER_RE.fullmatch(stripped):
            index += 1
            continue
        break
    if index >= len(lines) or not _is_table_row(lines[index]):
        return unit
    if any(cell.strip() for cell in _table_cells(lines[index])):
        return unit
    end = index + 1
    if end < len(lines) and _is_table_separator(lines[end]):
        end += 1
    return "".join(lines[:index] + lines[end:])


def _starts_with_table(unit: str) -> bool:
    """True when the first meaningful line of ``unit`` is a table row."""
    for line in unit.splitlines():
        stripped = line.strip()
        if not stripped or _is_page_marker_unit(stripped):
            continue
        return _is_table_row(stripped)
    return False


def _starts_with_label_block(unit: str) -> bool:
    """True when the first table body row of ``unit`` is a label row.

    A repeated header row and its separator are skipped, as are leading page
    markers.  Such a unit must start a new chunk so the label is not buried
    after rows from the previous group.
    """
    lines = [line.strip() for line in unit.splitlines() if line.strip()]
    index = 0
    while index < len(lines) and _PAGE_MARKER_RE.fullmatch(lines[index]):
        index += 1
    if index >= len(lines) or not _is_table_row(lines[index]):
        return False
    if (
        index + 1 < len(lines)
        and _is_table_separator(lines[index + 1])
        and not _is_table_label_row(lines[index])
    ):
        index += 2
    return index < len(lines) and _is_table_label_row(lines[index])


def _split_oversized_unit(
    unit: str, tokenizer: TokenCounter, limit: int
) -> list[str]:
    """Split a unit that exceeds the hard token cap.

    A leading page marker is kept with the first piece so page metadata stays
    attached to the content.  Table rows are never cut; an over-long single
    row is left intact (splitting it would corrupt the table).
    """
    if limit <= 0 or tokenizer.count_tokens(unit) <= limit:
        return [unit]

    marker = ""
    body = unit
    match = _PAGE_MARKER_RE.match(unit)
    if match:
        marker = unit[: match.end()]
        # The marker is followed by a blank line in the source.  Splitting the
        # body discards that separator, so re-add it when re-attaching the
        # marker; otherwise ``<!-- Page 5 -->| Code | Title |`` is no longer a
        # recognised page marker or table row.
        body = unit[match.end() :].lstrip("\n")

    if _starts_with_table(body):
        pieces = _split_table_run(body, tokenizer, limit)
        if not pieces:
            return [unit]
        if marker:
            pieces[0] = marker + "\n\n" + pieces[0]
        return pieces

    # A heading merged with a table does not *start* with a table row, but it
    # still needs table-aware splitting so continuation pieces repeat the
    # header. Split the heading prefix from the table and re-attach it to the
    # first table piece when it fits.
    body_lines = body.splitlines(keepends=True)
    table_index = next(
        (i for i, line in enumerate(body_lines) if _is_table_row(line)), None
    )
    if table_index is not None and any(
        line.strip() for line in body_lines[:table_index]
    ):
        prefix = "".join(body_lines[:table_index])
        table_body = "".join(body_lines[table_index:])
        table_pieces = _split_table_run(table_body, tokenizer, limit)
        if table_pieces:
            if (
                tokenizer.count_tokens(prefix)
                + tokenizer.count_tokens(table_pieces[0])
                <= limit
            ):
                pieces = [prefix + table_pieces[0], *table_pieces[1:]]
            else:
                pieces = _split_lines_greedy(prefix, tokenizer, limit) + table_pieces
            if marker:
                pieces[0] = marker + "\n\n" + pieces[0]
            return pieces

    pieces = _split_lines_greedy(body, tokenizer, limit)
    if not pieces:
        return [unit]
    if marker:
        pieces[0] = marker + "\n\n" + pieces[0]
    return pieces


def build_units(
    text: str,
    tokenizer: TokenCounter,
    target: int,
    max_tokens: int | None = None,
) -> list[str]:
    """Partition ``text`` into unit slices ready for greedy chunk packing.

    Each returned unit is at most ``max_tokens`` (defaulting to the embedder
    cap) and is a verbatim slice of ``text``, except table continuation groups
    that repeat a header row. A heading and a page marker are each merged with
    the next unit so neither can be stranded at the end of a chunk.
    """
    if max_tokens is not None and max_tokens <= 0:
        raise ValueError("max_tokens must be positive")
    cap = max_tokens if max_tokens is not None else _EMBEDDER_MAX_TOKENS

    units: list[str] = []
    for block in split_blocks(text):
        if tokenizer.count_tokens(block) <= target:
            units.append(block)
        else:
            runs = _split_mixed_block(block)
            if any(kind == "table" for kind, _ in runs):
                for kind, run in runs:
                    if kind == "table":
                        units.extend(_split_table_run(run, tokenizer, target))
                    else:
                        units.extend(_split_prose_run(run, tokenizer, target))
            else:
                units.extend(_split_prose_run(block, tokenizer, target))

    merged = _merge_headings_with_next([u for u in units if u])
    merged = _merge_page_markers_with_next(merged)
    merged = _merge_table_titles_with_next(merged, tokenizer)
    merged = [_strip_leading_blank_table_header(u) for u in merged]

    limited: list[str] = []
    for unit in merged:
        limited.extend(_split_oversized_unit(unit, tokenizer, cap))
    return [u for u in limited if u]


def _overlap_prefix_word(
    text: str, tokenizer: TokenCounter, n_tokens: int
) -> str:
    """Return the trailing ~``n_tokens`` tokens of ``text`` (word-aligned)."""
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


def _overlap_prefix(text: str, tokenizer: TokenCounter, n_tokens: int) -> str:
    """Return the trailing ~``n_tokens`` tokens of ``text`` (line-aligned).

    Whole lines are preferred so a table continuation chunk never starts with
    half a row.  When the last line alone exceeds the budget, fall back to a
    word-aligned tail of that line.
    """
    if not text or n_tokens <= 0:
        return ""
    if tokenizer.count_tokens(text) <= n_tokens:
        return text

    lines = text.splitlines(keepends=True)
    taken: list[str] = []
    total = 0
    for line in reversed(lines):
        line_tokens = tokenizer.count_tokens(line)
        if total + line_tokens > n_tokens:
            break
        total += line_tokens
        taken.append(line)
    if taken:
        return "".join(reversed(taken))

    # No whole line fits: word-align within the last line only.
    return _overlap_prefix_word(lines[-1] if lines else text, tokenizer, n_tokens)


def _pages_in_text(text: str) -> list[int]:
    """Return the page numbers of every page marker in ``text``, in order."""
    return [int(match.group(1)) for match in _PAGE_MARKER_RE.finditer(text)]


def _split_page_segments(text: str) -> list[tuple[int | None, int | None, str]]:
    """Split ``text`` into runs of contiguous pages.

    Each segment is ``(start_page, end_page, text)``. A page jump that is not
    ``previous + 1`` (e.g. 64 -> 106 in a concatenated department file) starts
    a new segment, so chunk overlap can never bridge non-contiguous pages.
    Text before the first page marker is returned as a ``(None, None)`` segment.
    """
    markers = list(_PAGE_MARKER_RE.finditer(text))
    if not markers:
        return [(None, None, text)]

    segments: list[tuple[int | None, int | None, str]] = []
    prefix = text[: markers[0].start()]
    if prefix.strip():
        segments.append((None, None, prefix))

    blocks: list[tuple[int, str]] = []
    for i, marker in enumerate(markers):
        start = marker.start()
        end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
        blocks.append((int(marker.group(1)), text[start:end]))

    cur_start: int | None = None
    cur_end: int | None = None
    cur_parts: list[str] = []
    for page, block in blocks:
        if cur_start is None:
            cur_start, cur_end, cur_parts = page, page, [block]
        elif page == cur_end + 1:
            cur_end = page
            cur_parts.append(block)
        else:
            segments.append((cur_start, cur_end, "".join(cur_parts)))
            cur_start, cur_end, cur_parts = page, page, [block]
    if cur_start is not None:
        segments.append((cur_start, cur_end, "".join(cur_parts)))
    return segments


def _chunk_segment(
    text: str,
    tokenizer: TokenCounter,
    chunk_tokens: int,
    overlap_tokens: int,
    start_page: int | None = None,
    max_tokens: int | None = None,
) -> list[Chunk]:
    """Chunk one contiguous-page segment (internal helper for ``chunk_text``)."""
    hard_cap = max_tokens if max_tokens is not None else _EMBEDDER_MAX_TOKENS
    # ``chunk_tokens`` is the packing target, but it must never exceed the
    # hard cap.  A caller asking for 1000-token chunks (or a max_tokens below
    # chunk_tokens) must still get embedder-safe chunks.
    limit = min(chunk_tokens, hard_cap)
    units = build_units(text, tokenizer, limit, max_tokens=hard_cap)

    chunks: list[Chunk] = []
    prefix = ""
    prefix_tokens = 0
    current: list[str] = []
    current_tokens = 0
    chunk_pages: list[int] = []
    current_page = start_page

    def _emit() -> None:
        pages = [page for page in chunk_pages if page is not None]
        chunks.append(
            Chunk(
                len(chunks),
                prefix + "".join(current),
                prefix_tokens + current_tokens,
                min(pages) if pages else None,
                max(pages) if pages else None,
            )
        )

    for unit in units:
        unit_pages = _pages_in_text(unit)
        if unit_pages:
            current_page = unit_pages[-1]
            page_candidates = unit_pages
        else:
            page_candidates = [current_page] if current_page is not None else []

        unit_tokens = tokenizer.count_tokens(unit)
        starts_label = _starts_with_label_block(unit)
        if current and (
            starts_label or prefix_tokens + current_tokens + unit_tokens > limit
        ):
            _emit()
            # A continuation table chunk must start with its repeated header,
            # not with an overlap fragment of the previous table.
            if _starts_with_table(unit):
                prefix = ""
            else:
                prefix = _overlap_prefix(
                    prefix + "".join(current), tokenizer, overlap_tokens
                )
            prefix_tokens = tokenizer.count_tokens(prefix)
            current = []
            current_tokens = 0
            chunk_pages = []

        # Never let the overlap prefix push a chunk past the embedder cap.
        if not current and prefix and prefix_tokens + unit_tokens > hard_cap:
            prefix = ""
            prefix_tokens = 0

        current.append(unit)
        current_tokens += unit_tokens
        chunk_pages.extend(page_candidates)
    if current:
        _emit()
    return _merge_content_free_chunks(
        chunks, tokenizer, overlap_tokens, hard_cap
    )


def chunk_text(
    text: str,
    tokenizer: TokenCounter,
    chunk_tokens: int,
    overlap_tokens: int,
    max_tokens: int | None = None,
) -> list[Chunk]:
    """Chunk ``text`` into :class:`Chunk` objects.

    Args:
        text: Original input text.
        tokenizer: Token counter (real bge-m3 tokenizer or a fake).
        chunk_tokens: Target token count per chunk.
        overlap_tokens: Tokens of overlap between consecutive chunks.  Must be
            smaller than ``chunk_tokens``.
        max_tokens: Hard upper bound (defaults to the embedder's 600-token
            limit).  Units are split to fit and overlap is dropped when it
            would push a chunk over the cap.

    Returns:
        Ordered list of chunks. ``chunk[0].content`` starts the file; each
        subsequent chunk begins with the overlap of the previous chunk, except
        at a non-contiguous page boundary, where a hard break is inserted.
        ``page_start`` / ``page_end`` describe the pages of the chunk's own
        content (not the overlap prefix).
    """
    if chunk_tokens <= 0:
        raise ValueError("chunk_tokens must be positive")
    if overlap_tokens < 0:
        raise ValueError("overlap_tokens must be non-negative")
    if overlap_tokens >= chunk_tokens:
        raise ValueError("overlap_tokens must be less than chunk_tokens")
    if max_tokens is not None and max_tokens <= 0:
        raise ValueError("max_tokens must be positive")

    all_chunks: list[Chunk] = []
    for start_page, _end_page, segment_text in _split_page_segments(text):
        segment_chunks = _chunk_segment(
            segment_text,
            tokenizer,
            chunk_tokens,
            overlap_tokens,
            start_page=start_page,
            max_tokens=max_tokens,
        )
        offset = len(all_chunks)
        for chunk in segment_chunks:
            all_chunks.append(
                Chunk(
                    chunk.index + offset,
                    chunk.content,
                    chunk.token_count,
                    chunk.page_start,
                    chunk.page_end,
                )
            )
    return all_chunks
