"""Shared fixtures for the backend test suite."""

from __future__ import annotations

import pytest

from app import main as app_main
from app.services.embedding_client import FakeQueryEmbedder


@pytest.fixture(autouse=True)
def _fake_lifespan_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never load bge-m3 when a test runs the app lifespan.

    The lifespan warms up ``get_embedder()`` in the background; with the default
    ``EMBEDDING_BACKEND=local`` that would download and load the real model.
    Tests that need control over warm-up patch ``app.main.get_embedder`` again.
    """
    monkeypatch.setattr(app_main, "get_embedder", lambda: FakeQueryEmbedder())
