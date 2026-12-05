"""Integration coverage for the Chaos Lab toggle, injectors, and reset."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text

from app.core.config import settings
from app.core.database import readonly_session_factory
from app.main import create_app
from app.models import (
    Incident,
    IncidentLog,
    IntegrationDlq,
    Inventory,
    InventoryLedger,
    Order,
    OrderItem,
    Sku,
    TriageRun,
    Warehouse,
)
from app.services import chaos_service

pytestmark = pytest.mark.integration

CHAOS_DLQ_KEYS = (
    "chaos-inc03-qty-string",
    "chaos-inc03-unknown-sku",
    "chaos-inc03-missing-city",
)

_ATP_DRIFT_SQL = text(
    """
    SELECT COUNT(*)
    FROM (
        SELECT i.id
        FROM inventory i
        LEFT JOIN orders o ON o.assigned_warehouse_id = i.warehouse_id
        LEFT JOIN order_items oi ON oi.order_id = o.id AND oi.sku_id = i.sku_id
        GROUP BY i.id, i.on_hand_qty, i.allocated_qty
        HAVING i.allocated_qty <> COALESCE(
                   SUM(oi.allocated_qty)
                   FILTER (WHERE o.status IN ('ALLOCATING', 'ALLOCATED')),
                   0
               )
            OR (i.on_hand_qty - i.allocated_qty) < 0
    ) AS drift
    """
)


@dataclass(frozen=True)
class InventoryState:
    on_hand_qty: int
    allocated_qty: int
    safety_stock: int
    version: int


@dataclass(frozen=True)
class OrderState:
    id: UUID
    status: str
    priority: str
    ship_to_city: str
    assigned_warehouse_id: UUID | None
    sla_due_at: datetime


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


async def _inventory_state(warehouse_code: str, sku_code: str) -> InventoryState:
    async with readonly_session_factory() as session:
        inventory = (
            await session.execute(
                select(Inventory)
                .join(Warehouse, Warehouse.id == Inventory.warehouse_id)
                .join(Sku, Sku.id == Inventory.sku_id)
                .where(
                    Warehouse.code == warehouse_code,
                    Sku.sku_code == sku_code,
                )
            )
        ).scalar_one()
    return InventoryState(
        on_hand_qty=inventory.on_hand_qty,
        allocated_qty=inventory.allocated_qty,
        safety_stock=inventory.safety_stock,
        version=inventory.version,
    )


async def _order_state(order_number: str) -> OrderState | None:
    async with readonly_session_factory() as session:
        order = (
            await session.execute(select(Order).where(Order.order_number == order_number))
        ).scalar_one_or_none()
    if order is None:
        return None
    return OrderState(
        id=order.id,
        status=order.status,
        priority=order.priority,
        ship_to_city=order.ship_to_city,
        assigned_warehouse_id=order.assigned_warehouse_id,
        sla_due_at=order.sla_due_at,
    )


async def _order_items(order_number: str) -> list[tuple[str, int, int]]:
    async with readonly_session_factory() as session:
        rows = (
            await session.execute(
                select(Sku.sku_code, OrderItem.ordered_qty, OrderItem.allocated_qty)
                .join(Order, Order.id == OrderItem.order_id)
                .join(Sku, Sku.id == OrderItem.sku_id)
                .where(Order.order_number == order_number)
                .order_by(Sku.sku_code)
            )
        ).all()
    return [(str(sku_code), int(ordered), int(allocated)) for sku_code, ordered, allocated in rows]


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


async def _atp_drift_rows() -> int:
    async with readonly_session_factory() as session:
        return int((await session.execute(_ATP_DRIFT_SQL)).scalar_one())


async def _chaos_dlq_rows() -> list[IntegrationDlq]:
    async with readonly_session_factory() as session:
        return list(
            (
                await session.execute(
                    select(IntegrationDlq)
                    .where(IntegrationDlq.idempotency_key.in_(CHAOS_DLQ_KEYS))
                    .order_by(IntegrationDlq.idempotency_key)
                )
            )
            .scalars()
            .all()
        )


async def test_chaos_toggle_disabled_returns_404_and_hides_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_chaos_lab", False)
    disabled_app = create_app()
    correlation_id = "corr-chaos-disabled"

    async with AsyncClient(
        transport=ASGITransport(app=disabled_app),
        base_url="http://testserver",
    ) as client:
        trigger = await client.post(
            "/api/v1/chaos/trigger/INC-02",
            headers={"x-correlation-id": correlation_id},
        )
        reset = await client.post(
            "/api/v1/chaos/reset",
            headers={"x-correlation-id": correlation_id},
        )

    assert trigger.status_code == 404
    assert trigger.json()["error_code"] == "NOT_FOUND"
    assert trigger.json()["correlation_id"] == correlation_id
    assert trigger.headers["x-correlation-id"] == correlation_id
    assert reset.status_code == 404
    assert reset.json()["error_code"] == "NOT_FOUND"

    paths = disabled_app.openapi()["paths"]
    assert "/api/v1/chaos/trigger/{scenario_id}" not in paths
    assert "/api/v1/chaos/reset" not in paths


async def test_chaos_toggle_enabled_registers_routes(enabled_app: FastAPI) -> None:
    paths = enabled_app.openapi()["paths"]
    assert "/api/v1/chaos/trigger/{scenario_id}" in paths
    assert "/api/v1/chaos/reset" in paths


async def test_inc02_injects_negative_atp_and_orphaned_allocation(
    chaos_client: AsyncClient,
) -> None:
    response = await chaos_client.post("/api/v1/chaos/trigger/INC-02")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scenario_id"] == "INC-02"
    assert body["incident_key"] == "SP-1002"
    assert body["status"] == "INJECTED"
    assert body["details"]["available_to_promise"] < 0
    assert body["details"]["recorded_allocated"] > body["details"]["true_open_allocated"]

    order = await _order_state("ORD-2026-1002")
    assert order is not None
    assert order.status == "CANCELLED"
    assert await _order_items("ORD-2026-1002") == [
        ("SKU-1002", 1, 1),
        ("SKU-1003", 4, 4),
    ]

    inventory = await _inventory_state("WH-CHN-01", "SKU-1002")
    assert inventory.on_hand_qty == 90
    assert inventory.allocated_qty == 93
    assert inventory.on_hand_qty - inventory.allocated_qty == -3
    assert inventory.version == 2

    incident = await _incident("INC-02")
    assert incident.status == "OPEN"
    assert incident.resolved_at is None
    assert await _chaos_log_count("corr-chaos-inc02-atp-drift") == 1
    assert await _count(InventoryLedger) == 19
    assert await _atp_drift_rows() >= 1

    repeated = await chaos_client.post("/api/v1/chaos/trigger/INC-02")
    assert repeated.status_code == 200
    assert await _chaos_log_count("corr-chaos-inc02-atp-drift") == 1


async def test_inc03_injects_three_failed_dlq_entries(chaos_client: AsyncClient) -> None:
    response = await chaos_client.post("/api/v1/chaos/trigger/INC-03")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scenario_id"] == "INC-03"
    assert body["incident_key"] == "SP-1003"
    assert body["details"]["dlq_entry_count"] == 3

    rows = await _chaos_dlq_rows()
    assert len(rows) == 3
    assert {row.idempotency_key for row in rows} == set(CHAOS_DLQ_KEYS)
    assert all(row.status == "FAILED" for row in rows)
    assert all(row.error_code == "EDI_SCHEMA_VALIDATION_FAILED" for row in rows)
    assert all(row.validation_errors for row in rows)

    quantity_row = next(row for row in rows if row.idempotency_key == "chaos-inc03-qty-string")
    assert quantity_row.raw_payload["items"][0]["quantity"] == "five"
    unknown_sku_row = next(row for row in rows if row.idempotency_key == "chaos-inc03-unknown-sku")
    assert unknown_sku_row.raw_payload["items"][0]["sku_code"] == "SKU-9999"
    missing_city_row = next(
        row for row in rows if row.idempotency_key == "chaos-inc03-missing-city"
    )
    assert "ship_to_city" not in missing_city_row.raw_payload

    assert await _count(IntegrationDlq) == 6
    assert await _chaos_log_count("corr-chaos-inc03-edi-dlq") == 1
    assert (await _incident("INC-03")).status == "OPEN"

    repeated = await chaos_client.post("/api/v1/chaos/trigger/INC-03")
    assert repeated.status_code == 200
    assert await _count(IntegrationDlq) == 6
    assert await _chaos_log_count("corr-chaos-inc03-edi-dlq") == 1


async def test_inc05_injects_chennai_stockout_and_expedited_sla_risk(
    chaos_client: AsyncClient,
) -> None:
    response = await chaos_client.post("/api/v1/chaos/trigger/INC-05")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scenario_id"] == "INC-05"
    assert body["incident_key"] == "SP-1005"
    assert body["details"]["on_hand_qty"] < body["details"]["safety_stock"]

    inventory = await _inventory_state("WH-CHN-01", "SKU-1008")
    assert inventory.on_hand_qty == 14
    assert inventory.allocated_qty == 0
    assert inventory.safety_stock == 15
    assert inventory.on_hand_qty < inventory.safety_stock

    order = await _order_state("ORD-2026-9005")
    assert order is not None
    assert order.status == "BACKORDERED"
    assert order.priority == "EXPEDITED"
    assert order.ship_to_city == "Chennai"
    assert order.assigned_warehouse_id is not None
    remaining_seconds = (order.sla_due_at - datetime.now(UTC)).total_seconds()
    assert 0 < remaining_seconds < 45 * 60
    assert await _order_items("ORD-2026-9005") == [("SKU-1008", 6, 0)]

    assert await _chaos_log_count("corr-chaos-inc05-stockout-sla") == 1
    assert (await _incident("INC-05")).status == "OPEN"

    repeated = await chaos_client.post("/api/v1/chaos/trigger/INC-05")
    assert repeated.status_code == 200
    assert await _count(Order, Order.order_number == "ORD-2026-9005") == 1
    assert await _chaos_log_count("corr-chaos-inc05-stockout-sla") == 1
    assert (await _inventory_state("WH-CHN-01", "SKU-1008")).on_hand_qty == 14


async def test_reset_restores_baseline_after_all_injections(
    chaos_client: AsyncClient,
) -> None:
    for scenario_id in ("INC-02", "INC-03", "INC-05"):
        response = await chaos_client.post(f"/api/v1/chaos/trigger/{scenario_id}")
        assert response.status_code == 200, response.text

    assert await _atp_drift_rows() >= 1
    assert await _count(Order) == 13
    assert await _count(IntegrationDlq) == 6
    assert await _count(IncidentLog) == 13

    reset = await chaos_client.post("/api/v1/chaos/reset")
    assert reset.status_code == 200, reset.text
    body = reset.json()
    assert body["status"] == "RESET"
    assert body["restored_inventory_rows"] == 3
    assert body["removed_orders"] == 1
    assert body["cleared_dlq_rows"] == 3
    assert body["cleared_incident_logs"] == 3
    assert body["cleared_triage_runs"] == 0

    order = await _order_state("ORD-2026-1002")
    assert order is not None
    assert order.status == "ALLOCATED"
    assert await _order_items("ORD-2026-1002") == [
        ("SKU-1002", 1, 1),
        ("SKU-1003", 4, 4),
    ]
    assert await _order_state("ORD-2026-9005") is None

    sku_1002 = await _inventory_state("WH-CHN-01", "SKU-1002")
    assert (sku_1002.on_hand_qty, sku_1002.allocated_qty, sku_1002.version) == (90, 1, 1)
    sku_1003 = await _inventory_state("WH-CHN-01", "SKU-1003")
    assert (sku_1003.on_hand_qty, sku_1003.allocated_qty, sku_1003.version) == (110, 4, 1)
    sku_1008 = await _inventory_state("WH-CHN-01", "SKU-1008")
    assert (sku_1008.on_hand_qty, sku_1008.allocated_qty, sku_1008.version) == (60, 0, 1)

    assert await _atp_drift_rows() == 0
    assert await _count(Order) == 12
    assert await _count(IntegrationDlq) == 3
    assert await _count(IncidentLog) == 10
    assert await _count(TriageRun) == 0
    assert await _count(Incident) == 5
    assert await _chaos_dlq_rows() == []
    for scenario_code in ("INC-02", "INC-03", "INC-05"):
        incident = await _incident(scenario_code)
        assert incident.status == "OPEN"
        assert incident.resolved_at is None

    repeated = await chaos_client.post("/api/v1/chaos/reset")
    assert repeated.status_code == 200
    repeated_body = repeated.json()
    assert repeated_body["removed_orders"] == 0
    assert repeated_body["cleared_dlq_rows"] == 0
    assert repeated_body["cleared_incident_logs"] == 0
    assert repeated_body["restored_inventory_rows"] == 3
    assert (await _inventory_state("WH-CHN-01", "SKU-1002")).allocated_qty == 1


@pytest.mark.parametrize("scenario_id", ["INC-99", "not-a-scenario"])
async def test_unknown_scenario_returns_404(
    chaos_client: AsyncClient,
    scenario_id: str,
) -> None:
    response = await chaos_client.post(f"/api/v1/chaos/trigger/{scenario_id}")
    assert response.status_code == 404
    body = response.json()
    assert body["error_code"] == "NOT_FOUND"
    assert body["details"]["scenario_id"] == scenario_id
    assert body["details"]["supported_scenarios"] == [
        "INC-01",
        "INC-02",
        "INC-03",
        "INC-04",
        "INC-05",
    ]
    assert await _count(IncidentLog, IncidentLog.correlation_id.like("corr-chaos-%")) == 0
