"""Offline tests for the in-memory sliding-window rate limiter."""

from __future__ import annotations

import pytest

from app.core.rate_limit import SlidingWindowRateLimiter

pytestmark = pytest.mark.unit


class _FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_limiter_allows_up_to_limit_then_denies() -> None:
    clock = _FakeClock()
    limiter = SlidingWindowRateLimiter(limit=2, window_seconds=60, clock=clock)

    first = limiter.check("client-a")
    second = limiter.check("client-a")
    third = limiter.check("client-a")

    assert first.allowed is True
    assert first.remaining == 1
    assert second.allowed is True
    assert second.remaining == 0
    assert third.allowed is False
    assert third.remaining == 0
    assert third.retry_after_seconds == 60


def test_limiter_window_expires_old_attempts() -> None:
    clock = _FakeClock()
    limiter = SlidingWindowRateLimiter(limit=1, window_seconds=60, clock=clock)

    assert limiter.check("client-a").allowed is True
    assert limiter.check("client-a").allowed is False

    clock.now += 60.1

    decision = limiter.check("client-a")
    assert decision.allowed is True
    assert decision.remaining == 0


def test_limiter_keys_are_isolated() -> None:
    limiter = SlidingWindowRateLimiter(limit=1, clock=_FakeClock())

    assert limiter.check("client-a").allowed is True
    assert limiter.check("client-b").allowed is True
    assert limiter.check("client-a").allowed is False
    assert limiter.check("client-b").allowed is False


def test_limiter_blank_key_uses_anonymous_bucket() -> None:
    limiter = SlidingWindowRateLimiter(limit=1, clock=_FakeClock())

    assert limiter.check("   ").allowed is True
    assert limiter.check("").allowed is False


def test_limiter_reset_clears_all_buckets() -> None:
    limiter = SlidingWindowRateLimiter(limit=1, clock=_FakeClock())

    assert limiter.check("client-a").allowed is True
    limiter.reset()

    assert limiter.check("client-a").allowed is True


@pytest.mark.parametrize(("limit", "window"), [(0, 60.0), (-1, 60.0), (1, 0.0), (1, -5.0)])
def test_limiter_rejects_invalid_configuration(limit: int, window: float) -> None:
    with pytest.raises(ValueError):
        SlidingWindowRateLimiter(limit=limit, window_seconds=window)
