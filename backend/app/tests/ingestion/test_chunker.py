"""Unit tests for semantic chunking (English + Arabic fixtures)."""

from __future__ import annotations

from app.ingestion.chunker import (
    TokenCounter,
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
