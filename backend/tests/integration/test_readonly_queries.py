"""Integration coverage for the read-only executor and query helpers."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.core.config import settings
from app.safety.readonly import execute_readonly_query, execute_readonly_request
from app.safety.sql_guard import SqlGuardViolationError
from app.schemas.sql import ReadOnlyQueryRequest
from app.services.query_service import (
    dashboard_summary,
    get_incident,
    list_incident_logs,
    list_incidents,
    list_inventory,
    list_orders,
    list_skus,
    list_warehouses,
)

pytestmark = pytest.mark.integration


async def test_readonly_executor_uses_readonly_role() -> None:
    result = await execute_readonly_query(
        "SELECT current_user AS role, current_setting('transaction_read_only') AS read_only LIMIT 1"
    )

    assert result.row_count == 1
    assert result.rows[0]["role"] == settings.db_readonly_user
    assert result.rows[0]["read_only"] == "on"


async def test_readonly_executor_supports_ctes_and_bound_parameters() -> None:
    result = await execute_readonly_query(
        "WITH sample AS (SELECT CAST(:value AS integer) AS value) SELECT value FROM sample LIMIT 1",
        {"value": 42},
    )

    assert result.columns == ["value"]
    assert result.rows == [{"value": 42}]
    assert result.duration_ms >= 0


async def test_readonly_request_wrapper_validates_and_executes() -> None:
    result = await execute_readonly_request(ReadOnlyQueryRequest(sql="SELECT 1 AS one LIMIT 1"))

    assert result.rows == [{"one": 1}]


async def test_readonly_executor_rejects_writes_before_opening_a_session() -> None:
    with pytest.raises(SqlGuardViolationError, match="Only SELECT"):
        await execute_readonly_query("UPDATE orders SET status = 'CANCELLED'")

    with pytest.raises(SqlGuardViolationError, match="pg_sleep"):
        await execute_readonly_query("SELECT pg_sleep(60) LIMIT 1")


async def test_readonly_executor_honours_the_row_budget() -> None:
    with pytest.raises(SqlGuardViolationError, match="LIMIT"):
        await execute_readonly_query("SELECT 1 LIMIT 10", max_rows=5)


async def test_wms_query_helpers_return_seeded_data() -> None:
    warehouses = await list_warehouses()
    assert len(warehouses) == 3
    assert {warehouse.code for warehouse in warehouses} == {
        "WH-BLR-01",
        "WH-CHN-01",
        "WH-MUM-01",
    }

    skus = await list_skus()
    assert len(skus) == 10
    assert {sku.sku_code for sku in skus} == {f"SKU-{number}" for number in range(1001, 1011)}

    inventory = await list_inventory()
    assert len(inventory) == 30
    assert all(
        position.available_to_promise == position.on_hand_qty - position.allocated_qty
        for position in inventory
    )
    assert all(
        position.is_low_stock == (position.available_to_promise < position.reorder_point)
        for position in inventory
    )

    filtered = await list_inventory(warehouse_code="WH-CHN-01", sku_code="SKU-1001")
    assert len(filtered) == 1
    assert filtered[0].warehouse_code == "WH-CHN-01"
    assert filtered[0].sku_code == "SKU-1001"

    low_stock = await list_inventory(low_stock_only=True)
    assert all(position.is_low_stock for position in low_stock)


async def test_order_query_helpers_include_line_items() -> None:
    orders = await list_orders()
    assert len(orders) == 12
    assert all(order.items for order in orders)

    allocated = await list_orders(status="ALLOCATED")
    assert allocated
    assert all(order.status == "ALLOCATED" for order in allocated)

    with pytest.raises(ValueError, match="limit"):
        await list_orders(limit=101)


async def test_support_query_helpers_and_dashboard_summary() -> None:
    incidents = await list_incidents()
    assert len(incidents) == 5
    assert all(incident.sla_remaining_seconds is not None for incident in incidents)

    incident = await get_incident(incidents[0].id)
    assert incident is not None
    assert incident.id == incidents[0].id
    assert await get_incident(uuid4()) is None

    logs = await list_incident_logs(incidents[0].id)
    assert logs
    assert all(log.incident_id == incidents[0].id for log in logs)

    summary = await dashboard_summary()
    assert summary.total_open == 5
    assert summary.open_p1 + summary.open_p2 + summary.open_p3 == summary.total_open
    assert summary.dlq_failed == 3
    assert summary.low_atp_skus >= 0
    assert summary.sla_breaching_soon >= 0
