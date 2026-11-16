"""Tests for stable chunk identity (chunk_id) and content hashing."""

from __future__ import annotations

import hashlib

from app.ingestion.store import chunk_id, content_hash


def test_chunk_id_is_stable_and_positional() -> None:
    assert chunk_id("docs/bylaws.md", 0) == "docs/bylaws.md#0000"
    assert chunk_id("docs/bylaws.md", 42) == "docs/bylaws.md#0042"
    assert chunk_id("docs/bylaws.md", 9999) == "docs/bylaws.md#9999"
    # Unicode source_file is preserved verbatim.
    assert chunk_id("docs/لوائح.md", 7) == "docs/لوائح.md#0007"


def test_chunk_id_stable_across_runs() -> None:
    first = chunk_id("a.txt", 3)
    second = chunk_id("a.txt", 3)
    assert first == second == "a.txt#0003"


def test_content_hash_correct() -> None:
    content = "Some original text\nwith newlines"
    expected = hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert content_hash(content) == expected


def test_content_hash_empty_string() -> None:
    assert content_hash("") == hashlib.sha256(b"").hexdigest()


def test_content_hash_distinguishes_content() -> None:
    assert content_hash("hello") != content_hash("world")
