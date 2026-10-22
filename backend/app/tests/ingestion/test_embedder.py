"""Unit tests for BgeM3Embedder dimension validation (without loading real model)."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.ingestion.embedder import BgeM3Embedder


class _FakeSentenceTransformer:
    """Lightweight stand-in for ``sentence_transformers.SentenceTransformer``."""

    def __init__(self, dim: int | None) -> None:
        self._dim = dim
        self.max_seq_length: int = 512

    def get_sentence_embedding_dimension(self) -> int | None:
        return self._dim

    def encode(
        self,
        texts: list[str],
        batch_size: int = 16,
        normalize_embeddings: bool = True,
        convert_to_numpy: bool = True,
    ) -> list[list[float]]:
        dim = self._dim if self._dim is not None else settings.EMBEDDING_DIM
        return [[0.5] * dim for _ in texts]


def _install_fake_sentence_transformer(
    monkeypatch: pytest.MonkeyPatch, dim: int | None
) -> None:
    def _factory(model_name: str, device: str = "cpu") -> _FakeSentenceTransformer:
        return _FakeSentenceTransformer(dim)

    fake_module = SimpleNamespace(SentenceTransformer=_factory)
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_module)


def test_bge_m3_embedder_raises_when_dimension_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_sentence_transformer(monkeypatch, None)
    with pytest.raises(
        RuntimeError,
        match="Could not determine the embedding dimension from the model",
    ):
        BgeM3Embedder()


def test_bge_m3_embedder_raises_when_dimension_mismatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrong_dim = settings.EMBEDDING_DIM + 128
    _install_fake_sentence_transformer(monkeypatch, wrong_dim)
    with pytest.raises(
        RuntimeError,
        match=f"produced {wrong_dim}-dim vectors, expected {settings.EMBEDDING_DIM}",
    ):
        BgeM3Embedder()


def test_bge_m3_embedder_happy_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_sentence_transformer(monkeypatch, settings.EMBEDDING_DIM)
    embedder = BgeM3Embedder()
    assert embedder.dim == settings.EMBEDDING_DIM
    vectors = embedder.embed(["first chunk", "second chunk"])
    assert len(vectors) == 2
    assert all(len(v) == settings.EMBEDDING_DIM for v in vectors)
    assert embedder.embed([]) == []
