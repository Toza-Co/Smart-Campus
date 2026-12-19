"""Reachability check for the configured LLM endpoint (Task 1.10).

Backs ``GET /api/v1/health/llm`` so the Teams bot (Task 7.16) can fall back
cleanly when the Colab endpoint is off. Results are cached briefly so repeated
calls do not hammer Colab. Only status words are stored or logged: never the
key, the base URL, the model server's error text or an exception message.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, Literal

logger = logging.getLogger("smartcampus.llm.health")

LLMHealthStatus = Literal["ok", "down", "unauthorized", "fake"]

# Hard cap for one upstream check. A healthy tunnel answers in well under 1 s.
LLM_HEALTH_TIMEOUT_SECONDS: float = 3.0
# How long a result is reused before Colab is asked again.
LLM_HEALTH_CACHE_SECONDS: float = 10.0


class LLMHealthCache:
    """Caches the last status for ``ttl`` seconds; callers share one check."""

    def __init__(
        self,
        ttl: float = LLM_HEALTH_CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl
        self._clock = clock
        self._lock = asyncio.Lock()
        self._status: LLMHealthStatus | None = None
        self._checked_at = 0.0

    async def get(
        self, probe: Callable[[], Awaitable[LLMHealthStatus]]
    ) -> LLMHealthStatus:
        """Return the cached status, or run ``probe`` once when it is stale."""
        async with self._lock:
            if (
                self._status is not None
                and self._clock() - self._checked_at < self._ttl
            ):
                return self._status
            status = await probe()
            if status != self._status:
                logger.info("llm health: %s -> %s", self._status or "unknown", status)
            self._status = status
            self._checked_at = self._clock()
            return status


async def current_llm_status(
    client: object, cache: LLMHealthCache | None
) -> LLMHealthStatus:
    """Status of the app's LLM client, through ``cache``.

    Shared by ``GET /api/v1/health/llm`` and the Teams bot (Task 7.16). The
    fake provider is always ``"fake"``; a missing client or cache is ``"down"``.
    """
    if client is not None and getattr(client, "provider", None) == "fake":
        return "fake"
    check = getattr(client, "check_health", None)
    if check is None or cache is None:
        return "down"

    async def _probe() -> LLMHealthStatus:
        result: LLMHealthStatus = await check(LLM_HEALTH_TIMEOUT_SECONDS)
        return result

    return await cache.get(_probe)
