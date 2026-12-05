"""Read-only WMS/OMS and support query helpers for the Control Tower.

These helpers use ``readonly_session_factory`` so they share the same
``supplypatch_readonly`` role and statement timeout as the diagnostic SQL
runner. They never mutate data and are intentionally separate from the
write-side WMS service planned for T1.2.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import readonly_session_factory
from app.models import (
    Incident,
    IncidentLog,
    IntegrationDlq,
    Inventory,
    Order,
    OrderItem,
    Sku,
    Warehouse,
)
from app.schemas.common import IncidentStatus, OrderPriority, OrderStatus
from app.schemas.dlq import DlqRead, DlqStatus
from app.schemas.incident import DashboardSummary, IncidentLogRead, IncidentRead
from app.schemas.wms import (
    InventoryRead,
    OrderItemRead,
    OrderRead,
    SkuRead,
    WarehouseRead,
)

__all__ = [
    "dashboard_summary",
    "get_dlq_entry",
    "get_incident",
    "get_order",
    "list_dlq_entries",
    "list_incident_logs",
    "list_incidents",
    "list_inventory",
    "list_orders",
    "list_skus",
    "list_warehouses",
]

_DEFAULT_LIMIT = 100
_MAX_LIMIT = 100


async def list_warehouses(*, limit: int = _DEFAULT_LIMIT) -> list[WarehouseRead]:
    """Return warehouses ordered by code."""
    safe_limit = _validate_limit(limit)
    async with readonly_session_factory() as session:
        rows = (
            (await session.execute(select(Warehouse).order_by(Warehouse.code).limit(safe_limit)))
            .scalars()
            .all()
        )
    return [WarehouseRead.model_validate(row) for row in rows]


async def list_skus(*, limit: int = _DEFAULT_LIMIT) -> list[SkuRead]:
    """Return SKUs ordered by code."""
    safe_limit = _validate_limit(limit)
    async with readonly_session_factory() as session:
        rows = (
            (await session.execute(select(Sku).order_by(Sku.sku_code).limit(safe_limit)))
            .scalars()
            .all()
        )
    return [SkuRead.model_validate(row) for row in rows]


async def list_inventory(
    *,
    warehouse_code: str | None = None,
    sku_code: str | None = None,
    low_stock_only: bool = False,
    limit: int = _DEFAULT_LIMIT,
) -> list[InventoryRead]:
    """Return inventory positions with computed ATP and low-stock flags."""
    safe_limit = _validate_limit(limit)
    low_stock_expression = (
        Inventory.on_hand_qty - Inventory.allocated_qty
    ) < Inventory.reorder_point

    statement = (
        select(Inventory, Warehouse, Sku)
        .join(Warehouse, Warehouse.id == Inventory.warehouse_id)
        .join(Sku, Sku.id == Inventory.sku_id)
        .order_by(Warehouse.code, Sku.sku_code)
        .limit(safe_limit)
    )
    if warehouse_code is not None:
        statement = statement.where(Warehouse.code == warehouse_code)
    if sku_code is not None:
        statement = statement.where(Sku.sku_code == sku_code)
    if low_stock_only:
        statement = statement.where(low_stock_expression)

    async with readonly_session_factory() as session:
        rows = (await session.execute(statement)).all()

    positions: list[InventoryRead] = []
    for inventory, warehouse, sku in rows:
        available_to_promise = inventory.on_hand_qty - inventory.allocated_qty
        positions.append(
            InventoryRead(
                id=inventory.id,
                warehouse_id=inventory.warehouse_id,
                warehouse_code=warehouse.code,
                warehouse_name=warehouse.name,
                warehouse_city=warehouse.city,
                sku_id=sku.id,
                sku_code=sku.sku_code,
                sku_name=sku.name,
                sku_category=sku.category,
                on_hand_qty=inventory.on_hand_qty,
                allocated_qty=inventory.allocated_qty,
                available_to_promise=available_to_promise,
                safety_stock=inventory.safety_stock,
                reorder_point=inventory.reorder_point,
                is_low_stock=available_to_promise < inventory.reorder_point,
                version=inventory.version,
                updated_at=inventory.updated_at,
            )
        )
    return positions


async def list_orders(
    *,
    status: OrderStatus | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> list[OrderRead]:
    """Return orders with line items, ordered by SLA urgency."""
    safe_limit = _validate_limit(limit)
    statement = select(Order).order_by(Order.sla_due_at, Order.order_number).limit(safe_limit)
    if status is not None:
        statement = statement.where(Order.status == status)

    async with readonly_session_factory() as session:
        orders = (await session.execute(statement)).scalars().all()
        items_by_order = await _load_order_items(session, orders)

    return [_to_order_read(order, items_by_order.get(order.id, [])) for order in orders]


async def get_order(order_id: UUID) -> OrderRead | None:
    """Return one order with line items, or None when it does not exist."""
    async with readonly_session_factory() as session:
        order = await session.get(Order, order_id)
        if order is None:
            return None
        items_by_order = await _load_order_items(session, [order])
    return _to_order_read(order, items_by_order.get(order.id, []))


async def list_incidents(
    *,
    status: IncidentStatus | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> list[IncidentRead]:
    """Return incidents ordered by SLA urgency with computed countdowns."""
    safe_limit = _validate_limit(limit)
    statement = (
        select(Incident).order_by(Incident.sla_due_at, Incident.incident_key).limit(safe_limit)
    )
    if status is not None:
        statement = statement.where(Incident.status == status)

    now = datetime.now(UTC)
    async with readonly_session_factory() as session:
        incidents = (await session.execute(statement)).scalars().all()
    return [_to_incident_read(incident, now=now) for incident in incidents]


async def get_incident(incident_id: UUID) -> IncidentRead | None:
    """Return one incident by primary key, or None when it does not exist."""
    async with readonly_session_factory() as session:
        incident = await session.get(Incident, incident_id)
    if incident is None:
        return None
    return _to_incident_read(incident)


async def list_incident_logs(
    incident_id: UUID,
    *,
    limit: int = 25,
) -> list[IncidentLogRead]:
    """Return the most recent correlated log rows for one incident."""
    safe_limit = _validate_limit(limit)
    statement = (
        select(IncidentLog)
        .where(IncidentLog.incident_id == incident_id)
        .order_by(IncidentLog.created_at.desc(), IncidentLog.id.desc())
        .limit(safe_limit)
    )
    async with readonly_session_factory() as session:
        rows = (await session.execute(statement)).scalars().all()
    return [IncidentLogRead.model_validate(row) for row in rows]


async def dashboard_summary() -> DashboardSummary:
    """Compute Control Tower KPI counts from indexed support tables."""
    now = datetime.now(UTC)
    sla_cutoff = now + timedelta(minutes=30)
    low_stock_expression = (
        Inventory.on_hand_qty - Inventory.allocated_qty
    ) < Inventory.reorder_point

    async with readonly_session_factory() as session:
        severity_rows = (
            await session.execute(
                select(Incident.severity, func.count(Incident.id))
                .where(Incident.status != "RESOLVED")
                .group_by(Incident.severity)
            )
        ).all()
        sla_breaching_soon = (
            await session.execute(
                select(func.count(Incident.id)).where(
                    Incident.status != "RESOLVED",
                    Incident.sla_due_at <= sla_cutoff,
                )
            )
        ).scalar_one()
        low_atp_skus = (
            await session.execute(
                select(func.count(Inventory.sku_id.distinct())).where(low_stock_expression)
            )
        ).scalar_one()
        dlq_failed = (
            await session.execute(
                select(func.count(IntegrationDlq.id)).where(IntegrationDlq.status == "FAILED")
            )
        ).scalar_one()

    severity_counts = {str(severity): int(count) for severity, count in severity_rows}
    open_p1 = severity_counts.get("P1", 0)
    open_p2 = severity_counts.get("P2", 0)
    open_p3 = severity_counts.get("P3", 0)
    return DashboardSummary(
        generated_at=now,
        open_p1=open_p1,
        open_p2=open_p2,
        open_p3=open_p3,
        total_open=open_p1 + open_p2 + open_p3,
        sla_breaching_soon=int(sla_breaching_soon),
        low_atp_skus=int(low_atp_skus),
        dlq_failed=int(dlq_failed),
    )


async def list_dlq_entries(
    *,
    status: DlqStatus | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> list[DlqRead]:
    """Return DLQ entries newest-first, optionally filtered by status."""
    safe_limit = _validate_limit(limit)
    statement = (
        select(IntegrationDlq)
        .order_by(IntegrationDlq.created_at.desc(), IntegrationDlq.id)
        .limit(safe_limit)
    )
    if status is not None:
        statement = statement.where(IntegrationDlq.status == status)

    async with readonly_session_factory() as session:
        rows = (await session.execute(statement)).scalars().all()
    return [DlqRead.model_validate(row) for row in rows]


async def get_dlq_entry(dlq_id: UUID) -> DlqRead | None:
    """Return one DLQ entry by primary key, or None when it does not exist."""
    async with readonly_session_factory() as session:
        entry = await session.get(IntegrationDlq, dlq_id)
    if entry is None:
        return None
    return DlqRead.model_validate(entry)


async def _load_order_items(
    session: AsyncSession,
    orders: Sequence[Order],
) -> dict[UUID, list[OrderItemRead]]:
    """Load line items for the given orders in one query (avoids N+1)."""
    items_by_order: dict[UUID, list[OrderItemRead]] = {order.id: [] for order in orders}
    order_ids = list(items_by_order)
    if not order_ids:
        return items_by_order

    statement = (
        select(OrderItem, Sku)
        .join(Sku, Sku.id == OrderItem.sku_id)
        .where(OrderItem.order_id.in_(order_ids))
        .order_by(OrderItem.order_id, Sku.sku_code)
    )
    rows = (await session.execute(statement)).all()
    for item, sku in rows:
        items_by_order[item.order_id].append(
            OrderItemRead(
                id=item.id,
                sku_id=item.sku_id,
                sku_code=sku.sku_code,
                sku_name=sku.name,
                ordered_qty=item.ordered_qty,
                allocated_qty=item.allocated_qty,
            )
        )
    return items_by_order


def _to_order_read(order: Order, items: Sequence[OrderItemRead]) -> OrderRead:
    """Map an order ORM row and its loaded line items to the API contract."""
    return OrderRead(
        id=order.id,
        order_number=order.order_number,
        external_order_ref=order.external_order_ref,
        customer_name=order.customer_name,
        ship_to_city=order.ship_to_city,
        assigned_warehouse_id=order.assigned_warehouse_id,
        priority=cast(OrderPriority, order.priority),
        status=cast(OrderStatus, order.status),
        sla_due_at=order.sla_due_at,
        created_at=order.created_at,
        updated_at=order.updated_at,
        items=list(items),
    )


def _to_incident_read(incident: Incident, *, now: datetime | None = None) -> IncidentRead:
    """Attach a computed SLA countdown to an incident ORM row."""
    current = datetime.now(UTC) if now is None else now
    remaining_seconds = int((incident.sla_due_at - current).total_seconds())
    data = IncidentRead.model_validate(incident)
    return data.model_copy(update={"sla_remaining_seconds": remaining_seconds})


def _validate_limit(limit: int) -> int:
    """Clamp query helpers to the same 1..100 diagnostic row budget."""
    if not 1 <= limit <= _MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {_MAX_LIMIT}.")
    return limit
