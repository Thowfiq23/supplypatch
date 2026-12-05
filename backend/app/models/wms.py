from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

__all__ = [
    "IntegrationDlq",
    "Inventory",
    "InventoryLedger",
    "Order",
    "OrderItem",
    "Sku",
    "Warehouse",
]


class Warehouse(Base):
    """Physical fulfilment or distribution warehouse."""

    __tablename__ = "warehouses"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    code: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    region: Mapped[str] = mapped_column(String(40), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("TRUE"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class Sku(Base):
    """Sellable stock-keeping unit."""

    __tablename__ = "skus"
    __table_args__ = (CheckConstraint("unit_price >= 0"),)

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    sku_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    category: Mapped[str] = mapped_column(String(60), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class Inventory(Base):
    """Per-warehouse stock position (ATP = on_hand_qty - allocated_qty)."""

    __tablename__ = "inventory"
    __table_args__ = (
        UniqueConstraint("warehouse_id", "sku_id", name="uq_inventory_wh_sku"),
        CheckConstraint("on_hand_qty >= 0"),
        CheckConstraint("allocated_qty >= 0"),
        CheckConstraint("safety_stock >= 0"),
        CheckConstraint("reorder_point >= 0"),
        Index("idx_inventory_wh_sku", "warehouse_id", "sku_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("warehouses.id", ondelete="RESTRICT"),
        nullable=False,
    )
    sku_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("skus.id", ondelete="RESTRICT"),
        nullable=False,
    )
    on_hand_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    allocated_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    safety_stock: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("10"),
    )
    reorder_point: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("25"),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class InventoryLedger(Base):
    """Append-only audit trail of stock movements."""

    __tablename__ = "inventory_ledger"
    __table_args__ = (
        Index(
            "idx_ledger_wh_sku_created",
            "warehouse_id",
            "sku_id",
            desc("created_at"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("warehouses.id", ondelete="RESTRICT"),
        nullable=False,
    )
    sku_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("skus.id", ondelete="RESTRICT"),
        nullable=False,
    )
    delta_on_hand: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    delta_allocated: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    reason_code: Mapped[str] = mapped_column(String(50), nullable=False)
    reference_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class Order(Base):
    """Customer order flowing through the OMS allocator."""

    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("priority IN ('EXPEDITED', 'HIGH', 'STANDARD')"),
        CheckConstraint(
            "status IN ('CREATED', 'ALLOCATING', 'ALLOCATED', "
            "'BACKORDERED', 'SHIPPED', 'FAILED', 'CANCELLED')"
        ),
        Index("idx_orders_status_sla", "status", "sla_due_at"),
        Index("idx_orders_warehouse_status", "assigned_warehouse_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    order_number: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    external_order_ref: Mapped[str | None] = mapped_column(String(80), unique=True)
    customer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    ship_to_city: Mapped[str] = mapped_column(String(80), nullable=False)
    assigned_warehouse_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("warehouses.id", ondelete="RESTRICT"),
    )
    priority: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text("'STANDARD'"),
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=text("'CREATED'"),
    )
    sla_due_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class OrderItem(Base):
    """Line item belonging to a customer order."""

    __tablename__ = "order_items"
    __table_args__ = (
        UniqueConstraint("order_id", "sku_id", name="uq_order_item_sku"),
        CheckConstraint("ordered_qty > 0"),
        CheckConstraint("allocated_qty >= 0"),
        Index("idx_order_items_order_id", "order_id"),
        Index("idx_order_items_sku_id", "sku_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    sku_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("skus.id", ondelete="RESTRICT"),
        nullable=False,
    )
    ordered_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    allocated_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )


class IntegrationDlq(Base):
    """Dead-letter queue for failed partner / ERP integration payloads."""

    __tablename__ = "integration_dlq"
    __table_args__ = (
        CheckConstraint("status IN ('FAILED', 'REPLAYED', 'DISCARDED')"),
        Index("idx_dlq_status_created", "status", desc("created_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    source_system: Mapped[str] = mapped_column(String(60), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    patched_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str] = mapped_column(String(64), nullable=False)
    validation_errors: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=text("'FAILED'"),
    )
    replayed_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )
    replayed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
