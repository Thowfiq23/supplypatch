"""Integration coverage for INC-01 managed locks and INC-04 statement timeouts."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.core.config import settings
from app.core.database import app_session_factory, readonly_session_factory
from app.main import create_app
from app.models import Incident, IncidentLog, Inventory, Order, OrderItem, Sku, Warehouse
from app.services import chaos_locks, chaos_service

pytestmark = pytest.mark.integration

INC01_ORDER_NUMBERS = (
    "ORD-2026-9101",
    "ORD-2026-9102",
    "ORD-2026-9103",
)
INC01_CORRELATION_ID = "corr-chaos-inc01-lock-contention"
INC04_CORRELATION_ID = "corr-chaos-inc04-query-timeout"


@pytest.fixture(autouse=True)
async def _reset_sandbox() -> AsyncIterator[None]:
    """Keep the live sandbox clean before and after every chaos test."""
    await chaos_service.reset_chaos()
    yield
    await chaos_service.reset_chaos()


@pytest.fixture
def enabled_app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(settings, "enable_chaos_lab", True)
    return create_app()


@pytest.fixture
async def chaos_client(enabled_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=enabled_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def _count(model: type[Any], *criteria: Any) -> int:
    async with readonly_session_factory() as session:
        statement = select(func.count()).select_from(model)
        if criteria:
            statement = statement.where(*criteria)
        return int((await session.execute(statement)).scalar_one())


async def _incident(scenario_code: str) -> Incident:
    async with readonly_session_factory() as session:
        return (
            await session.execute(select(Incident).where(Incident.scenario_code == scenario_code))
        ).scalar_one()


async def _chaos_log_count(correlation_id: str) -> int:
    return await _count(IncidentLog, IncidentLog.correlation_id == correlation_id)


async def _inventory_id(warehouse_code: str, sku_code: str) -> UUID:
    async with readonly_session_factory() as session:
        return (
            await session.execute(
                select(Inventory.id)
                .join(Warehouse, Warehouse.id == Inventory.warehouse_id)
                .join(Sku, Sku.id == Inventory.sku_id)
                .where(Warehouse.code == warehouse_code, Sku.sku_code == sku_code)
            )
        ).scalar_one()


async def _lock_rows(pid: int) -> int:
    """Count granted locks on the inventory relation for one backend PID."""
    async with app_session_factory() as session:
        return int(
            (
                await session.execute(
                    text(
                        """
                        SELECT COUNT(*)
                        FROM pg_locks l
                        JOIN pg_class c ON c.oid = l.relation
                        WHERE l.pid = :pid
                          AND l.granted
                          AND c.relname = 'inventory'
                        """
                    ),
                    {"pid": pid},
                )
            ).scalar_one()
        )


async def _activity_state(pid: int) -> str | None:
    async with app_session_factory() as session:
        return (
            await session.execute(
                text("SELECT state FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            )
        ).scalar_one_or_none()


async def _inc01_orders() -> list[tuple[str, str, str, int, int]]:
    async with readonly_session_factory() as session:
        rows = (
            await session.execute(
                select(
                    Order.order_number,
                    Order.status,
                    Sku.sku_code,
                    OrderItem.ordered_qty,
                    OrderItem.allocated_qty,
                )
                .join(OrderItem, OrderItem.order_id == Order.id)
                .join(Sku, Sku.id == OrderItem.sku_id)
                .where(Order.order_number.in_(INC01_ORDER_NUMBERS))
                .order_by(Order.order_number)
            )
        ).all()
    return [
        (str(order_number), str(status), str(sku_code), int(ordered), int(allocated))
        for order_number, status, sku_code, ordered, allocated in rows
    ]


async def _wait_for(
    predicate: Callable[[], Awaitable[bool]],
    *,
    timeout_seconds: float = 5.0,
) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    while loop.time() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(0.1)
    return False


async def test_inc01_holds_managed_lock_and_creates_stuck_orders(
    chaos_client: AsyncClient,
) -> None:
    response = await chaos_client.post("/api/v1/chaos/trigger/INC-01")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scenario_id"] == "INC-01"
    assert body["incident_key"] == "SP-1001"
    assert body["status"] == "INJECTED"

    details = body["details"]
    pid = int(details["blocking_pid"])
    assert pid > 0
    assert details["warehouse_code"] == "WH-CHN-01"
    assert details["sku_code"] == "SKU-1001"
    assert details["ttl_seconds"] == settings.chaos_lock_max_ttl_seconds
    assert details["lock_timeout_ms"] == 5000
    assert details["stuck_order_count"] == 3
    assert set(details["stuck_order_numbers"]) == set(INC01_ORDER_NUMBERS)
    assert datetime.fromisoformat(details["expires_at"]) > datetime.now(UTC)

    snapshot = chaos_locks.get_lock_snapshot("INC-01")
    assert snapshot is not None
    assert snapshot.blocking_pid == pid
    assert snapshot.ttl_seconds == settings.chaos_lock_max_ttl_seconds
    assert await _lock_rows(pid) > 0
    assert await _activity_state(pid) == "idle in transaction"

    assert await _inc01_orders() == [
        ("ORD-2026-9101", "ALLOCATING", "SKU-1001", 2, 0),
        ("ORD-2026-9102", "ALLOCATING", "SKU-1001", 1, 0),
        ("ORD-2026-9103", "ALLOCATING", "SKU-1001", 2, 0),
    ]
    incident = await _incident("INC-01")
    assert incident.status == "OPEN"
    assert incident.resolved_at is None
    assert await _chaos_log_count(INC01_CORRELATION_ID) == 2

    repeated = await chaos_client.post("/api/v1/chaos/trigger/INC-01")
    assert repeated.status_code == 200
    assert repeated.json()["details"]["blocking_pid"] == pid
    assert len(await _inc01_orders()) == 3
    assert await _chaos_log_count(INC01_CORRELATION_ID) == 2


async def test_inc01_lock_blocks_competing_allocation(chaos_client: AsyncClient) -> None:
    response = await chaos_client.post("/api/v1/chaos/trigger/INC-01")
    assert response.status_code == 200, response.text
    inventory_id = await _inventory_id("WH-CHN-01", "SKU-1001")

    async with app_session_factory() as session:
        await session.execute(text("SET LOCAL lock_timeout = '250ms'"))
        with pytest.raises(DBAPIError) as exc_info:
            await session.execute(
                select(Inventory.id).where(Inventory.id == inventory_id).with_for_update()
            )

    assert "lock timeout" in str(exc_info.value).lower()
    assert chaos_locks.get_lock_snapshot("INC-01") is not None


async def test_inc01_reset_releases_lock_and_removes_stuck_orders(
    chaos_client: AsyncClient,
) -> None:
    response = await chaos_client.post("/api/v1/chaos/trigger/INC-01")
    assert response.status_code == 200, response.text
    pid = int(response.json()["details"]["blocking_pid"])
    assert await _lock_rows(pid) > 0

    reset = await chaos_client.post("/api/v1/chaos/reset")
    assert reset.status_code == 200, reset.text
    body = reset.json()
    assert body["status"] == "RESET"
    assert body["removed_orders"] == 3
    assert body["cleared_incident_logs"] == 2
    assert body["cleared_dlq_rows"] == 0
    assert body["cleared_triage_runs"] == 0
    assert body["restored_inventory_rows"] == 4

    assert chaos_locks.get_lock_snapshot("INC-01") is None
    assert await _lock_rows(pid) == 0
    assert await _inc01_orders() == []
    assert await _count(Order) == 12
    assert await _count(IncidentLog) == 10
    incident = await _incident("INC-01")
    assert incident.status == "OPEN"
    assert incident.resolved_at is None

    repeated = await chaos_client.post("/api/v1/chaos/reset")
    assert repeated.status_code == 200
    repeated_body = repeated.json()
    assert repeated_body["removed_orders"] == 0
    assert repeated_body["cleared_incident_logs"] == 0


async def test_inc01_manual_release_keeps_orders_for_requeue(
    chaos_client: AsyncClient,
) -> None:
    response = await chaos_client.post("/api/v1/chaos/trigger/INC-01")
    assert response.status_code == 200, response.text
    pid = int(response.json()["details"]["blocking_pid"])

    released = await chaos_locks.release_lock("INC-01", reason="remediation_test")
    assert released is not None
    assert released.blocking_pid == pid
    assert chaos_locks.get_lock_snapshot("INC-01") is None
    assert await _lock_rows(pid) == 0
    assert len(await _inc01_orders()) == 3

    retriggered = await chaos_client.post("/api/v1/chaos/trigger/INC-01")
    assert retriggered.status_code == 200
    assert len(await _inc01_orders()) == 3
    assert chaos_locks.get_lock_snapshot("INC-01") is not None


async def test_inc01_ttl_auto_releases_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chaos_lock_max_ttl_seconds", 3)
    snapshot = await chaos_locks.acquire_inventory_lock(
        key="INC-01",
        warehouse_code="WH-CHN-01",
        sku_code="SKU-1001",
        ttl_seconds=3,
    )
    pid = snapshot.blocking_pid
    assert snapshot.ttl_seconds == 3
    assert await _lock_rows(pid) > 0

    released = await _wait_for(
        lambda: _lock_is_released(pid),
        timeout_seconds=10.0,
    )
    assert released
    assert chaos_locks.get_lock_snapshot("INC-01") is None
    assert await _lock_rows(pid) == 0


async def _lock_is_released(pid: int) -> bool:
    return chaos_locks.get_lock_snapshot("INC-01") is None and await _lock_rows(pid) == 0


async def test_inc04_triggers_statement_timeout_and_stall_logs(
    chaos_client: AsyncClient,
) -> None:
    timeout_ms = settings.db_diagnostic_statement_timeout_ms
    started = time.perf_counter()
    response = await chaos_client.post("/api/v1/chaos/trigger/INC-04")
    wall_seconds = time.perf_counter() - started
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scenario_id"] == "INC-04"
    assert body["incident_key"] == "SP-1004"

    details = body["details"]
    assert details["statement_timeout_ms"] == timeout_ms
    assert details["observed_elapsed_ms"] >= timeout_ms
    assert details["query_fingerprint"] == "batch-dispatch-wildcard-scan"
    assert details["job_name"] == "dispatch-monitor"
    assert details["missed_cycles"] == 2
    assert details["seq_scan_tables"] == ["inventory_ledger", "incident_logs"]
    assert wall_seconds >= timeout_ms / 1000

    incident = await _incident("INC-04")
    assert incident.status == "OPEN"
    assert incident.resolved_at is None
    assert await _chaos_log_count(INC04_CORRELATION_ID) == 2
    assert await _count(IncidentLog) == 12

    reset = await chaos_client.post("/api/v1/chaos/reset")
    assert reset.status_code == 200, reset.text
    reset_body = reset.json()
    assert reset_body["removed_orders"] == 0
    assert reset_body["cleared_incident_logs"] == 2
    assert reset_body["cleared_triage_runs"] == 0
    assert await _count(IncidentLog) == 10
    assert (await _incident("INC-04")).status == "OPEN"


async def test_reset_after_inc01_and_inc04_clears_all_chaos_state(
    chaos_client: AsyncClient,
) -> None:
    inc01 = await chaos_client.post("/api/v1/chaos/trigger/INC-01")
    assert inc01.status_code == 200, inc01.text
    pid = int(inc01.json()["details"]["blocking_pid"])

    inc04 = await chaos_client.post("/api/v1/chaos/trigger/INC-04")
    assert inc04.status_code == 200, inc04.text
    assert await _lock_rows(pid) > 0

    reset = await chaos_client.post("/api/v1/chaos/reset")
    assert reset.status_code == 200, reset.text
    body = reset.json()
    assert body["removed_orders"] == 3
    assert body["cleared_incident_logs"] == 4
    assert body["cleared_dlq_rows"] == 0
    assert body["cleared_triage_runs"] == 0
    assert chaos_locks.get_lock_snapshot("INC-01") is None
    assert await _lock_rows(pid) == 0
    assert await _inc01_orders() == []
    assert await _count(Order) == 12
    assert await _count(IncidentLog) == 10
