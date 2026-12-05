"""In-memory sliding-window rate limiting for free-tier quota protection.

The API runs as a single process for this project, so a thread-safe in-memory
limiter is sufficient. It protects Groq's free-tier quota without adding a
Redis or hosted dependency.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock

__all__ = [
    "RateLimitDecision",
    "SlidingWindowRateLimiter",
]

_DEFAULT_WINDOW_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Outcome of one rate-limit check."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


class SlidingWindowRateLimiter:
    """Allow at most ``limit`` checks per key in a rolling time window."""

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: float = _DEFAULT_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")

        self._limit = limit
        self._window_seconds = window_seconds
        self._clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = Lock()

    @property
    def limit(self) -> int:
        """Maximum number of allowed checks per key and window."""
        return self._limit

    @property
    def window_seconds(self) -> float:
        """Length of the rolling window in seconds."""
        return self._window_seconds

    def check(self, key: str) -> RateLimitDecision:
        """Record one attempt for ``key`` and report whether it is allowed."""
        normalized_key = key.strip() or "anonymous"
        now = self._clock()
        cutoff = now - self._window_seconds

        with self._lock:
            events = self._events.setdefault(normalized_key, deque())
            while events and events[0] <= cutoff:
                events.popleft()

            if len(events) >= self._limit:
                retry_after = max(1, math.ceil(events[0] + self._window_seconds - now))
                return RateLimitDecision(
                    allowed=False,
                    limit=self._limit,
                    remaining=0,
                    retry_after_seconds=retry_after,
                )

            events.append(now)
            return RateLimitDecision(
                allowed=True,
                limit=self._limit,
                remaining=self._limit - len(events),
                retry_after_seconds=0,
            )

    def reset(self) -> None:
        """Drop all tracked attempts (used by tests and sandbox resets)."""
        with self._lock:
            self._events.clear()
