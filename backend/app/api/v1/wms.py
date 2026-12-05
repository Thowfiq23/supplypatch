"""WMS/OMS operational read routes plus order creation and transitions."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status

from app.core.errors import NotFoundError
from app.schemas.common import OrderStatus
from app.schemas.wms import (
    InventoryRead,
    OrderCreate,
    OrderRead,
    OrderStatusUpdate,
    WarehouseRead,
)
from app.services import query_service, wms_service

router = APIRouter(tags=["wms"])


@router.get("/warehouses", response_model=list[WarehouseRead])
async def list_warehouses(
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> list[WarehouseRead]:
    """Return active and inactive warehouse master data."""
    return await query_service.list_warehouses(limit=limit)


@router.get("/inventory", response_model=list[InventoryRead])
async def list_inventory(
    warehouse_code: Annotated[str | None, Query(min_length=1, max_length=20)] = None,
    sku_code: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
    low_stock_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> list[InventoryRead]:
    """Return inventory positions with computed ATP and low-stock flags."""
    return await query_service.list_inventory(
        warehouse_code=warehouse_code,
        sku_code=sku_code,
        low_stock_only=low_stock_only,
        limit=limit,
    )


@router.get("/orders", response_model=list[OrderRead])
async def list_orders(
    status_filter: Annotated[OrderStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> list[OrderRead]:
    """Return orders with line items ordered by SLA urgency."""
    return await query_service.list_orders(status=status_filter, limit=limit)


@router.get("/orders/{order_id}", response_model=OrderRead)
async def get_order(order_id: UUID) -> OrderRead:
    """Return one order with its line items."""
    order = await query_service.get_order(order_id)
    if order is None:
        raise NotFoundError(
            "Order was not found.",
            details={"order_id": str(order_id)},
        )
    return order


@router.post(
    "/orders",
    response_model=OrderRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_order(payload: OrderCreate) -> OrderRead:
    """Create an order and allocate it atomically."""
    return await wms_service.create_order(payload)


@router.patch("/orders/{order_id}/status", response_model=OrderRead)
async def update_order_status(
    order_id: UUID,
    payload: OrderStatusUpdate,
) -> OrderRead:
    """Apply one legal order state transition."""
    return await wms_service.update_order_status(order_id, payload.status)
