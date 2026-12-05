"""Integration coverage for WMS/OMS, incident, dashboard, and DLQ routes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, func, select

from app.core.database import app_session_factory, readonly_session_factory
from app.main import app
from app.models import (
    Incident,
    IncidentLog,
    IntegrationDlq,
    Inventory,
    InventoryLedger,
    Order,
    OrderItem,
    Sku,
    Warehouse,
)

pytestmark = pytest.mark.integration

WAREHOUSE_CODE = "WH-CHN-01"
SKU_CODE = "SKU-1002"


@dataclass(frozen=True)
class InventorySnapshot:
    """Exact inventory row captured before a write-path test."""

    inventory_id: UUID
    on_hand_qty: int
    allocated_qty: int
    version: int
    updated_at: datetime


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Yield an in-process HTTP client bound to the FastAPI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


async def _inventory_snapshot() -> InventorySnapshot:
    """Read the current Chennai SKU position through the read-only role."""
    async with readonly_session_factory() as session:
        inventory = (
            await session.execute(
                select(Inventory)
                .join(Warehouse, Warehouse.id == Inventory.warehouse_id)
                .join(Sku, Sku.id == Inventory.sku_id)
                .where(
                    Warehouse.code == WAREHOUSE_CODE,
                    Sku.sku_code == SKU_CODE,
                )
            )
        ).scalar_one()
    return InventorySnapshot(
        inventory_id=inventory.id,
        on_hand_qty=inventory.on_hand_qty,
        allocated_qty=inventory.allocated_qty,
        version=inventory.version,
        updated_at=inventory.updated_at,
    )


async def _restore_inventory(snapshot: InventorySnapshot) -> None:
    """Restore the exact inventory row captured by :func:`_inventory_snapshot`."""
    async with app_session_factory() as session, session.begin():
        inventory = await session.get(Inventory, snapshot.inventory_id)
        if inventory is None:
            return
        inventory.on_hand_qty = snapshot.on_hand_qty
        inventory.allocated_qty = snapshot.allocated_qty
        inventory.version = snapshot.version
        inventory.updated_at = snapshot.updated_at


async def _purge_order(order_id: UUID | None, order_number: str | None) -> None:
    """Delete a test order and any ledger rows it appended."""
    async with app_session_factory() as session, session.begin():
        if order_number is not None:
            await session.execute(
                delete(InventoryLedger).where(InventoryLedger.reference_id == order_number)
            )
        if order_id is not None:
            await session.execute(delete(OrderItem).where(OrderItem.order_id == order_id))
            await session.execute(delete(Order).where(Order.id == order_id))


async def _ledger_rows(order_number: str) -> list[InventoryLedger]:
    """Return ledger rows for one order reference in insertion order."""
    async with readonly_session_factory() as session:
        return list(
            (
                await session.execute(
                    select(InventoryLedger)
                    .where(InventoryLedger.reference_id == order_number)
                    .order_by(InventoryLedger.id)
                )
            )
            .scalars()
            .all()
        )


def _assert_error_envelope(
    response: Response,
    *,
    status_code: int,
    error_code: str,
    correlation_id: str,
) -> dict[str, object]:
    """Assert the standardized JSON error envelope and its correlation ID."""
    assert response.status_code == status_code, response.text
    body = response.json()
    assert body["error_code"] == error_code
    assert body["correlation_id"] == correlation_id
    assert response.headers["x-correlation-id"] == correlation_id
    assert isinstance(body["details"], dict)
    return body


async def test_operational_read_routes_return_seeded_data(client: AsyncClient) -> None:
    warehouses = await client.get("/api/v1/warehouses")
    assert warehouses.status_code == 200
    assert {row["code"] for row in warehouses.json()} == {
        "WH-BLR-01",
        "WH-CHN-01",
        "WH-MUM-01",
    }

    inventory = await client.get(
        "/api/v1/inventory",
        params={"warehouse_code": WAREHOUSE_CODE, "sku_code": SKU_CODE},
    )
    assert inventory.status_code == 200
    positions = inventory.json()
    assert len(positions) == 1
    assert positions[0]["warehouse_code"] == WAREHOUSE_CODE
    assert positions[0]["sku_code"] == SKU_CODE
    assert (
        positions[0]["available_to_promise"]
        == positions[0]["on_hand_qty"] - positions[0]["allocated_qty"]
    )

    low_stock = await client.get("/api/v1/inventory", params={"low_stock_only": True})
    assert low_stock.status_code == 200
    assert all(position["is_low_stock"] for position in low_stock.json())

    orders = await client.get("/api/v1/orders", params={"limit": 3})
    assert orders.status_code == 200
    assert len(orders.json()) == 3

    allocated_orders = await client.get("/api/v1/orders", params={"status": "ALLOCATED"})
    assert allocated_orders.status_code == 200
    assert allocated_orders.json()
    assert all(order["status"] == "ALLOCATED" for order in allocated_orders.json())

    incidents = await client.get("/api/v1/incidents", params={"status": "OPEN"})
    assert incidents.status_code == 200
    assert len(incidents.json()) == 5
    assert all(incident["status"] == "OPEN" for incident in incidents.json())

    dashboard = await client.get("/api/v1/dashboard/summary")
    assert dashboard.status_code == 200
    summary = dashboard.json()
    assert summary["total_open"] == 5
    assert summary["open_p1"] + summary["open_p2"] + summary["open_p3"] == 5
    assert summary["dlq_failed"] == 3
    assert summary["low_atp_skus"] >= 0
    assert summary["sla_breaching_soon"] >= 0

    dlq = await client.get("/api/v1/dlq", params={"status": "FAILED"})
    assert dlq.status_code == 200
    assert len(dlq.json()) == 3
    assert all(entry["status"] == "FAILED" for entry in dlq.json())


async def test_incident_detail_and_logs_routes(client: AsyncClient) -> None:
    incidents = (await client.get("/api/v1/incidents")).json()
    incident_id = incidents[0]["id"]

    detail = await client.get(f"/api/v1/incidents/{incident_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["id"] == incident_id
    assert body["incident_key"] == incidents[0]["incident_key"]
    assert body["logs"]
    assert all(log["incident_id"] == incident_id for log in body["logs"])

    logs = await client.get(f"/api/v1/incidents/{incident_id}/logs")
    assert logs.status_code == 200
    assert logs.json() == body["logs"]


async def test_dlq_detail_route(client: AsyncClient) -> None:
    entries = (await client.get("/api/v1/dlq")).json()
    entry = entries[0]

    detail = await client.get(f"/api/v1/dlq/{entry['id']}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["id"] == entry["id"]
    assert body["source_system"] == entry["source_system"]
    assert isinstance(body["raw_payload"], dict)
    assert isinstance(body["validation_errors"], list)


async def test_invalid_query_parameters_return_422_envelopes(client: AsyncClient) -> None:
    correlation_id = "corr-query-params"

    limit_response = await client.get(
        "/api/v1/inventory",
        params={"limit": 101},
        headers={"x-correlation-id": correlation_id},
    )
    limit_body = _assert_error_envelope(
        limit_response,
        status_code=422,
        error_code="VALIDATION_ERROR",
        correlation_id=correlation_id,
    )
    details = limit_body["details"]
    assert isinstance(details, dict)
    assert any(error["loc"][-1] == "limit" for error in details["errors"])

    status_response = await client.get(
        "/api/v1/orders",
        params={"status": "TELEPORTED"},
        headers={"x-correlation-id": correlation_id},
    )
    _assert_error_envelope(
        status_response,
        status_code=422,
        error_code="VALIDATION_ERROR",
        correlation_id=correlation_id,
    )

    incident_response = await client.get(
        "/api/v1/incidents",
        params={"limit": 0},
        headers={"x-correlation-id": correlation_id},
    )
    _assert_error_envelope(
        incident_response,
        status_code=422,
        error_code="VALIDATION_ERROR",
        correlation_id=correlation_id,
    )


async def test_unknown_resources_return_404_envelopes(client: AsyncClient) -> None:
    for path in (
        f"/api/v1/orders/{uuid4()}",
        f"/api/v1/incidents/{uuid4()}",
        f"/api/v1/dlq/{uuid4()}",
    ):
        correlation_id = f"corr-{path.rsplit('/', 1)[0].strip('/').replace('/', '-')}"
        response = await client.get(path, headers={"x-correlation-id": correlation_id})
        _assert_error_envelope(
            response,
            status_code=404,
            error_code="NOT_FOUND",
            correlation_id=correlation_id,
        )


async def test_malformed_path_uuids_return_422_envelopes(client: AsyncClient) -> None:
    correlation_id = "corr-malformed-uuid"
    for path in (
        "/api/v1/orders/not-a-uuid",
        "/api/v1/incidents/not-a-uuid",
        "/api/v1/dlq/not-a-uuid",
    ):
        response = await client.get(path, headers={"x-correlation-id": correlation_id})
        _assert_error_envelope(
            response,
            status_code=422,
            error_code="VALIDATION_ERROR",
            correlation_id=correlation_id,
        )


async def test_invalid_order_payloads_return_422_envelopes(client: AsyncClient) -> None:
    correlation_id = "corr-order-validation"
    base_payload = {
        "customer_name": "API Validation",
        "ship_to_city": "Chennai",
        "priority": "STANDARD",
        "sla_due_at": (datetime.now(UTC) + timedelta(hours=4)).isoformat(),
        "items": [{"sku_code": SKU_CODE, "ordered_qty": 1}],
    }

    unknown_sku = {
        **base_payload,
        "items": [{"sku_code": "SKU-DOES-NOT-EXIST", "ordered_qty": 1}],
    }
    response = await client.post(
        "/api/v1/orders",
        json=unknown_sku,
        headers={"x-correlation-id": correlation_id},
    )
    body = _assert_error_envelope(
        response,
        status_code=422,
        error_code="VALIDATION_ERROR",
        correlation_id=correlation_id,
    )
    details = body["details"]
    assert isinstance(details, dict)
    assert details["sku_codes"] == ["SKU-DOES-NOT-EXIST"]

    naive_sla = {**base_payload, "sla_due_at": "2026-12-31T12:00:00"}
    response = await client.post(
        "/api/v1/orders",
        json=naive_sla,
        headers={"x-correlation-id": correlation_id},
    )
    _assert_error_envelope(
        response,
        status_code=422,
        error_code="VALIDATION_ERROR",
        correlation_id=correlation_id,
    )


async def test_read_endpoints_do_not_mutate_operational_tables(client: AsyncClient) -> None:
    async def row_counts() -> tuple[int, ...]:
        async with readonly_session_factory() as session:
            counts = [
                (await session.execute(select(func.count()).select_from(model))).scalar_one()
                for model in (
                    Inventory,
                    InventoryLedger,
                    Order,
                    OrderItem,
                    Incident,
                    IncidentLog,
                    IntegrationDlq,
                )
            ]
        return tuple(int(count) for count in counts)

    before = await row_counts()
    for path in (
        "/api/v1/warehouses",
        "/api/v1/inventory",
        "/api/v1/orders",
        "/api/v1/incidents",
        "/api/v1/dashboard/summary",
        "/api/v1/dlq",
    ):
        response = await client.get(path)
        assert response.status_code == 200, (path, response.text)
    after = await row_counts()

    assert after == before


async def test_order_creation_allocates_stock_and_cancel_releases_it(
    client: AsyncClient,
) -> None:
    snapshot = await _inventory_snapshot()
    order_id: UUID | None = None
    order_number: str | None = None
    correlation_id = "corr-order-lifecycle"

    try:
        created = await client.post(
            "/api/v1/orders",
            json={
                "customer_name": "Lifecycle Test",
                "ship_to_city": "Chennai",
                "priority": "HIGH",
                "sla_due_at": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                "items": [{"sku_code": SKU_CODE, "ordered_qty": 2}],
            },
            headers={"x-correlation-id": correlation_id},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        order_id = UUID(body["id"])
        order_number = body["order_number"]
        assert body["status"] == "ALLOCATED"
        assert body["assigned_warehouse_id"] is not None
        assert body["items"][0]["sku_code"] == SKU_CODE
        assert body["items"][0]["ordered_qty"] == 2
        assert body["items"][0]["allocated_qty"] == 2

        allocated = await _inventory_snapshot()
        assert allocated.on_hand_qty == snapshot.on_hand_qty
        assert allocated.allocated_qty == snapshot.allocated_qty + 2
        assert allocated.version == snapshot.version + 1

        ledger = await _ledger_rows(order_number)
        assert len(ledger) == 1
        assert ledger[0].reason_code == "ORDER_ALLOC"
        assert ledger[0].delta_on_hand == 0
        assert ledger[0].delta_allocated == 2

        cancelled = await client.patch(
            f"/api/v1/orders/{order_id}/status",
            json={"status": "CANCELLED"},
            headers={"x-correlation-id": correlation_id},
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "CANCELLED"
        assert cancelled.json()["items"][0]["allocated_qty"] == 0

        released = await _inventory_snapshot()
        assert released.on_hand_qty == snapshot.on_hand_qty
        assert released.allocated_qty == snapshot.allocated_qty
        assert released.version == snapshot.version + 2

        ledger = await _ledger_rows(order_number)
        assert [(row.reason_code, row.delta_allocated) for row in ledger] == [
            ("ORDER_ALLOC", 2),
            ("ORDER_CANCEL", -2),
        ]
    finally:
        await _purge_order(order_id, order_number)
        await _restore_inventory(snapshot)


async def test_order_shipping_reduces_on_hand_and_allocated_stock(
    client: AsyncClient,
) -> None:
    snapshot = await _inventory_snapshot()
    order_id: UUID | None = None
    order_number: str | None = None

    try:
        created = await client.post(
            "/api/v1/orders",
            json={
                "customer_name": "Shipping Test",
                "ship_to_city": "Chennai",
                "priority": "STANDARD",
                "sla_due_at": (datetime.now(UTC) + timedelta(hours=8)).isoformat(),
                "items": [{"sku_code": SKU_CODE, "ordered_qty": 2}],
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        order_id = UUID(body["id"])
        order_number = body["order_number"]
        assert body["status"] == "ALLOCATED"

        shipped = await client.patch(
            f"/api/v1/orders/{order_id}/status",
            json={"status": "SHIPPED"},
        )
        assert shipped.status_code == 200, shipped.text
        assert shipped.json()["status"] == "SHIPPED"
        assert shipped.json()["items"][0]["allocated_qty"] == 2

        after = await _inventory_snapshot()
        assert after.on_hand_qty == snapshot.on_hand_qty - 2
        assert after.allocated_qty == snapshot.allocated_qty
        assert after.version == snapshot.version + 2

        ledger = await _ledger_rows(order_number)
        assert [(row.reason_code, row.delta_on_hand, row.delta_allocated) for row in ledger] == [
            ("ORDER_ALLOC", 0, 2),
            ("ORDER_SHIP", -2, -2),
        ]

        terminal = await client.patch(
            f"/api/v1/orders/{order_id}/status",
            json={"status": "CANCELLED"},
        )
        assert terminal.status_code == 409
        assert terminal.json()["error_code"] == "CONFLICT"
    finally:
        await _purge_order(order_id, order_number)
        await _restore_inventory(snapshot)


async def test_short_stock_backorder_does_not_mutate_inventory(client: AsyncClient) -> None:
    snapshot = await _inventory_snapshot()
    order_id: UUID | None = None
    order_number: str | None = None

    try:
        created = await client.post(
            "/api/v1/orders",
            json={
                "customer_name": "Backorder Test",
                "ship_to_city": "Chennai",
                "priority": "EXPEDITED",
                "sla_due_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
                "items": [{"sku_code": SKU_CODE, "ordered_qty": 10_000}],
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        order_id = UUID(body["id"])
        order_number = body["order_number"]
        assert body["status"] == "BACKORDERED"
        assert body["items"][0]["allocated_qty"] == 0

        after = await _inventory_snapshot()
        assert after.on_hand_qty == snapshot.on_hand_qty
        assert after.allocated_qty == snapshot.allocated_qty
        assert after.version == snapshot.version
        assert await _ledger_rows(order_number) == []
    finally:
        await _purge_order(order_id, order_number)
        await _restore_inventory(snapshot)


async def test_illegal_transition_returns_409_without_mutating_order(
    client: AsyncClient,
) -> None:
    shipped = (await client.get("/api/v1/orders", params={"status": "SHIPPED"})).json()
    assert shipped
    order = shipped[0]
    correlation_id = "corr-illegal-transition"

    response = await client.patch(
        f"/api/v1/orders/{order['id']}/status",
        json={"status": "CANCELLED"},
        headers={"x-correlation-id": correlation_id},
    )
    body = _assert_error_envelope(
        response,
        status_code=409,
        error_code="CONFLICT",
        correlation_id=correlation_id,
    )
    assert body["details"] == {
        "current_status": "SHIPPED",
        "target_status": "CANCELLED",
    }

    unchanged = await client.get(f"/api/v1/orders/{order['id']}")
    assert unchanged.status_code == 200
    assert unchanged.json()["status"] == "SHIPPED"


async def test_unknown_transition_target_returns_404(client: AsyncClient) -> None:
    correlation_id = "corr-missing-order-transition"
    response = await client.patch(
        f"/api/v1/orders/{uuid4()}/status",
        json={"status": "ALLOCATED"},
        headers={"x-correlation-id": correlation_id},
    )
    _assert_error_envelope(
        response,
        status_code=404,
        error_code="NOT_FOUND",
        correlation_id=correlation_id,
    )
