"""Managed database lock holders for the Chaos Lab ``INC-01`` scenario.

The registry keeps one dedicated SQLAlchemy/asyncpg connection per managed lock
key inside an open transaction. The transaction holds ``SELECT ... FOR UPDATE``
on the requested inventory row until the holder is released manually, the
sandbox is reset, or the configured TTL expires. Expiry always rolls back and
returns the connection to the pool so a forgotten demo click cannot wedge
PostgreSQL indefinitely.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncTransaction

from app.core.config import settings
from app.core.database import app_engine
from app.core.errors import NotFoundError, ValidationError
from app.core.logging import get_logger
from app.models import Inventory, Sku, Warehouse

__all__ = [
    "LockSnapshot",
    "acquire_inventory_lock",
    "active_lock_count",
    "get_lock_snapshot",
    "list_lock_snapshots",
    "release_all_locks",
    "release_lock",
]

logger = get_logger(__name__)

_LOCK_HOLDERS: dict[str, _LockHandle] = {}
_GUARD: asyncio.Lock | None = None
_GUARD_LOOP: asyncio.AbstractEventLoop | None = None


@dataclass(frozen=True, slots=True)
class LockSnapshot:
    """Public, immutable view of one managed lock holder."""

    key: str
    warehouse_code: str
    sku_code: str
    blocking_pid: int
    acquired_at: datetime
    expires_at: datetime
    ttl_seconds: int

    def is_expired(self, *, now: datetime | None = None) -> bool:
        """Return True when the TTL has elapsed at ``now`` (defaults to UTC now)."""
        reference = now if now is not None else datetime.now(UTC)
        return reference >= self.expires_at

    def remaining_seconds(self, *, now: datetime | None = None) -> float:
        """Return the non-negative number of seconds remaining before expiry."""
        reference = now if now is not None else datetime.now(UTC)
        return max((self.expires_at - reference).total_seconds(), 0.0)


@dataclass(slots=True)
class _LockHandle:
    """Internal holder that owns the open transaction and its expiry task."""

    snapshot: LockSnapshot
    connection: AsyncConnection
    transaction: AsyncTransaction
    expiry_task: asyncio.Task[None] | None = field(default=None)
    released: bool = False


def _guard_for_current_loop() -> asyncio.Lock:
    """Return a guard bound to the running event loop.

    Pytest creates a fresh event loop per async test. Reusing a module-level
    ``asyncio.Lock`` across loops raises ``RuntimeError`` once it has waited, so
    the guard is recreated when the loop changes.
    """
    global _GUARD, _GUARD_LOOP

    loop = asyncio.get_running_loop()
    if _GUARD is None or _GUARD_LOOP is not loop:
        if _LOCK_HOLDERS and _GUARD_LOOP is not None:
            logger.warning(
                "chaos.lock_registry_loop_changed",
                active_lock_holders=len(_LOCK_HOLDERS),
            )
        _GUARD = asyncio.Lock()
        _GUARD_LOOP = loop
    return _GUARD


async def acquire_inventory_lock(
    *,
    key: str,
    warehouse_code: str,
    sku_code: str,
    ttl_seconds: int | None = None,
) -> LockSnapshot:
    """Acquire and hold ``SELECT ... FOR UPDATE`` on one inventory row.

    The call is idempotent for an unexpired key: a second acquisition returns the
    existing snapshot without opening another connection. The TTL is capped by
    ``CHAOS_LOCK_MAX_TTL_SECONDS`` so callers cannot exceed the safety limit.
    """
    lock_key = _require_identifier("lock key", key)
    warehouse = _require_identifier("warehouse code", warehouse_code)
    sku = _require_identifier("sku code", sku_code)
    requested_ttl = settings.chaos_lock_max_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
    ttl = max(1, min(requested_ttl, settings.chaos_lock_max_ttl_seconds))

    guard = _guard_for_current_loop()
    async with guard:
        existing = _LOCK_HOLDERS.get(lock_key)
        if existing is not None:
            if not existing.snapshot.is_expired():
                return existing.snapshot
            _LOCK_HOLDERS.pop(lock_key, None)
            await _close_handle(existing, reason="expired_before_reacquire")

        connection = await app_engine.connect()
        transaction: AsyncTransaction | None = None
        try:
            transaction = await connection.begin()
            inventory_id = await _resolve_inventory_id(connection, warehouse, sku)
            locked_id = (
                await connection.execute(
                    select(Inventory.id).where(Inventory.id == inventory_id).with_for_update()
                )
            ).scalar_one_or_none()
            if locked_id is None:
                raise NotFoundError(
                    "Inventory row disappeared before the Chaos Lab could lock it.",
                    details={"warehouse_code": warehouse, "sku_code": sku},
                )
            blocking_pid = int(
                (await connection.execute(text("SELECT pg_backend_pid()"))).scalar_one()
            )
        except BaseException:
            if transaction is not None:
                with suppress(Exception):
                    await transaction.rollback()
            with suppress(Exception):
                await connection.close()
            raise

        now = datetime.now(UTC)
        snapshot = LockSnapshot(
            key=lock_key,
            warehouse_code=warehouse,
            sku_code=sku,
            blocking_pid=blocking_pid,
            acquired_at=now,
            expires_at=now + timedelta(seconds=ttl),
            ttl_seconds=ttl,
        )
        handle = _LockHandle(
            snapshot=snapshot,
            connection=connection,
            transaction=transaction,
        )
        _LOCK_HOLDERS[lock_key] = handle
        handle.expiry_task = asyncio.create_task(
            _expire_handle(lock_key, handle),
            name=f"chaos-lock-ttl:{lock_key}",
        )
        logger.info(
            "chaos.lock_acquired",
            lock_key=lock_key,
            warehouse_code=warehouse,
            sku_code=sku,
            blocking_pid=blocking_pid,
            ttl_seconds=ttl,
        )
        return snapshot


async def release_lock(key: str, *, reason: str = "manual") -> LockSnapshot | None:
    """Release one managed lock holder and return its final snapshot."""
    lock_key = _require_identifier("lock key", key)

    async with _guard_for_current_loop():
        handle = _LOCK_HOLDERS.pop(lock_key, None)
        if handle is None:
            return None
        await _close_handle(handle, reason=reason)
        return handle.snapshot


async def release_all_locks(*, reason: str = "manual") -> int:
    """Release every managed lock holder, returning the number released."""
    async with _guard_for_current_loop():
        handles = [(key, _LOCK_HOLDERS.pop(key)) for key in sorted(_LOCK_HOLDERS)]
        for _, handle in handles:
            await _close_handle(handle, reason=reason)
        return len(handles)


def get_lock_snapshot(key: str) -> LockSnapshot | None:
    """Return the active snapshot for ``key`` without changing registry state."""
    handle = _LOCK_HOLDERS.get(key.strip().upper())
    return handle.snapshot if handle is not None else None


def list_lock_snapshots() -> list[LockSnapshot]:
    """Return all active lock snapshots in deterministic key order."""
    return [_LOCK_HOLDERS[key].snapshot for key in sorted(_LOCK_HOLDERS)]


def active_lock_count() -> int:
    """Return the number of active managed lock holders."""
    return len(_LOCK_HOLDERS)


async def _resolve_inventory_id(
    connection: AsyncConnection,
    warehouse_code: str,
    sku_code: str,
) -> UUID:
    inventory_id = (
        await connection.execute(
            select(Inventory.id)
            .join(Warehouse, Warehouse.id == Inventory.warehouse_id)
            .join(Sku, Sku.id == Inventory.sku_id)
            .where(
                Warehouse.code == warehouse_code,
                Sku.sku_code == sku_code,
            )
        )
    ).scalar_one_or_none()
    if inventory_id is None:
        raise NotFoundError(
            "Baseline inventory row for the managed lock was not found.",
            details={"warehouse_code": warehouse_code, "sku_code": sku_code},
        )
    return cast(UUID, inventory_id)


async def _expire_handle(key: str, handle: _LockHandle) -> None:
    """Sleep until the TTL and then release the holder automatically."""
    try:
        delay = handle.snapshot.remaining_seconds()
        await asyncio.sleep(delay)
        released = await release_lock(key, reason="ttl_expired")
        if released is not None:
            logger.info(
                "chaos.lock_ttl_expired",
                lock_key=key,
                blocking_pid=released.blocking_pid,
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(
            "chaos.lock_ttl_release_failed",
            lock_key=key,
            error=str(exc),
        )


async def _close_handle(handle: _LockHandle, *, reason: str) -> None:
    """Roll back the holding transaction and return its connection to the pool."""
    if handle.released:
        return
    handle.released = True

    expiry_task = handle.expiry_task
    if expiry_task is not None and expiry_task is not asyncio.current_task():
        expiry_task.cancel()
        with suppress(asyncio.CancelledError):
            await expiry_task

    try:
        await handle.transaction.rollback()
    except Exception as exc:
        logger.warning(
            "chaos.lock_rollback_failed",
            lock_key=handle.snapshot.key,
            error=str(exc),
        )
    try:
        await handle.connection.close()
    except Exception as exc:
        logger.warning(
            "chaos.lock_close_failed",
            lock_key=handle.snapshot.key,
            error=str(exc),
        )

    logger.info(
        "chaos.lock_released",
        lock_key=handle.snapshot.key,
        blocking_pid=handle.snapshot.blocking_pid,
        reason=reason,
    )


def _require_identifier(label: str, value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValidationError(
            f"Managed lock {label} must not be empty.",
            details={"field": label},
        )
    return normalized.upper() if label == "lock key" else normalized
