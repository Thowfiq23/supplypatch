"""Pure unit tests for managed Chaos Lab locks and timeout classification."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.services.chaos_locks import LockSnapshot
from app.services.chaos_service import is_statement_timeout_error

pytestmark = pytest.mark.unit


def _snapshot(*, acquired_at: datetime, ttl_seconds: int = 120) -> LockSnapshot:
    return LockSnapshot(
        key="INC-01",
        warehouse_code="WH-CHN-01",
        sku_code="SKU-1001",
        blocking_pid=4242,
        acquired_at=acquired_at,
        expires_at=acquired_at + timedelta(seconds=ttl_seconds),
        ttl_seconds=ttl_seconds,
    )


def test_lock_snapshot_expiry_boundaries() -> None:
    acquired_at = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    snapshot = _snapshot(acquired_at=acquired_at)

    assert not snapshot.is_expired(now=acquired_at)
    assert not snapshot.is_expired(now=acquired_at + timedelta(seconds=119))
    assert snapshot.is_expired(now=acquired_at + timedelta(seconds=120))
    assert snapshot.is_expired(now=acquired_at + timedelta(seconds=121))


def test_lock_snapshot_remaining_seconds_never_negative() -> None:
    acquired_at = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    snapshot = _snapshot(acquired_at=acquired_at, ttl_seconds=30)

    assert snapshot.remaining_seconds(now=acquired_at) == 30.0
    assert snapshot.remaining_seconds(now=acquired_at + timedelta(seconds=10)) == 20.0
    assert snapshot.remaining_seconds(now=acquired_at + timedelta(seconds=45)) == 0.0


class _FakeDatabaseError(Exception):
    def __init__(self, message: str, *, sqlstate: str | None = None) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def test_statement_timeout_detected_from_sqlstate() -> None:
    assert is_statement_timeout_error(_FakeDatabaseError("cancelled", sqlstate="57014"))


def test_statement_timeout_detected_through_exception_chain() -> None:
    root = _FakeDatabaseError("canceling statement due to statement timeout")
    wrapped = _FakeDatabaseError("asyncpg query failed")
    wrapped.__cause__ = root

    assert is_statement_timeout_error(wrapped)


def test_statement_timeout_detected_from_message() -> None:
    assert is_statement_timeout_error(
        _FakeDatabaseError("canceling statement due to statement timeout")
    )


def test_non_timeout_database_error_is_rejected() -> None:
    assert not is_statement_timeout_error(
        _FakeDatabaseError("duplicate key value violates unique constraint", sqlstate="23505")
    )
    assert not is_statement_timeout_error(
        _FakeDatabaseError(
            "canceling statement due to lock timeout",
            sqlstate="55P03",
        )
    )
