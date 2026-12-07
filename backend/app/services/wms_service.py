"""Write-side WMS/OMS service: order creation, allocation, and transitions.

Inventory rows are always locked in ``(warehouse_id, sku_id)`` order, and every
stock mutation appends an immutable ``inventory_ledger`` row in the same
transaction. Read endpoints use :mod:`app.services.query_service` and the
read-only engine instead.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import app_session_factory
from app.core.errors import (
    ConflictError,
    NotFoundError,
)
from app.core.errors import (
    ValidationError as AppValidationError,
)
from app.core.logging import get_logger
from app.models import Inventory, InventoryLedger, Order, OrderItem, Sku, Warehouse
from app.schemas.common import OrderPriority, OrderStatus
from app.schemas.wms import OrderCreate, OrderItemRead, OrderRead
from app.services.order_state import assert_transition_allowed, available_to_promise

__all__ = ["create_order", "create_order_in_session", "update_order_status"]

logger = get_logger(__name__)


async def create_order(
    payload: OrderCreate,
    *,
    external_order_ref: str | None = None,
) -> OrderRead:
    """Create an order and attempt allocation in one transaction.

    The order moves ``CREATED -> ALLOCATING`` and then to ``ALLOCATED`` when
    every line can be fulfilled, or ``BACKORDERED`` when any line is short.
    """
    try:
        async with app_session_factory() as session, session.begin():
            result = await create_order_in_session(
                session,
                payload,
                external_order_ref=external_order_ref,
            )
    except IntegrityError as exc:
        raise ConflictError(
            "Order creation conflicted with an existing order.",
            details={"reason": "unique_constraint"},
        ) from exc

    logger.info(
        "order_created",
        order_number=result.order_number,
        status=result.status,
        warehouse_id=(
            str(result.assigned_warehouse_id) if result.assigned_warehouse_id is not None else None
        ),
    )
    return result


async def create_order_in_session(
    session: AsyncSession,
    payload: OrderCreate,
    *,
    external_order_ref: str | None = None,
    now: datetime | None = None,
) -> OrderRead:
    """Create an order inside a caller-owned transaction.

    DLQ replay uses this helper so the order insert, allocation, ledger rows,
    and the DLQ status update commit or roll back together.
    """
    created_at = datetime.now(UTC) if now is None else now
    skus_by_code = await _load_skus_by_code(
        session,
        [item.sku_code for item in payload.items],
    )
    missing_codes = sorted({item.sku_code for item in payload.items} - set(skus_by_code))
    if missing_codes:
        raise AppValidationError(
            "One or more SKU codes do not exist.",
            details={"sku_codes": missing_codes},
        )

    warehouse = await _select_warehouse(
        session,
        ship_to_city=payload.ship_to_city,
        skus_by_code=skus_by_code,
    )
    order = Order(
        order_number=await _next_order_number(session, created_at),
        external_order_ref=external_order_ref,
        customer_name=payload.customer_name,
        ship_to_city=payload.ship_to_city,
        assigned_warehouse_id=warehouse.id,
        priority=payload.priority,
        status="CREATED",
        sla_due_at=payload.sla_due_at,
        created_at=created_at,
        updated_at=created_at,
    )
    session.add(order)
    await session.flush()

    skus_by_id = {sku.id: sku for sku in skus_by_code.values()}
    items = [
        OrderItem(
            order_id=order.id,
            sku_id=skus_by_code[item.sku_code].id,
            ordered_qty=item.ordered_qty,
            allocated_qty=0,
        )
        for item in payload.items
    ]
    session.add_all(items)
    await session.flush()

    assert_transition_allowed("CREATED", "ALLOCATING")
    order.status = "ALLOCATING"
    await session.flush()

    allocated = await _attempt_allocation(session, order, items, created_at)
    target_status: OrderStatus = "ALLOCATED" if allocated else "BACKORDERED"
    assert_transition_allowed("ALLOCATING", target_status)
    order.status = target_status
    order.updated_at = created_at
    await session.flush()

    return _to_order_read(order, items, skus_by_id)


async def update_order_status(order_id: UUID, target_status: OrderStatus) -> OrderRead:
    """Apply one legal order transition and any required stock mutation.

    ``ALLOCATING`` requests re-run allocation and settle at ``ALLOCATED`` or
    ``BACKORDERED``. Cancelling an allocated order releases ATP; shipping an
    allocated order reduces both on-hand and allocated quantities.
    """
    now = datetime.now(UTC)
    result: OrderRead | None = None

    async with app_session_factory() as session, session.begin():
        order = (
            await session.execute(select(Order).where(Order.id == order_id).with_for_update())
        ).scalar_one_or_none()
        if order is None:
            raise NotFoundError(
                "Order was not found.",
                details={"order_id": str(order_id)},
            )

        current_status = cast(OrderStatus, order.status)
        assert_transition_allowed(current_status, target_status)

        items = (
            (
                await session.execute(
                    select(OrderItem)
                    .where(OrderItem.order_id == order.id)
                    .order_by(OrderItem.sku_id)
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )
        skus_by_id = await _load_skus_by_id(session, [item.sku_id for item in items])

        if target_status == "ALLOCATING":
            order.status = "ALLOCATING"
            await session.flush()
            allocated = await _attempt_allocation(session, order, items, now)
            settled_status: OrderStatus = "ALLOCATED" if allocated else "BACKORDERED"
            assert_transition_allowed("ALLOCATING", settled_status)
            order.status = settled_status
        elif target_status == "ALLOCATED" and current_status == "ALLOCATING":
            allocated = await _attempt_allocation(session, order, items, now)
            if not allocated:
                raise ConflictError(
                    "Order cannot be allocated with the current ATP.",
                    details={"order_id": str(order_id)},
                )
            order.status = "ALLOCATED"
        elif target_status == "CANCELLED":
            await _release_allocations(session, order, items, now)
            order.status = "CANCELLED"
        elif target_status == "SHIPPED":
            await _ship_allocations(session, order, items, now)
            order.status = "SHIPPED"
        else:
            order.status = target_status

        order.updated_at = now
        await session.flush()
        result = _to_order_read(order, items, skus_by_id)

    if result is None:
        raise ConflictError("Order transition did not produce a response.")

    logger.info(
        "order_status_updated",
        order_id=str(order_id),
        status=result.status,
    )
    return result


async def _load_skus_by_code(session: AsyncSession, codes: Sequence[str]) -> dict[str, Sku]:
    """Load SKUs keyed by their external code."""
    rows = (await session.execute(select(Sku).where(Sku.sku_code.in_(codes)))).scalars().all()
    return {sku.sku_code: sku for sku in rows}


async def _load_skus_by_id(session: AsyncSession, sku_ids: Sequence[UUID]) -> dict[UUID, Sku]:
    """Load SKUs keyed by primary key."""
    if not sku_ids:
        return {}
    rows = (await session.execute(select(Sku).where(Sku.id.in_(sku_ids)))).scalars().all()
    return {sku.id: sku for sku in rows}


async def _select_warehouse(
    session: AsyncSession,
    *,
    ship_to_city: str,
    skus_by_code: Mapping[str, Sku],
) -> Warehouse:
    """Prefer the destination-city warehouse, otherwise the highest-ATP hub."""
    warehouses = (
        (
            await session.execute(
                select(Warehouse).where(Warehouse.is_active.is_(True)).order_by(Warehouse.code)
            )
        )
        .scalars()
        .all()
    )
    if not warehouses:
        raise ConflictError("No active warehouse is available for allocation.")

    city_match = next(
        (
            warehouse
            for warehouse in warehouses
            if warehouse.city.casefold() == ship_to_city.casefold()
        ),
        None,
    )
    if city_match is not None:
        return city_match

    sku_ids = [sku.id for sku in skus_by_code.values()]
    atp_rows = (
        await session.execute(
            select(
                Inventory.warehouse_id,
                func.coalesce(
                    func.sum(Inventory.on_hand_qty - Inventory.allocated_qty),
                    0,
                ),
            )
            .where(Inventory.sku_id.in_(sku_ids))
            .group_by(Inventory.warehouse_id)
        )
    ).all()
    atp_by_warehouse = {warehouse_id: int(atp) for warehouse_id, atp in atp_rows}
    return max(warehouses, key=lambda warehouse: atp_by_warehouse.get(warehouse.id, 0))


async def _next_order_number(session: AsyncSession, now: datetime) -> str:
    """Return the next sequential ``ORD-<year>-####`` order number."""
    prefix = f"ORD-{now.year}-"
    latest = (
        await session.execute(
            select(func.max(Order.order_number)).where(Order.order_number.like(f"{prefix}%"))
        )
    ).scalar_one_or_none()

    sequence = 1
    if latest is not None:
        try:
            sequence = int(str(latest).rsplit("-", 1)[1]) + 1
        except (IndexError, ValueError):
            sequence = 1
    return f"{prefix}{sequence:04d}"


async def _lock_inventory(
    session: AsyncSession,
    *,
    warehouse_id: UUID,
    sku_ids: Sequence[UUID],
) -> dict[UUID, Inventory]:
    """Lock inventory rows in deterministic ``(warehouse_id, sku_id)`` order."""
    rows = (
        (
            await session.execute(
                select(Inventory)
                .where(
                    Inventory.warehouse_id == warehouse_id,
                    Inventory.sku_id.in_(sku_ids),
                )
                .order_by(Inventory.warehouse_id, Inventory.sku_id)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    return {row.sku_id: row for row in rows}


async def _attempt_allocation(
    session: AsyncSession,
    order: Order,
    items: Sequence[OrderItem],
    now: datetime,
) -> bool:
    """Allocate every line if ATP allows, otherwise return False without mutating."""
    warehouse_id = order.assigned_warehouse_id
    if warehouse_id is None:
        raise ConflictError("Order has no assigned warehouse.")

    inventory_by_sku = await _lock_inventory(
        session,
        warehouse_id=warehouse_id,
        sku_ids=[item.sku_id for item in items],
    )
    for item in items:
        inventory = inventory_by_sku.get(item.sku_id)
        if inventory is None:
            return False
        if available_to_promise(inventory.on_hand_qty, inventory.allocated_qty) < item.ordered_qty:
            return False

    for item in items:
        inventory = inventory_by_sku[item.sku_id]
        inventory.allocated_qty += item.ordered_qty
        inventory.version += 1
        inventory.updated_at = now
        item.allocated_qty = item.ordered_qty
        session.add(
            InventoryLedger(
                warehouse_id=warehouse_id,
                sku_id=item.sku_id,
                delta_on_hand=0,
                delta_allocated=item.ordered_qty,
                reason_code="ORDER_ALLOC",
                reference_id=order.order_number,
                created_at=now,
            )
        )
    return True


async def _release_allocations(
    session: AsyncSession,
    order: Order,
    items: Sequence[OrderItem],
    now: datetime,
) -> None:
    """Release ATP for every allocated line and append ``ORDER_CANCEL`` ledger rows."""
    warehouse_id = order.assigned_warehouse_id
    allocated_items = [item for item in items if item.allocated_qty > 0]
    if not allocated_items:
        return
    if warehouse_id is None:
        raise ConflictError("Allocated order has no assigned warehouse.")

    inventory_by_sku = await _lock_inventory(
        session,
        warehouse_id=warehouse_id,
        sku_ids=[item.sku_id for item in allocated_items],
    )
    for item in allocated_items:
        inventory = inventory_by_sku.get(item.sku_id)
        if inventory is None or inventory.allocated_qty < item.allocated_qty:
            raise ConflictError(
                "Inventory allocation is inconsistent for this order.",
                details={"sku_id": str(item.sku_id)},
            )
        inventory.allocated_qty -= item.allocated_qty
        inventory.version += 1
        inventory.updated_at = now
        session.add(
            InventoryLedger(
                warehouse_id=warehouse_id,
                sku_id=item.sku_id,
                delta_on_hand=0,
                delta_allocated=-item.allocated_qty,
                reason_code="ORDER_CANCEL",
                reference_id=order.order_number,
                created_at=now,
            )
        )
        item.allocated_qty = 0


async def _ship_allocations(
    session: AsyncSession,
    order: Order,
    items: Sequence[OrderItem],
    now: datetime,
) -> None:
    """Reduce on-hand and allocated stock for a shipped order."""
    warehouse_id = order.assigned_warehouse_id
    allocated_items = [item for item in items if item.allocated_qty > 0]
    if not allocated_items:
        return
    if warehouse_id is None:
        raise ConflictError("Allocated order has no assigned warehouse.")

    inventory_by_sku = await _lock_inventory(
        session,
        warehouse_id=warehouse_id,
        sku_ids=[item.sku_id for item in allocated_items],
    )
    for item in allocated_items:
        inventory = inventory_by_sku.get(item.sku_id)
        if (
            inventory is None
            or inventory.on_hand_qty < item.allocated_qty
            or inventory.allocated_qty < item.allocated_qty
        ):
            raise ConflictError(
                "Inventory allocation is inconsistent for this order.",
                details={"sku_id": str(item.sku_id)},
            )
        inventory.on_hand_qty -= item.allocated_qty
        inventory.allocated_qty -= item.allocated_qty
        inventory.version += 1
        inventory.updated_at = now
        session.add(
            InventoryLedger(
                warehouse_id=warehouse_id,
                sku_id=item.sku_id,
                delta_on_hand=-item.allocated_qty,
                delta_allocated=-item.allocated_qty,
                reason_code="ORDER_SHIP",
                reference_id=order.order_number,
                created_at=now,
            )
        )


def _to_order_read(
    order: Order,
    items: Sequence[OrderItem],
    skus_by_id: Mapping[UUID, Sku],
) -> OrderRead:
    """Map an order aggregate to its API contract."""
    item_reads = [
        OrderItemRead(
            id=item.id,
            sku_id=item.sku_id,
            sku_code=skus_by_id[item.sku_id].sku_code,
            sku_name=skus_by_id[item.sku_id].name,
            ordered_qty=item.ordered_qty,
            allocated_qty=item.allocated_qty,
        )
        for item in sorted(items, key=lambda item: skus_by_id[item.sku_id].sku_code)
    ]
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
        items=item_reads,
    )
