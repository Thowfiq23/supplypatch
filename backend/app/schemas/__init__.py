"""Canonical Pydantic v2 contracts for SupplyPatch."""

from __future__ import annotations

from app.schemas.common import (
    ActionType,
    IncidentStatus,
    JsonScalar,
    JsonValue,
    LogLevel,
    OrderPriority,
    OrderStatus,
    Severity,
)
from app.schemas.incident import DashboardSummary, IncidentLogRead, IncidentRead
from app.schemas.sql import ReadOnlyQueryRequest, ReadOnlyQueryResult
from app.schemas.triage import BlastRadius, ProposedRemediation, TriagePlanOutput
from app.schemas.wms import (
    InventoryRead,
    OrderCreate,
    OrderItemCreate,
    OrderItemRead,
    OrderRead,
    SkuRead,
    WarehouseRead,
)

__all__ = [
    "ActionType",
    "BlastRadius",
    "DashboardSummary",
    "IncidentLogRead",
    "IncidentRead",
    "IncidentStatus",
    "InventoryRead",
    "JsonScalar",
    "JsonValue",
    "LogLevel",
    "OrderCreate",
    "OrderItemCreate",
    "OrderItemRead",
    "OrderPriority",
    "OrderRead",
    "OrderStatus",
    "ProposedRemediation",
    "ReadOnlyQueryRequest",
    "ReadOnlyQueryResult",
    "Severity",
    "SkuRead",
    "TriagePlanOutput",
    "WarehouseRead",
]
