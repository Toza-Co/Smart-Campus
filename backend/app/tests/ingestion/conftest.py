"""Shared fixtures for the ingestion tests.

Only lightweight, dependency-free helpers live here. Fixtures that need a real
Postgres / asyncpg (or the settings object) are defined in the test modules that
use them, so the pure unit tests (chunker, normalize) can run without those
dependencies installed.
"""

from __future__ import annotations

import pytest


class FakeTokenizer:
    """Approximate token counter: one token per whitespace-delimited word.

    Used for unit tests so they never download the real bge-m3 tokenizer. For
    Arabic, words are space-delimited, so this is a reasonable stand-in for
    exercising the chunking logic.
    """

    def count_tokens(self, text: str) -> int:
        return len(text.split())


@pytest.fixture
def tokenizer() -> FakeTokenizer:
    """A fresh fake tokenizer for chunking unit tests."""
    return FakeTokenizer()
