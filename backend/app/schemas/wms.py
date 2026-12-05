"""Pydantic request/response/domain contracts for WMS and OMS operations."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.common import OrderPriority, OrderStatus

__all__ = [
    "InventoryRead",
    "OrderCreate",
    "OrderItemCreate",
    "OrderItemRead",
    "OrderRead",
    "OrderStatusUpdate",
    "SkuRead",
    "WarehouseRead",
]


class WarehouseRead(BaseModel):
    """Warehouse row returned by read-only operational queries."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    code: str
    name: str
    city: str
    region: str
    is_active: bool
    created_at: datetime


class SkuRead(BaseModel):
    """SKU row returned by read-only operational queries."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    sku_code: str
    name: str
    category: str
    unit_price: Decimal
    created_at: datetime


class InventoryRead(BaseModel):
    """Inventory position with computed ATP and low-stock indicator."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    warehouse_id: UUID
    warehouse_code: str
    warehouse_name: str
    warehouse_city: str
    sku_id: UUID
    sku_code: str
    sku_name: str
    sku_category: str
    on_hand_qty: int = Field(ge=0)
    allocated_qty: int = Field(ge=0)
    available_to_promise: int
    safety_stock: int = Field(ge=0)
    reorder_point: int = Field(ge=0)
    is_low_stock: bool
    version: int = Field(ge=1)
    updated_at: datetime


class OrderItemRead(BaseModel):
    """Order line item enriched with SKU identity."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    sku_id: UUID
    sku_code: str
    sku_name: str
    ordered_qty: int = Field(gt=0)
    allocated_qty: int = Field(ge=0)


class OrderRead(BaseModel):
    """Order with its line items and current state-machine status."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    order_number: str
    external_order_ref: str | None
    customer_name: str
    ship_to_city: str
    assigned_warehouse_id: UUID | None
    priority: OrderPriority
    status: OrderStatus
    sla_due_at: datetime
    created_at: datetime
    updated_at: datetime
    items: list[OrderItemRead] = Field(default_factory=list)


class OrderItemCreate(BaseModel):
    """Request line for a new order."""

    model_config = ConfigDict(extra="forbid")

    sku_code: str = Field(min_length=1, max_length=32)
    ordered_qty: int = Field(gt=0)


class OrderCreate(BaseModel):
    """Validated order-creation request; allocation is handled by the service layer."""

    model_config = ConfigDict(extra="forbid")

    customer_name: str = Field(min_length=1, max_length=120)
    ship_to_city: str = Field(min_length=1, max_length=80)
    priority: OrderPriority = "STANDARD"
    sla_due_at: datetime
    items: list[OrderItemCreate] = Field(min_length=1)

    @field_validator("sla_due_at")
    @classmethod
    def _require_aware_sla(cls, value: datetime) -> datetime:
        """Reject naive datetimes and normalize all SLA timestamps to UTC."""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("sla_due_at must be timezone-aware.")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _require_unique_skus(self) -> Self:
        """Reject duplicate SKU lines instead of relying on a late DB constraint."""
        sku_codes = [item.sku_code for item in self.items]
        if len(sku_codes) != len(set(sku_codes)):
            raise ValueError("items must not contain duplicate sku_code entries.")
        return self


class OrderStatusUpdate(BaseModel):
    """Requested state-machine transition for one order."""

    model_config = ConfigDict(extra="forbid")

    status: OrderStatus
