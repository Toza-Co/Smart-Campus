"""Embedding backends for the ingestion pipeline.

The real embedder wraps ``BAAI/bge-m3`` via ``sentence-transformers`` and runs
on CPU. ``torch`` / ``sentence-transformers`` are imported *lazily* inside the
class so that importing this module (and running unit tests / CI) never
downloads the model (~2 GB).

:class:`FakeEmbedder` is a deterministic, dependency-free embedder used by all
tests so they never touch the network or load a model.
"""

from __future__ import annotations

import hashlib
import os
from typing import Protocol

from app.core.config import settings

# bge-m3 supports a much longer context than the chunker's 600-token content
# cap.  The embedder adds <s> and </s> and defect B prepends a hoisted label
# sentence, so the text the model sees can be longer than the stored content.
# A corpus audit found two chunks at 602 and 622 tokens with special tokens
# when this was 600; 768 leaves room for the maximum hoisted prefix (48 words)
# without changing the model or truncating the tail of a table.
EMBED_MAX_SEQ_LENGTH = 768


class Embedder(Protocol):
    """Minimal embedding interface used across the ingestion pipeline."""

    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed ``texts`` and return one vector per input, each of length
        ``dim``."""
        ...


def assert_embedding_dim(vector: list[float], dim: int) -> None:
    """Raise ``ValueError`` if ``vector`` does not have exactly ``dim`` floats."""
    if len(vector) != dim:
        raise ValueError(f"embedding has dimension {len(vector)}, expected {dim}")


class BgeM3Embedder:
    """Dense embeddings from ``BAAI/bge-m3`` (1024-dim, Arabic + English).

    Document chunks are embedded *as-is* (no instruction prefix). The model is
    loaded on first instantiation and its output dimension is validated against
    ``settings.EMBEDDING_DIM`` at startup.
    """

    def __init__(self) -> None:
        # bge-m3 ships only pytorch_model.bin. After loading a .bin file,
        # transformers starts a background thread that downloads
        # model.safetensors from a community conversion PR (refs/pr/N), not from
        # the pinned revision: ~2.2 GB of extra traffic and cache on every
        # online start. The pinned .bin is what gets loaded, so turn it off.
        os.environ.setdefault("DISABLE_SAFETENSORS_CONVERSION", "1")

        # Imported lazily so tests/CI never download sentence-transformers.
        from sentence_transformers import SentenceTransformer

        model: "SentenceTransformer" = SentenceTransformer(
            settings.EMBEDDING_MODEL,
            device="cpu",
            revision=settings.EMBEDDING_MODEL_REVISION or None,
        )
        # bge-m3 needs long-context support for ~500-token chunks.  This is
        # deliberately above the chunker's 600-token content cap because the
        # embedder sees content + hoisted labels + <s>/</s>.
        model.max_seq_length = EMBED_MAX_SEQ_LENGTH
        actual_dim = model.get_sentence_embedding_dimension()
        if actual_dim is None:
            raise RuntimeError(
                "Could not determine the embedding dimension from the model"
            )
        if actual_dim != settings.EMBEDDING_DIM:
            raise RuntimeError(
                f"embedding model {settings.EMBEDDING_MODEL!r} produced "
                f"{actual_dim}-dim vectors, expected {settings.EMBEDDING_DIM}"
            )
        self._model = model
        self.dim: int = settings.EMBEDDING_DIM

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed ``texts`` (normalized) into unit vectors of ``self.dim`` dims."""
        if not texts:
            return []
        vectors = self._model.encode(
            texts,
            batch_size=settings.EMBED_BATCH_SIZE,
            normalize_embeddings=True,
            convert_to_numpy=True,
        )
        result: list[list[float]] = []
        for vector in vectors:
            vec = [float(x) for x in vector]
            assert_embedding_dim(vec, self.dim)
            result.append(vec)
        return result


class FakeEmbedder:
    """Deterministic, hash-based embedding vectors (no model, no network).

    Produces stable vectors of length ``settings.EMBEDDING_DIM`` so tests can
    assert on persistence and skip/embed behaviour without downloading bge-m3.
    """

    def __init__(self, dim: int | None = None) -> None:
        self.dim: int = dim if dim is not None else settings.EMBEDDING_DIM

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [_deterministic_vector(text, self.dim) for text in texts]


def _deterministic_vector(text: str, dim: int) -> list[float]:
    """Return ``dim`` deterministic floats in ``[-1, 1]`` derived from ``text``."""
    block = hashlib.sha256(text.encode("utf-8")).digest()
    out: list[float] = []
    while len(out) < dim:
        for byte in block:
            out.append(((byte / 255.0) - 0.5) * 2.0)
            if len(out) == dim:
                break
        block = hashlib.sha256(block).digest()
    return out
