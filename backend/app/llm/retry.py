"""Retry policy with exponential backoff, jitter, and ``Retry-After`` parsing."""

from __future__ import annotations

import asyncio
import math
import random
from dataclasses import dataclass
from typing import Awaitable, Callable

from app.core.config import Settings, settings


def parse_retry_after(value: str | None) -> float | None:
    """Parse a numeric ``Retry-After`` header (seconds).

    Returns ``None`` when the header is missing, non-numeric (e.g. an HTTP-date),
    NaN/infinite, or negative.
    """
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        parsed = float(stripped)
    except ValueError:
        return None
    if not math.isfinite(parsed) or parsed < 0.0:
        return None
    return parsed


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff policy with injectable sleep and RNG."""

    max_retries: int
    base_delay: float
    max_delay: float
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    rng: Callable[[], float] = random.random

    def backoff(self, attempt: int, retry_after: float | None = None) -> float:
        """Compute wait seconds before retry number ``attempt`` (0-based)."""
        if retry_after is not None:
            return min(max(retry_after, 0.0), self.max_delay)
        exp = self.base_delay * (2**attempt)
        jitter = self.rng() * self.base_delay
        return min(exp + jitter, self.max_delay)

    @classmethod
    def from_settings(cls, s: Settings = settings) -> "RetryPolicy":
        """Build a ``RetryPolicy`` from application ``Settings``."""
        return cls(
            max_retries=s.LLM_MAX_RETRIES,
            base_delay=s.LLM_RETRY_BACKOFF_SECONDS,
            max_delay=s.LLM_RETRY_MAX_BACKOFF_SECONDS,
        )
