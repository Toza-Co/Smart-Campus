"""Unit tests for semantic chunking (English + Arabic fixtures)."""

from __future__ import annotations

import pytest

from app.ingestion.chunker import (
    BgeM3Tokenizer,
    TokenCounter,
    _is_content_free,
    _labels_to_sentence,
    _split_lines_greedy,
    _split_oversized_unit,
    _split_table_run,
    build_units,
    chunk_text,
    split_blocks,
    split_sentences,
)


def _english_text(n_sentences: int = 60) -> str:
    return " ".join(
        f"Sentence number {i} discusses the academic rules and regulations in detail."
        for i in range(n_sentences)
    )


def _arabic_text(n_sentences: int = 60) -> str:
    # Alternate Arabic full stop (۔) and question mark (؟) to exercise both.
    return " ".join(
        f"الجملة رقم {i} تناقش اللوائح الأكاديمية بالتفصيل المطلوب"
        + ("؟" if i % 2 == 0 else "۔")
        for i in range(n_sentences)
    )


def _limit(chunk_tokens: int) -> int:
    return int(chunk_tokens + chunk_tokens * 0.10)


def test_english_chunks_within_size_limit(tokenizer: TokenCounter) -> None:
    chunks = chunk_text(_english_text(), tokenizer, chunk_tokens=20, overlap_tokens=3)
    assert len(chunks) > 1
    for chunk in chunks:
        assert 0 < chunk.token_count <= _limit(20)


def test_arabic_chunks_within_size_limit(tokenizer: TokenCounter) -> None:
    chunks = chunk_text(_arabic_text(), tokenizer, chunk_tokens=20, overlap_tokens=3)
    assert len(chunks) > 1
    for chunk in chunks:
        assert 0 < chunk.token_count <= _limit(20)


def test_consecutive_chunks_overlap(tokenizer: TokenCounter) -> None:
    overlap = 5
    chunks = chunk_text(
        _english_text(), tokenizer, chunk_tokens=20, overlap_tokens=overlap
    )
    assert len(chunks) > 2
    for prev, nxt in zip(chunks, chunks[1:]):
        prev_words = prev.content.split()
        next_words = nxt.content.split()
        k = min(overlap, len(prev_words), len(next_words))
        assert k > 0
        # The next chunk begins with the tail of the previous chunk.
        assert next_words[:k] == prev_words[-k:]


def test_no_empty_chunks(tokenizer: TokenCounter) -> None:
    chunks = chunk_text(_english_text(), tokenizer, chunk_tokens=20, overlap_tokens=5)
    assert chunks
    for chunk in chunks:
        assert chunk.content.strip()


def test_chunk_content_is_verbatim_slice(tokenizer: TokenCounter) -> None:
    text = _english_text(10)
    chunks = chunk_text(text, tokenizer, chunk_tokens=12, overlap_tokens=0)
    # No overlap -> chunk[0] must start exactly at the beginning of `text`.
    assert chunks
    assert text.startswith(chunks[0].content.strip().split()[0])


def test_arabic_sentence_delimiters_respected(tokenizer: TokenCounter) -> None:
    text = "الجملة الأولى تنتهي هنا؟ الجملة الثانية تنتهي هنا۔ والثالثة هنا."
    sentences = split_sentences(text)
    assert len(sentences) == 3
    assert sentences[0].endswith("؟ ")
    assert sentences[1].endswith("۔ ")
    # Re-joining must reproduce the input verbatim (contiguous partition).
    assert "".join(sentences) == text


def test_split_blocks_keeps_blank_line_blocks(tokenizer: TokenCounter) -> None:
    text = "First paragraph.\n\nSecond paragraph."
    blocks = split_blocks(text)
    assert len(blocks) == 2
    assert "".join(blocks) == text


def test_tables_and_lists_not_split_mid_row(tokenizer: TokenCounter) -> None:
    # A table block should be kept together when it fits in one chunk.
    table = "| Code | Title |\n| --- | --- |\n" + "".join(
        f"| C{i} | Course {i} |\n" for i in range(5)
    )
    chunks = chunk_text(table, tokenizer, chunk_tokens=200, overlap_tokens=0)
    assert len(chunks) == 1
    chunk = chunks[0]
    assert "| Code | Title |" in chunk.content


# --------------------------------------------------------------------------- #
# Table-aware chunking, page boundaries and page metadata (2025 bylaws fixes)
# --------------------------------------------------------------------------- #
def test_table_header_repeated_on_continuation(tokenizer: TokenCounter) -> None:
    header = "| Code | Title | Credits |\n| --- | --- | --- |\n"
    rows = "".join(
        f"| C{i:03d} | Course {i} with several words | 3 |\n" for i in range(12)
    )
    chunks = chunk_text(header + rows, tokenizer, chunk_tokens=20, overlap_tokens=0)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.content.startswith("| Code | Title | Credits |")


def test_table_rows_never_cut_mid_row(tokenizer: TokenCounter) -> None:
    header = "| Code | Title |\n| --- | --- |\n"
    rows = "".join(f"| C{i:03d} | Course {i} |\n" for i in range(20))
    chunks = chunk_text(header + rows, tokenizer, chunk_tokens=15, overlap_tokens=0)
    assert len(chunks) > 1
    for chunk in chunks:
        for line in chunk.content.splitlines():
            if line.strip():
                assert line.strip().startswith("|")
                assert line.strip().endswith("|")


def test_non_contiguous_pages_are_a_hard_boundary(tokenizer: TokenCounter) -> None:
    text = (
        "<!-- Page 64 -->\n\n"
        + "Page sixty four discusses regulations. " * 20
        + "\n\n<!-- Page 106 -->\n\n"
        + "Page one hundred six discusses courses. " * 20
    )
    chunks = chunk_text(text, tokenizer, chunk_tokens=10, overlap_tokens=4)
    assert any(chunk.page_start == 64 for chunk in chunks)
    assert any(chunk.page_start == 106 for chunk in chunks)
    for chunk in chunks:
        assert not (
            "Page sixty four" in chunk.content
            and "Page one hundred six" in chunk.content
        )
        if chunk.page_start is not None:
            assert chunk.page_start in (64, 106)
            assert chunk.page_end in (64, 106)


def test_page_metadata_covers_both_pages(tokenizer: TokenCounter) -> None:
    text = (
        "<!-- Page 1 -->\n\nFirst page text.\n\n"
        "<!-- Page 2 -->\n\nSecond page text."
    )
    chunks = chunk_text(text, tokenizer, chunk_tokens=50, overlap_tokens=0)
    assert len(chunks) == 1
    assert chunks[0].page_start == 1
    assert chunks[0].page_end == 2


def test_heading_is_packed_with_following_body(tokenizer: TokenCounter) -> None:
    text = "# Section One\n\n" + "Body sentence with several words. " * 30
    chunks = chunk_text(text, tokenizer, chunk_tokens=15, overlap_tokens=0)
    assert chunks
    assert chunks[0].content.lstrip().startswith("# Section One")
    for chunk in chunks:
        lines = [line for line in chunk.content.splitlines() if line.strip()]
        assert not (lines and lines[-1].lstrip().startswith("# "))


# --------------------------------------------------------------------------- #
# Latent chunker defects (2025 bylaws fixes)
# --------------------------------------------------------------------------- #
def test_page_marker_is_merged_forward(tokenizer: TokenCounter) -> None:
    text = (
        "<!-- Page 1 -->\n\n"
        "one two three four five six seven eight nine ten\n\n"
        "<!-- Page 2 -->\n\n"
        "eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
        "nineteen twenty"
    )
    chunks = chunk_text(text, tokenizer, chunk_tokens=12, overlap_tokens=0)
    assert len(chunks) == 2
    assert not chunks[0].content.rstrip().endswith("-->")
    assert chunks[0].page_end == 1
    assert chunks[1].page_start == 2
    assert "Page 2" not in chunks[0].content


def test_oversized_heading_block_is_split(tokenizer: TokenCounter) -> None:
    # A hand-written Markdown file may put a heading directly above a long
    # paragraph with no blank line, making them one oversized block.
    text = "# Section One\n" + "word " * 200
    chunks = chunk_text(text, tokenizer, chunk_tokens=20, overlap_tokens=0)
    assert len(chunks) > 1
    assert chunks[0].content.lstrip().startswith("# Section One")
    assert all(chunk.token_count <= 600 for chunk in chunks)


def test_list_line_does_not_force_all_lines_through_line_packer(
    tokenizer: TokenCounter,
) -> None:
    prose = (
        "This is a long prose sentence that should split at sentence boundaries. "
        * 4
    )
    text = prose + "\n- bullet item one\n- bullet item two\n"
    units = build_units(text, tokenizer, 15)
    prose_units = [unit for unit in units if "prose sentence" in unit]
    assert prose_units
    assert all(unit.rstrip().endswith(".") for unit in prose_units)
    chunks = chunk_text(text, tokenizer, chunk_tokens=15, overlap_tokens=0)
    assert any("- bullet item one" in chunk.content for chunk in chunks)
    assert any("- bullet item two" in chunk.content for chunk in chunks)


def test_long_line_is_word_split(tokenizer: TokenCounter) -> None:
    text = " ".join(f"w{i}" for i in range(50))
    groups = _split_lines_greedy(text, tokenizer, 10)
    assert len(groups) > 1
    assert all(tokenizer.count_tokens(group) <= 10 for group in groups)
    assert "".join(groups) == text


def test_overlap_is_line_aligned(tokenizer: TokenCounter) -> None:
    lines = [f"alpha{i} beta{i} gamma{i}" for i in range(10)]
    text = "\n".join(lines)
    chunks = chunk_text(text, tokenizer, chunk_tokens=6, overlap_tokens=3)
    assert len(chunks) > 1
    for chunk in chunks[1:]:
        first_nonblank = next(
            line for line in chunk.content.splitlines() if line.strip()
        )
        assert first_nonblank in lines


def test_hard_cap_drops_overlap_when_it_would_exceed(
    tokenizer: TokenCounter,
) -> None:
    first = "one two three four five six seven eight nine ten"
    second = (
        "eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
        "nineteen twenty"
    )
    text = first + ". " + second + "."
    chunks = chunk_text(
        text, tokenizer, chunk_tokens=10, overlap_tokens=5, max_tokens=10
    )
    assert len(chunks) == 2
    assert chunks[1].content.strip().startswith("eleven")
    assert chunks[1].token_count <= 10


def test_table_continuation_chunk_does_not_start_with_half_row(
    tokenizer: TokenCounter,
) -> None:
    header = "| Code | Title |\n| --- | --- |\n"
    rows = "".join(f"| C{i:03d} | Course {i} |\n" for i in range(20))
    chunks = chunk_text(header + rows, tokenizer, chunk_tokens=15, overlap_tokens=5)
    assert len(chunks) > 1
    for chunk in chunks:
        for line in chunk.content.splitlines():
            if line.strip():
                assert line.strip().startswith("|")
                assert line.strip().endswith("|")


# --------------------------------------------------------------------------- #
# Audit follow-ups (consecutive headings, empty page markers, table newlines)
# --------------------------------------------------------------------------- #
def test_consecutive_headings_are_packed_with_the_body(
    tokenizer: TokenCounter,
) -> None:
    text = (
        "# Chapter 1\n\n"
        "## Article 5\n\n"
        + "Body sentence with several words. " * 30
    )
    chunks = chunk_text(text, tokenizer, chunk_tokens=15, overlap_tokens=0)
    assert chunks
    first = chunks[0].content
    assert "# Chapter 1" in first and "## Article 5" in first
    # The body must travel with both headings, not be left as a separate unit
    # after a chunk boundary.
    assert "Body sentence" in first
    for chunk in chunks:
        lines = [line for line in chunk.content.splitlines() if line.strip()]
        assert not (lines and lines[-1].lstrip().startswith("#"))


def test_blank_page_marker_keeps_page_contiguity(
    tokenizer: TokenCounter,
) -> None:
    text = (
        "<!-- Page 1 -->\n\n"
        "one two three four five six seven eight nine ten\n\n"
        "<!-- Page 2: no extractable text -->\n\n"
        "<!-- Page 3 -->\n\n"
        "eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
        "nineteen twenty"
    )
    chunks = chunk_text(text, tokenizer, chunk_tokens=60, overlap_tokens=0)
    assert len(chunks) == 1
    assert (chunks[0].page_start, chunks[0].page_end) == (1, 3)


def test_oversized_table_after_page_marker_keeps_the_marker_on_its_own_line(
    tokenizer: TokenCounter,
) -> None:
    table = (
        "| Code | Title |\n"
        "| --- | --- |\n"
        + "".join(f"| C{i:03d} | Course {i} |\n" for i in range(20))
    )
    unit = "<!-- Page 5 -->\n\n" + table
    pieces = _split_oversized_unit(unit, tokenizer, limit=15)
    assert len(pieces) > 1
    first_lines = pieces[0].splitlines()
    assert first_lines[0] == "<!-- Page 5 -->"
    assert first_lines[1] == ""
    assert first_lines[2].startswith("| Code | Title |")


def test_table_split_preserves_trailing_blank_line(
    tokenizer: TokenCounter,
) -> None:
    table = "| A | B |\n| --- | --- |\n| 1 | 2 |\n\n"
    pieces = _split_table_run(table, tokenizer, limit=50)
    assert "".join(pieces).endswith("\n\n")


def test_overlap_must_be_smaller_than_chunk(tokenizer: TokenCounter) -> None:
    with pytest.raises(ValueError, match="overlap_tokens must be less"):
        chunk_text("one two three", tokenizer, chunk_tokens=10, overlap_tokens=10)
    with pytest.raises(ValueError, match="overlap_tokens must be non-negative"):
        chunk_text("one two three", tokenizer, chunk_tokens=10, overlap_tokens=-1)


def test_embedding_text_strips_page_markers(tokenizer: TokenCounter) -> None:
    text = "<!-- Page 1 -->\n\none two three four five six seven eight"
    chunk = chunk_text(text, tokenizer, chunk_tokens=50, overlap_tokens=0)[0]
    assert "Page 1" in chunk.content
    assert "Page 1" not in chunk.embedding_text
    assert chunk.embedding_text.startswith("one two")


def test_common_abbreviations_do_not_end_a_sentence() -> None:
    text = "See Art. 5 for details. Univ. policy applies. Next sentence."
    parts = split_sentences(text)
    assert "".join(parts) == text
    assert any("Art. 5 for details." in part for part in parts)
    assert any("Univ. policy applies." in part for part in parts)
    assert parts[-1].strip() == "Next sentence."


def test_tokenizer_count_tokens_is_cached() -> None:
    assert hasattr(BgeM3Tokenizer.count_tokens, "cache_info")


def test_heading_is_not_stranded_before_a_page_marker(
    tokenizer: TokenCounter,
) -> None:
    text = (
        "<!-- Page 1 -->\n\n"
        + " ".join(f"pre{i}" for i in range(48))
        + "\n\n# Heading\n\n<!-- Page 2 -->\n\n"
        + " ".join(f"body{i}" for i in range(10))
    )
    chunks = chunk_text(text, tokenizer, chunk_tokens=50, overlap_tokens=0)
    assert chunks
    for chunk in chunks:
        assert not chunk.content.rstrip().endswith("# Heading")
    assert any(
        "# Heading" in chunk.content and "body0" in chunk.content
        for chunk in chunks
    )


def test_consecutive_empty_page_markers_stay_with_the_body(
    tokenizer: TokenCounter,
) -> None:
    text = (
        "# Heading\n\n"
        "<!-- Page 30: no extractable text -->\n"
        "<!-- Page 31: no extractable text -->\n"
        "<!-- Page 32: no extractable text -->\n\n"
        "Body text here."
    )
    units = build_units(text, tokenizer, 50)
    assert len(units) == 1
    assert "# Heading" in units[0]
    assert "Body text here." in units[0]
    assert "<!-- Page 30" in units[0]
    assert "<!-- Page 32" in units[0]


def test_max_tokens_below_chunk_tokens_is_enforced(
    tokenizer: TokenCounter,
) -> None:
    chunks = chunk_text(
        _english_text(),
        tokenizer,
        chunk_tokens=50,
        overlap_tokens=0,
        max_tokens=20,
    )
    assert len(chunks) > 1
    assert all(chunk.token_count <= 20 for chunk in chunks)


def test_chunk_tokens_above_embedder_cap_is_clamped(
    tokenizer: TokenCounter,
) -> None:
    text = " ".join(f"word{i}" for i in range(1500))
    chunks = chunk_text(text, tokenizer, chunk_tokens=1000, overlap_tokens=0)
    assert len(chunks) > 1
    assert max(chunk.token_count for chunk in chunks) <= 600


def test_build_units_default_cap_is_the_embedder_limit(
    tokenizer: TokenCounter,
) -> None:
    text = " ".join(f"word{i}" for i in range(1500))
    units = build_units(text, tokenizer, 1000)
    assert units
    assert max(tokenizer.count_tokens(unit) for unit in units) <= 600


def test_oversized_heading_plus_table_repeats_the_header(
    tokenizer: TokenCounter,
) -> None:
    unit = (
        "# Summer Semester\n"
        "| Code | Title | Credits |\n"
        "| --- | --- | --- |\n"
        + "".join(f"| C{i:03d} | Course {i} with words | 3 |\n" for i in range(10))
    )
    pieces = _split_oversized_unit(unit, tokenizer, 40)
    assert pieces[0].startswith("# Summer Semester")
    assert all("| Code | Title | Credits |" in piece for piece in pieces)


def test_blank_header_is_not_repeated_on_continuation(tokenizer: TokenCounter) -> None:
    blank_header = "|  |  |  |\n| --- | --- | --- |\n"
    rows = "".join(
        f"| C{i:03d} | Course {i} with several words | 3 |\n" for i in range(12)
    )
    chunks = chunk_text(
        blank_header + rows, tokenizer, chunk_tokens=20, overlap_tokens=0
    )
    assert len(chunks) > 1
    for chunk in chunks[1:]:
        assert not chunk.content.startswith("|  |  |  |")


def test_course_code_first_row_is_not_repeated_as_a_header(
    tokenizer: TokenCounter,
) -> None:
    table = "| CSC 381 | Digital Signal Processing | 3 |\n| --- | --- | --- |\n"
    rows = "".join(
        f"| CSC {i:03d} | Course {i} with several words | 3 |\n" for i in range(2, 14)
    )
    chunks = chunk_text(table + rows, tokenizer, chunk_tokens=20, overlap_tokens=0)
    assert len(chunks) > 1
    for chunk in chunks[1:]:
        assert not chunk.content.startswith("| CSC 381 |")


def test_blank_placeholder_header_is_not_emitted_on_the_first_chunk(
    tokenizer: TokenCounter,
) -> None:
    blank_header = "|  |  |  |\n| --- | --- | --- |\n"
    rows = "".join(f"| C{i:03d} | Course {i} | 3 |\n" for i in range(4))
    chunks = chunk_text(
        blank_header + rows, tokenizer, chunk_tokens=50, overlap_tokens=0
    )
    assert chunks
    for chunk in chunks:
        first = next(
            line.strip() for line in chunk.content.splitlines() if line.strip()
        )
        assert first != "|  |  |  |"
        assert first.startswith("| C")


def test_table_title_prose_is_packed_with_its_own_table(
    tokenizer: TokenCounter,
) -> None:
    table_a = (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        + "".join(f"| A{i:03d} | Previous course {i} | 3 |\n" for i in range(6))
    )
    title = (
        "Basic Computing Sciences (38 credit hours)\n\n"
        "Compulsory: 38 credit hours\n\n"
    )
    table_b = (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        + "".join(f"| B{i:03d} | Next course {i} | 3 |\n" for i in range(4))
    )
    chunks = chunk_text(
        table_a + "\n" + title + table_b,
        tokenizer,
        chunk_tokens=30,
        overlap_tokens=0,
    )
    hit = [chunk for chunk in chunks if "Basic Computing Sciences" in chunk.content]
    assert len(hit) == 1
    assert "Compulsory: 38 credit hours" in hit[0].content
    # The label travels with the table it introduces, not the previous one.
    assert "| B000 |" in hit[0].content
    assert "| A005 |" not in hit[0].content


def test_short_row_glued_to_page_marker_is_absorbed_into_the_next_table(
    tokenizer: TokenCounter,
) -> None:
    table = (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        + "".join(f"| C{i:03d} | Course {i} | 3 |\n" for i in range(8))
    )
    text = (
        "<!-- Page 1 -->\n\n"
        "| ECEN 101 | Circuits | 3 |\n<!-- Page 2 -->\n\n"
        "Basic Computing Sciences (38 credit hours)\n\n"
        + table
    )
    chunks = chunk_text(text, tokenizer, chunk_tokens=60, overlap_tokens=0)
    hit = [chunk for chunk in chunks if "ECEN 101" in chunk.content]
    assert len(hit) == 1
    # The row glued to the page marker must not become a tiny chunk of its own.
    assert "Basic Computing Sciences" in hit[0].content
    assert "| C000 |" in hit[0].content


def test_table_label_row_starts_a_new_chunk(tokenizer: TokenCounter) -> None:
    label = "| Pool 1 – General Pool |  |  |"
    table = (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        + "".join(f"| C{i:03d} | Course {i} | 3 |\n" for i in range(8))
        + label
        + "\n"
        + "".join(f"| P{i:03d} | Pool course {i} | 3 |\n" for i in range(3))
    )
    chunks = chunk_text(table, tokenizer, chunk_tokens=60, overlap_tokens=0)
    chunk = next(c for c in chunks if "Pool 1 – General Pool" in c.content)
    lines = [line.strip() for line in chunk.content.splitlines() if line.strip()]
    position = lines.index(label)
    # Only the repeated header row and its separator may precede the label.
    assert position <= 2
    assert "| P000 |" in chunk.content


def test_embedding_text_hoists_table_labels(tokenizer: TokenCounter) -> None:
    table = (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        + "".join(f"| C{i:03d} | Course {i} | 3 |\n" for i in range(2))
        + "| Cybersecurity Program Pools |  |  |\n"
        + "| Select 15 credit hours |  |  |\n"
        + "| Pool 1 – General Pool |  |  |\n"
        + "| Select 6 credit hours |  |  |\n"
        + "| P000 | Pool course 0 | 3 |\n"
    )
    chunks = chunk_text(table, tokenizer, chunk_tokens=80, overlap_tokens=0)
    chunk = next(c for c in chunks if "Pool 1 – General Pool" in c.content)
    first_paragraph = chunk.embedding_text.split("\n\n", 1)[0]
    assert first_paragraph.startswith("Cybersecurity Program Pools")
    assert "Select 15 credit hours" in first_paragraph
    assert "Pool 1 – General Pool: Select 6 credit hours" in first_paragraph

def test_embedding_text_skips_long_paragraph_rows(tokenizer: TokenCounter) -> None:
    paragraph = " ".join(f"word{i}" for i in range(30))
    table = (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        "| C000 | Course 0 | 3 |\n"
        f"| {paragraph} |  |  |\n"
        "| P000 | Pool course 0 | 3 |\n"
    )
    chunks = chunk_text(table, tokenizer, chunk_tokens=200, overlap_tokens=0)
    chunk = next(c for c in chunks if paragraph in c.content)
    # The paragraph stays in the body but is not duplicated into the hoist.
    assert not chunk.embedding_text.startswith(paragraph)
    assert chunk.embedding_text.startswith("|")

def test_embedding_sentence_is_capped() -> None:
    sentence = _labels_to_sentence([f"label{i}" for i in range(60)])
    assert len(sentence.split()) <= 48


# --------------------------------------------------------------------------- #
# Content-free (scaffolding) fragments
# --------------------------------------------------------------------------- #
def _totals_table(tokenizer: TokenCounter) -> str:
    return (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        + "".join(f"| C{i:03d} | Course {i} | 3 |\n" for i in range(8))
        + "|  | TOTAL CREDIT |  |\n"
        + "|  |  | 24 |\n"
        + "|  | HOURS |  |\n"
    )


def test_content_free_totals_tail_merges_into_previous(
    tokenizer: TokenCounter,
) -> None:
    chunks = chunk_text(
        _totals_table(tokenizer),
        tokenizer,
        chunk_tokens=40,
        overlap_tokens=0,
        max_tokens=600,
    )
    # A totals-only fragment must not survive as its own chunk.
    assert not any(_is_content_free(chunk.content) for chunk in chunks)
    totals = next(chunk for chunk in chunks if "TOTAL CREDIT" in chunk.content)
    # It was absorbed by a chunk that still carries a course row.
    assert "| C" in totals.content
    assert "TOTAL CREDIT" in totals.content
    # Absorbing the repeated header must not duplicate it in the merged body.
    assert totals.content.count("| Code | Title | Credits |") == 1


def test_content_free_title_header_merges_into_next(
    tokenizer: TokenCounter,
) -> None:
    # The title block is followed by another label block (``Code``), so the
    # title rows become a content-free chunk of their own.
    table = (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        + "".join(f"| C{i:03d} | Course {i} | 3 |\n" for i in range(4))
        + "| Third year – |  |  |\n"
        + "| Summer Semester |  |  |\n"
        + "| Course |  |  |\n"
        + "|  | Course Title | Credits |\n"
        + "| Code |  |  |\n"
        + "| S000 | Summer course 0 | 3 |\n"
        + "| S001 | Summer course 1 | 3 |\n"
    )
    chunks = chunk_text(
        table, tokenizer, chunk_tokens=40, overlap_tokens=0, max_tokens=600
    )
    assert not any(_is_content_free(chunk.content) for chunk in chunks)
    summer = next(chunk for chunk in chunks if "Summer Semester" in chunk.content)
    # The title/header fragment was absorbed by the table it introduces.
    assert "Summer course 0" in summer.content


def test_content_free_merge_respects_hard_cap(
    tokenizer: TokenCounter,
) -> None:
    # With a cap this tight the packer fills a chunk to the brim, so the tail
    # cannot be absorbed without exceeding the cap.  It must stay separate
    # rather than produce an over-cap chunk.
    chunks = chunk_text(
        _totals_table(tokenizer),
        tokenizer,
        chunk_tokens=45,
        overlap_tokens=0,
        max_tokens=45,
    )
    assert all(chunk.token_count <= 45 for chunk in chunks)
    assert any("TOTAL CREDIT" in chunk.content for chunk in chunks)


def test_content_free_merge_keeps_meaningful_label_chunks(
    tokenizer: TokenCounter,
) -> None:
    # A label that is followed by real rows is not content-free and keeps its
    # own chunk (defect A).
    label = "| Pool 1 – General Pool |  |  |"
    table = (
        "| Code | Title | Credits |\n| --- | --- | --- |\n"
        + "".join(f"| C{i:03d} | Course {i} | 3 |\n" for i in range(8))
        + label
        + "\n"
        + "".join(f"| P{i:03d} | Pool course {i} | 3 |\n" for i in range(3))
    )
    chunks = chunk_text(table, tokenizer, chunk_tokens=60, overlap_tokens=0)
    pool = next(chunk for chunk in chunks if "Pool 1 – General Pool" in chunk.content)
    assert "| P000 |" in pool.content
    assert not _is_content_free(pool.content)
