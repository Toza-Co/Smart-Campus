"""In-memory guards for the Teams bot: rate limits, duplicate deliveries, key hashing.

All state lives in one process and is lost on restart, which is fine for a
single bot worker: nothing about users is stored anywhere else.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import OrderedDict, deque
from typing import Callable, Deque, Dict, Literal, Optional

Clock = Callable[[], float]

# Teams retries an activity it thinks timed out; ten minutes covers that.
DEDUP_TTL_SECONDS: float = 600.0
DEDUP_MAX_ENTRIES: int = 10_000


class UserKeyHasher:
    """Keyed SHA-256 of a Teams user id; the raw id is never kept or logged.

    The key is random per process, so hashes cannot be matched across
    restarts or against other systems.
    """

    def __init__(self, key: Optional[bytes] = None) -> None:
        self._key = key or secrets.token_bytes(32)

    def __call__(self, raw_user_id: str) -> str:
        return hmac.new(
            self._key, raw_user_id.encode("utf-8"), hashlib.sha256
        ).hexdigest()[:16]


RateDecision = Literal["ok", "user_limited", "global_limited"]


class SlidingWindowLimiter:
    """Per-user and global request limits over one sliding time window.

    A request rejected by either limit is not counted, so a user who keeps
    sending while limited is let back in once the window moves on.
    """

    def __init__(
        self,
        *,
        per_user: int,
        global_limit: int,
        window_seconds: float,
        clock: Clock = time.monotonic,
    ) -> None:
        self._per_user = per_user
        self._global = global_limit
        self._window = window_seconds
        self._clock = clock
        self._users: Dict[str, Deque[float]] = {}
        self._all: Deque[float] = deque()

    def _trim(self, hits: Deque[float], now: float) -> None:
        while hits and now - hits[0] >= self._window:
            hits.popleft()

    def check(self, user_key: str) -> RateDecision:
        """Record one request for ``user_key`` if both limits allow it."""
        now = self._clock()
        self._trim(self._all, now)
        hits = self._users.get(user_key)
        if hits is not None:
            self._trim(hits, now)
            if not hits:
                del self._users[user_key]
                hits = None
        if hits is not None and len(hits) >= self._per_user:
            return "user_limited"
        if len(self._all) >= self._global:
            return "global_limited"
        if hits is None:
            hits = self._users[user_key] = deque()
        hits.append(now)
        self._all.append(now)
        return "ok"


class ActivityDedup:
    """Remembers recently seen activity ids so a Teams retry is answered once."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEDUP_TTL_SECONDS,
        max_entries: int = DEDUP_MAX_ENTRIES,
        clock: Clock = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._seen: "OrderedDict[str, float]" = OrderedDict()

    def first_time(self, key: str) -> bool:
        """True the first time ``key`` is seen within the TTL, False after."""
        now = self._clock()
        while self._seen:
            oldest_key, seen_at = next(iter(self._seen.items()))
            if now - seen_at < self._ttl and len(self._seen) < self._max:
                break
            self._seen.pop(oldest_key)
        if key in self._seen:
            return False
        self._seen[key] = now
        return True
