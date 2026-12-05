"""Idempotent baseline seed for the SupplyPatch WMS/OMS sandbox.

Run from the ``backend`` directory::

    python -m app.scripts.seed_db

The script is safe to execute repeatedly: every entity is keyed on a natural
identifier and upserted (or inserted only when missing). It seeds:

* 3 warehouses, 10 SKUs and 30 inventory positions
* 12 orders across ``CREATED`` / ``ALLOCATED`` / ``SHIPPED`` with line items
  and matching inventory-ledger entries (zero initial ATP drift)
* 5 baseline incidents with correlated structured log rows
* 3 malformed partner EDI payloads in the dead-letter queue
* 5 SOP runbooks loaded from ``runbooks/*.md``
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import app_session_factory, dispose_engines
from app.core.logging import configure_logging, get_logger
from app.models import (
    Incident,
    IncidentLog,
    IntegrationDlq,
    Inventory,
    InventoryLedger,
    Order,
    OrderItem,
    Sku,
    SopRunbook,
    Warehouse,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RUNBOOKS_DIR = _REPO_ROOT / "runbooks"
_BASELINE_NOW = datetime.now(UTC).replace(microsecond=0)

_SAFETY_STOCK = 15
_REORDER_POINT = 30

_WAREHOUSES: tuple[dict[str, Any], ...] = (
    {
        "code": "WH-CHN-01",
        "name": "Chennai Fulfillment Hub",
        "city": "Chennai",
        "region": "SOUTH",
    },
    {
        "code": "WH-BLR-01",
        "name": "Bengaluru Distribution Center",
        "city": "Bengaluru",
        "region": "SOUTH",
    },
    {
        "code": "WH-MUM-01",
        "name": "Mumbai Regional Depot",
        "city": "Mumbai",
        "region": "WEST",
    },
)

_SKUS: tuple[dict[str, Any], ...] = (
    {
        "sku_code": "SKU-1001",
        "name": "AeroRun Running Shoe - Men",
        "category": "Footwear",
        "unit_price": Decimal("3499.00"),
    },
    {
        "sku_code": "SKU-1002",
        "name": "TrailBlaze Runner - Women",
        "category": "Footwear",
        "unit_price": Decimal("4299.00"),
    },
    {
        "sku_code": "SKU-1003",
        "name": "Everyday Cotton Crew T-Shirt",
        "category": "Apparel",
        "unit_price": Decimal("799.00"),
    },
    {
        "sku_code": "SKU-1004",
        "name": "MerinoTherm Base Layer",
        "category": "Apparel",
        "unit_price": Decimal("1899.00"),
    },
    {
        "sku_code": "SKU-1005",
        "name": "VoltEdge 65W USB-C Charger",
        "category": "Electronics Accessories",
        "unit_price": Decimal("2499.00"),
    },
    {
        "sku_code": "SKU-1006",
        "name": "PulseBuds Wireless Earbuds",
        "category": "Electronics Accessories",
        "unit_price": Decimal("3999.00"),
    },
    {
        "sku_code": "SKU-1007",
        "name": "FreshKeep Insulated Cold-Chain Kit 2L",
        "category": "Cold-Chain Kits",
        "unit_price": Decimal("1599.00"),
    },
    {
        "sku_code": "SKU-1008",
        "name": "BioGuard Vaccine Cold Box 8L",
        "category": "Cold-Chain Kits",
        "unit_price": Decimal("5499.00"),
    },
    {
        "sku_code": "SKU-1009",
        "name": "StormShell All-Weather Jacket",
        "category": "Apparel",
        "unit_price": Decimal("3299.00"),
    },
    {
        "sku_code": "SKU-1010",
        "name": "GridMax 20000mAh Power Bank",
        "category": "Electronics Accessories",
        "unit_price": Decimal("2799.00"),
    },
)

# Gross on-hand before baseline shipments are deducted. Values are high enough
# that every allocation remains comfortably above safety stock.
_BASE_ON_HAND: dict[str, dict[str, int]] = {
    "WH-CHN-01": {
        "SKU-1001": 120,
        "SKU-1002": 90,
        "SKU-1003": 110,
        "SKU-1004": 70,
        "SKU-1005": 130,
        "SKU-1006": 85,
        "SKU-1007": 95,
        "SKU-1008": 60,
        "SKU-1009": 75,
        "SKU-1010": 80,
    },
    "WH-BLR-01": {
        "SKU-1001": 80,
        "SKU-1002": 60,
        "SKU-1003": 95,
        "SKU-1004": 65,
        "SKU-1005": 100,
        "SKU-1006": 70,
        "SKU-1007": 85,
        "SKU-1008": 50,
        "SKU-1009": 60,
        "SKU-1010": 75,
    },
    "WH-MUM-01": {
        "SKU-1001": 70,
        "SKU-1002": 55,
        "SKU-1003": 85,
        "SKU-1004": 50,
        "SKU-1005": 90,
        "SKU-1006": 60,
        "SKU-1007": 70,
        "SKU-1008": 45,
        "SKU-1009": 65,
        "SKU-1010": 60,
    },
}

_ORDERS: tuple[dict[str, Any], ...] = (
    {
        "order_number": "ORD-2026-1001",
        "external_order_ref": "ERP-EXT-2026-1001",
        "customer_name": "Aarav Mehta",
        "ship_to_city": "Chennai",
        "warehouse_code": "WH-CHN-01",
        "priority": "STANDARD",
        "status": "CREATED",
        "created_offset_minutes": -25,
        "sla_offset_minutes": 240,
        "items": (("SKU-1001", 2), ("SKU-1005", 1)),
    },
    {
        "order_number": "ORD-2026-1002",
        "external_order_ref": "ERP-EXT-2026-1002",
        "customer_name": "Diya Sharma",
        "ship_to_city": "Chennai",
        "warehouse_code": "WH-CHN-01",
        "priority": "HIGH",
        "status": "ALLOCATED",
        "created_offset_minutes": -120,
        "sla_offset_minutes": 60,
        "items": (("SKU-1002", 1), ("SKU-1003", 4)),
    },
    {
        "order_number": "ORD-2026-1003",
        "external_order_ref": "ERP-EXT-2026-1003",
        "customer_name": "Rohan Iyer",
        "ship_to_city": "Chennai",
        "warehouse_code": "WH-CHN-01",
        "priority": "EXPEDITED",
        "status": "SHIPPED",
        "created_offset_minutes": -2880,
        "sla_offset_minutes": -1440,
        "items": (("SKU-1001", 3), ("SKU-1007", 2)),
    },
    {
        "order_number": "ORD-2026-1004",
        "external_order_ref": "ERP-EXT-2026-1004",
        "customer_name": "Priya Nair",
        "ship_to_city": "Chennai",
        "warehouse_code": "WH-CHN-01",
        "priority": "STANDARD",
        "status": "CREATED",
        "created_offset_minutes": -15,
        "sla_offset_minutes": 240,
        "items": (("SKU-1006", 1),),
    },
    {
        "order_number": "ORD-2026-1005",
        "external_order_ref": "ERP-EXT-2026-1005",
        "customer_name": "Karthik Rao",
        "ship_to_city": "Chennai",
        "warehouse_code": "WH-CHN-01",
        "priority": "STANDARD",
        "status": "ALLOCATED",
        "created_offset_minutes": -90,
        "sla_offset_minutes": 120,
        "items": (("SKU-1004", 2), ("SKU-1010", 1)),
    },
    {
        "order_number": "ORD-2026-1006",
        "external_order_ref": "ERP-EXT-2026-1006",
        "customer_name": "Ananya Gupta",
        "ship_to_city": "Bengaluru",
        "warehouse_code": "WH-BLR-01",
        "priority": "HIGH",
        "status": "ALLOCATED",
        "created_offset_minutes": -150,
        "sla_offset_minutes": 45,
        "items": (("SKU-1001", 2), ("SKU-1006", 2)),
    },
    {
        "order_number": "ORD-2026-1007",
        "external_order_ref": "ERP-EXT-2026-1007",
        "customer_name": "Vikram Singh",
        "ship_to_city": "Bengaluru",
        "warehouse_code": "WH-BLR-01",
        "priority": "STANDARD",
        "status": "SHIPPED",
        "created_offset_minutes": -4320,
        "sla_offset_minutes": -2880,
        "items": (("SKU-1005", 3),),
    },
    {
        "order_number": "ORD-2026-1008",
        "external_order_ref": "ERP-EXT-2026-1008",
        "customer_name": "Meera Joshi",
        "ship_to_city": "Bengaluru",
        "warehouse_code": "WH-BLR-01",
        "priority": "STANDARD",
        "status": "CREATED",
        "created_offset_minutes": -45,
        "sla_offset_minutes": 180,
        "items": (("SKU-1008", 1),),
    },
    {
        "order_number": "ORD-2026-1009",
        "external_order_ref": "ERP-EXT-2026-1009",
        "customer_name": "Arjun Desai",
        "ship_to_city": "Bengaluru",
        "warehouse_code": "WH-BLR-01",
        "priority": "STANDARD",
        "status": "ALLOCATED",
        "created_offset_minutes": -60,
        "sla_offset_minutes": 150,
        "items": (("SKU-1007", 5),),
    },
    {
        "order_number": "ORD-2026-1010",
        "external_order_ref": "ERP-EXT-2026-1010",
        "customer_name": "Sneha Kulkarni",
        "ship_to_city": "Mumbai",
        "warehouse_code": "WH-MUM-01",
        "priority": "HIGH",
        "status": "SHIPPED",
        "created_offset_minutes": -2160,
        "sla_offset_minutes": -720,
        "items": (("SKU-1009", 2), ("SKU-1010", 2)),
    },
    {
        "order_number": "ORD-2026-1011",
        "external_order_ref": "ERP-EXT-2026-1011",
        "customer_name": "Aditya Patil",
        "ship_to_city": "Mumbai",
        "warehouse_code": "WH-MUM-01",
        "priority": "STANDARD",
        "status": "CREATED",
        "created_offset_minutes": -10,
        "sla_offset_minutes": 300,
        "items": (("SKU-1003", 3),),
    },
    {
        "order_number": "ORD-2026-1012",
        "external_order_ref": "ERP-EXT-2026-1012",
        "customer_name": "Ishita Verma",
        "ship_to_city": "Mumbai",
        "warehouse_code": "WH-MUM-01",
        "priority": "EXPEDITED",
        "status": "ALLOCATED",
        "created_offset_minutes": -70,
        "sla_offset_minutes": 30,
        "items": (("SKU-1008", 1), ("SKU-1009", 1)),
    },
)

_SEED_ORDER_NUMBERS = tuple(order["order_number"] for order in _ORDERS)

_INCIDENTS: tuple[dict[str, Any], ...] = (
    {
        "incident_key": "SP-1001",
        "scenario_code": "INC-01",
        "title": "Inventory allocation lock contention on WH-CHN-01 / SKU-1001",
        "description": (
            "Concurrent order allocations are timing out while a managed session holds "
            "SELECT ... FOR UPDATE on the Chennai hub's SKU-1001 inventory row. Orders "
            "are stuck in ALLOCATING and the pick wave cannot start."
        ),
        "severity": "P1",
        "error_code": "DB_LOCK_TIMEOUT",
        "correlation_id": "corr-sp-1001-lock-contention",
        "sla_offset_minutes": 30,
        "created_offset_minutes": -12,
    },
    {
        "incident_key": "SP-1002",
        "scenario_code": "INC-02",
        "title": "Orphaned allocation and negative ATP drift detected",
        "description": (
            "An order cancellation moved the order to CANCELLED without decrementing "
            "inventory.allocated_qty. Recorded allocation no longer matches open order "
            "items and available-to-promise is negative for the affected position."
        ),
        "severity": "P1",
        "error_code": "ATP_INVARIANT_BREACH",
        "correlation_id": "corr-sp-1002-atp-drift",
        "sla_offset_minutes": 30,
        "created_offset_minutes": -9,
    },
    {
        "incident_key": "SP-1003",
        "scenario_code": "INC-03",
        "title": "Malformed partner EDI payloads routed to dead-letter queue",
        "description": (
            "The partner ERP gateway rejected three order payloads: a non-integer "
            "quantity, an unknown SKU code, and a missing ship-to city. Failed payloads "
            "are parked in integration_dlq for inspection and idempotent replay."
        ),
        "severity": "P2",
        "error_code": "EDI_SCHEMA_VALIDATION_FAILED",
        "correlation_id": "corr-sp-1003-edi-dlq",
        "sla_offset_minutes": 120,
        "created_offset_minutes": -20,
    },
    {
        "incident_key": "SP-1004",
        "scenario_code": "INC-04",
        "title": "Batch dispatch monitor exceeding diagnostic statement timeout",
        "description": (
            "The nightly dispatch monitor is issuing an unindexed wildcard scan over "
            "inventory_ledger and incident_logs. Queries exceed the 3000ms read-only "
            "statement timeout and the batch job stalls without advancing its checkpoint."
        ),
        "severity": "P2",
        "error_code": "QUERY_TIMEOUT_EXCEEDED",
        "correlation_id": "corr-sp-1004-query-timeout",
        "sla_offset_minutes": 120,
        "created_offset_minutes": -18,
    },
    {
        "incident_key": "SP-1005",
        "scenario_code": "INC-05",
        "title": "Primary warehouse stockout risk for expedited Chennai order",
        "description": (
            "An expedited Chennai order has less than 45 minutes of SLA remaining while "
            "WH-CHN-01 on-hand stock is below safety stock. Allocation failed and the "
            "order is at risk of breaching its delivery promise without a warehouse reroute."
        ),
        "severity": "P2",
        "error_code": "STOCKOUT_ALLOCATION_FAILED",
        "correlation_id": "corr-sp-1005-stockout-sla",
        "sla_offset_minutes": 120,
        "created_offset_minutes": -7,
    },
)

_INCIDENT_LOGS: tuple[dict[str, Any], ...] = (
    {
        "incident_key": "SP-1001",
        "service": "wms-allocator",
        "level": "ERROR",
        "event": "lock_timeout.detected",
        "message": "Lock acquisition timed out while allocating ORD-2026-1002",
        "context_json": {
            "warehouse_code": "WH-CHN-01",
            "sku_code": "SKU-1001",
            "lock_timeout_ms": 5000,
            "order_number": "ORD-2026-1002",
        },
    },
    {
        "incident_key": "SP-1001",
        "service": "oms-api",
        "level": "WARNING",
        "event": "order.allocation.stalled",
        "message": "Order allocation worker observed 3 orders stuck in ALLOCATING",
        "context_json": {
            "stuck_order_count": 3,
            "oldest_wait_seconds": 212,
        },
    },
    {
        "incident_key": "SP-1002",
        "service": "inventory-auditor",
        "level": "CRITICAL",
        "event": "atp.invariant.breach",
        "message": "Recorded allocation differs from open order-item allocation",
        "context_json": {
            "warehouse_code": "WH-CHN-01",
            "sku_code": "SKU-1001",
            "recorded_allocated": 9,
            "true_open_allocated": 6,
        },
    },
    {
        "incident_key": "SP-1002",
        "service": "wms-allocator",
        "level": "ERROR",
        "event": "pick_wave.blocked",
        "message": "Pick wave PW-2026-0042 blocked by negative available-to-promise",
        "context_json": {
            "pick_wave": "PW-2026-0042",
            "available_to_promise": -3,
        },
    },
    {
        "incident_key": "SP-1003",
        "service": "edi-gateway",
        "level": "ERROR",
        "event": "edi.schema.validation_failed",
        "message": "Partner payload failed order-ingest schema validation",
        "context_json": {
            "source_system": "PARTNER_ERP",
            "external_order_ref": "ERP-EXT-9001",
            "validation_error_count": 1,
        },
    },
    {
        "incident_key": "SP-1003",
        "service": "edi-gateway",
        "level": "WARNING",
        "event": "dlq.entry.persisted",
        "message": "Malformed payload persisted to integration_dlq for replay",
        "context_json": {
            "status": "FAILED",
            "idempotency_key": "dlq-inc03-qty-string",
        },
    },
    {
        "incident_key": "SP-1004",
        "service": "db-monitor",
        "level": "ERROR",
        "event": "query.statement_timeout",
        "message": "Diagnostic query cancelled after exceeding statement_timeout",
        "context_json": {
            "statement_timeout_ms": 3000,
            "query_fingerprint": "batch-dispatch-wildcard-scan",
        },
    },
    {
        "incident_key": "SP-1004",
        "service": "batch-dispatcher",
        "level": "WARNING",
        "event": "batch.dispatch.stalled",
        "message": "Dispatch monitor checkpoint has not advanced for 2 cycles",
        "context_json": {
            "job_name": "dispatch-monitor",
            "missed_cycles": 2,
        },
    },
    {
        "incident_key": "SP-1005",
        "service": "wms-allocator",
        "level": "ERROR",
        "event": "allocation.stockout",
        "message": "Allocation failed because primary warehouse ATP is below requested quantity",
        "context_json": {
            "warehouse_code": "WH-CHN-01",
            "sku_code": "SKU-1008",
            "requested_qty": 6,
            "available_to_promise": 4,
        },
    },
    {
        "incident_key": "SP-1005",
        "service": "oms-api",
        "level": "WARNING",
        "event": "sla.breach_risk",
        "message": "Expedited order is within 45 minutes of its delivery SLA",
        "context_json": {
            "order_number": "ORD-2026-1012",
            "sla_remaining_minutes": 38,
            "status": "BACKORDERED",
        },
    },
)

_DLQ_ENTRIES: tuple[dict[str, Any], ...] = (
    {
        "source_system": "PARTNER_ERP",
        "idempotency_key": "dlq-inc03-qty-string",
        "raw_payload": {
            "order_number": "ORD-2026-2001",
            "external_order_ref": "ERP-EXT-9001",
            "customer_name": "Nisha Rao",
            "ship_to_city": "Chennai",
            "items": [{"sku_code": "SKU-1001", "quantity": "five"}],
        },
        "patched_payload": None,
        "error_code": "EDI_SCHEMA_VALIDATION_FAILED",
        "validation_errors": [
            {
                "loc": ["items", 0, "quantity"],
                "msg": "Input should be a valid integer",
                "type": "int_parsing",
            }
        ],
        "status": "FAILED",
        "created_offset_minutes": -20,
    },
    {
        "source_system": "PARTNER_ERP",
        "idempotency_key": "dlq-inc03-unknown-sku",
        "raw_payload": {
            "order_number": "ORD-2026-2002",
            "external_order_ref": "ERP-EXT-9002",
            "customer_name": "Farhan Ali",
            "ship_to_city": "Bengaluru",
            "items": [{"sku_code": "SKU-9999", "quantity": 2}],
        },
        "patched_payload": None,
        "error_code": "EDI_SCHEMA_VALIDATION_FAILED",
        "validation_errors": [
            {
                "loc": ["items", 0, "sku_code"],
                "msg": "Unknown SKU code",
                "type": "value_error.unknown_sku",
            }
        ],
        "status": "FAILED",
        "created_offset_minutes": -16,
    },
    {
        "source_system": "PARTNER_ERP",
        "idempotency_key": "dlq-inc03-missing-city",
        "raw_payload": {
            "order_number": "ORD-2026-2003",
            "external_order_ref": "ERP-EXT-9003",
            "customer_name": "Kavya Menon",
            "items": [{"sku_code": "SKU-1003", "quantity": 1}],
        },
        "patched_payload": None,
        "error_code": "EDI_SCHEMA_VALIDATION_FAILED",
        "validation_errors": [
            {
                "loc": ["ship_to_city"],
                "msg": "Field required",
                "type": "missing",
            }
        ],
        "status": "FAILED",
        "created_offset_minutes": -11,
    },
)

_RUNBOOKS: tuple[dict[str, Any], ...] = (
    {
        "runbook_code": "SOP-LOCK-001",
        "filename": "SOP-LOCK-001.md",
        "title": "Inventory Allocation Lock Contention (DB_LOCK_TIMEOUT)",
        "category": "WMS_LOCKING",
        "error_codes": ["DB_LOCK_TIMEOUT", "LOCK_CONTENTION"],
    },
    {
        "runbook_code": "SOP-INV-002",
        "filename": "SOP-INV-002.md",
        "title": "ATP Invariant Breach and Orphaned Allocations",
        "category": "INVENTORY_INTEGRITY",
        "error_codes": ["ATP_INVARIANT_BREACH", "NEGATIVE_ATP"],
    },
    {
        "runbook_code": "SOP-EDI-003",
        "filename": "SOP-EDI-003.md",
        "title": "Malformed Partner EDI Payload and DLQ Replay",
        "category": "INTEGRATION_EDI",
        "error_codes": ["EDI_SCHEMA_VALIDATION_FAILED", "DUPLICATE_EXTERNAL_ORDER_REF"],
    },
    {
        "runbook_code": "SOP-PERF-004",
        "filename": "SOP-PERF-004.md",
        "title": "Query Timeout and Batch Dispatch Stall",
        "category": "DATABASE_PERFORMANCE",
        "error_codes": ["QUERY_TIMEOUT_EXCEEDED", "STATEMENT_TIMEOUT"],
    },
    {
        "runbook_code": "SOP-SLA-005",
        "filename": "SOP-SLA-005.md",
        "title": "Primary Warehouse Stockout and SLA Breach Risk",
        "category": "SLA_AND_FULFILLMENT",
        "error_codes": ["STOCKOUT_ALLOCATION_FAILED", "SLA_BREACH_RISK"],
    },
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

# --- Seed helpers ---


def _order_created_at(order: dict[str, Any]) -> datetime:
    return _BASELINE_NOW + timedelta(minutes=int(order["created_offset_minutes"]))


def _order_sla_due_at(order: dict[str, Any]) -> datetime:
    return _BASELINE_NOW + timedelta(minutes=int(order["sla_offset_minutes"]))


def _baseline_inventory() -> list[dict[str, Any]]:
    """Derive inventory positions from base stock minus baseline shipments."""
    allocated: dict[tuple[str, str], int] = {}
    shipped: dict[tuple[str, str], int] = {}
    for order in _ORDERS:
        status = str(order["status"])
        warehouse_code = str(order["warehouse_code"])
        for sku_code, quantity in order["items"]:
            key = (warehouse_code, str(sku_code))
            if status == "SHIPPED":
                shipped[key] = shipped.get(key, 0) + int(quantity)
            elif status in {"ALLOCATING", "ALLOCATED"}:
                allocated[key] = allocated.get(key, 0) + int(quantity)

    rows: list[dict[str, Any]] = []
    for warehouse_code, sku_on_hand in _BASE_ON_HAND.items():
        for sku_code, base_quantity in sku_on_hand.items():
            key = (warehouse_code, sku_code)
            rows.append(
                {
                    "warehouse_code": warehouse_code,
                    "sku_code": sku_code,
                    "on_hand_qty": base_quantity - shipped.get(key, 0),
                    "allocated_qty": allocated.get(key, 0),
                    "safety_stock": _SAFETY_STOCK,
                    "reorder_point": _REORDER_POINT,
                }
            )
    return rows


def _baseline_ledger() -> list[dict[str, Any]]:
    """Build ledger movements that explain every non-CREATED baseline order."""
    rows: list[dict[str, Any]] = []
    for order in _ORDERS:
        status = str(order["status"])
        if status == "CREATED":
            continue

        warehouse_code = str(order["warehouse_code"])
        order_number = str(order["order_number"])
        created_at = _order_created_at(order)
        for sku_code, quantity in order["items"]:
            qty = int(quantity)
            if status in {"ALLOCATING", "ALLOCATED", "SHIPPED"}:
                rows.append(
                    {
                        "warehouse_code": warehouse_code,
                        "sku_code": str(sku_code),
                        "delta_on_hand": 0,
                        "delta_allocated": qty,
                        "reason_code": "ORDER_ALLOC",
                        "reference_id": order_number,
                        "created_at": created_at + timedelta(minutes=5),
                    }
                )
            if status == "SHIPPED":
                rows.append(
                    {
                        "warehouse_code": warehouse_code,
                        "sku_code": str(sku_code),
                        "delta_on_hand": -qty,
                        "delta_allocated": -qty,
                        "reason_code": "ORDER_SHIP",
                        "reference_id": order_number,
                        "created_at": created_at + timedelta(days=1),
                    }
                )
    return rows


def _load_runbook_contents() -> dict[str, str]:
    contents: dict[str, str] = {}
    missing: list[str] = []
    for runbook in _RUNBOOKS:
        path = _RUNBOOKS_DIR / str(runbook["filename"])
        if not path.is_file():
            missing.append(str(path))
            continue
        contents[str(runbook["runbook_code"])] = path.read_text(encoding="utf-8")
    if missing:
        raise FileNotFoundError(f"Missing runbook files: {', '.join(missing)}")
    return contents


async def _upsert_warehouses(session: AsyncSession) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    for warehouse in _WAREHOUSES:
        statement = (
            insert(Warehouse)
            .values(**warehouse)
            .on_conflict_do_update(
                index_elements=[Warehouse.code],
                set_={
                    "name": warehouse["name"],
                    "city": warehouse["city"],
                    "region": warehouse["region"],
                    "is_active": True,
                },
            )
            .returning(Warehouse.id)
        )
        ids[str(warehouse["code"])] = (await session.execute(statement)).scalar_one()
    return ids


async def _upsert_skus(session: AsyncSession) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    for sku in _SKUS:
        statement = (
            insert(Sku)
            .values(**sku)
            .on_conflict_do_update(
                index_elements=[Sku.sku_code],
                set_={
                    "name": sku["name"],
                    "category": sku["category"],
                    "unit_price": sku["unit_price"],
                },
            )
            .returning(Sku.id)
        )
        ids[str(sku["sku_code"])] = (await session.execute(statement)).scalar_one()
    return ids


async def _seed_inventory(
    session: AsyncSession,
    warehouse_ids: dict[str, UUID],
    sku_ids: dict[str, UUID],
) -> None:
    for row in _baseline_inventory():
        statement = (
            insert(Inventory)
            .values(
                warehouse_id=warehouse_ids[row["warehouse_code"]],
                sku_id=sku_ids[row["sku_code"]],
                on_hand_qty=row["on_hand_qty"],
                allocated_qty=row["allocated_qty"],
                safety_stock=row["safety_stock"],
                reorder_point=row["reorder_point"],
            )
            .on_conflict_do_update(
                index_elements=[Inventory.warehouse_id, Inventory.sku_id],
                set_={
                    "on_hand_qty": row["on_hand_qty"],
                    "allocated_qty": row["allocated_qty"],
                    "safety_stock": row["safety_stock"],
                    "reorder_point": row["reorder_point"],
                    "updated_at": _BASELINE_NOW,
                },
            )
        )
        await session.execute(statement)


async def _seed_orders(
    session: AsyncSession,
    warehouse_ids: dict[str, UUID],
    sku_ids: dict[str, UUID],
) -> dict[str, UUID]:
    order_ids: dict[str, UUID] = {}
    for order in _ORDERS:
        order_number = str(order["order_number"])
        status = str(order["status"])
        statement = (
            insert(Order)
            .values(
                order_number=order_number,
                external_order_ref=order["external_order_ref"],
                customer_name=order["customer_name"],
                ship_to_city=order["ship_to_city"],
                assigned_warehouse_id=warehouse_ids[str(order["warehouse_code"])],
                priority=order["priority"],
                status=status,
                sla_due_at=_order_sla_due_at(order),
                created_at=_order_created_at(order),
                updated_at=_BASELINE_NOW,
            )
            .on_conflict_do_update(
                index_elements=[Order.order_number],
                set_={
                    "external_order_ref": order["external_order_ref"],
                    "customer_name": order["customer_name"],
                    "ship_to_city": order["ship_to_city"],
                    "assigned_warehouse_id": warehouse_ids[str(order["warehouse_code"])],
                    "priority": order["priority"],
                    "status": status,
                    "sla_due_at": _order_sla_due_at(order),
                    "updated_at": _BASELINE_NOW,
                },
            )
            .returning(Order.id)
        )
        order_id = (await session.execute(statement)).scalar_one()
        order_ids[order_number] = order_id

        for sku_code, quantity in order["items"]:
            ordered_qty = int(quantity)
            allocated_qty = ordered_qty if status in {"ALLOCATING", "ALLOCATED", "SHIPPED"} else 0
            item_statement = (
                insert(OrderItem)
                .values(
                    order_id=order_id,
                    sku_id=sku_ids[str(sku_code)],
                    ordered_qty=ordered_qty,
                    allocated_qty=allocated_qty,
                )
                .on_conflict_do_update(
                    constraint="uq_order_item_sku",
                    set_={
                        "ordered_qty": ordered_qty,
                        "allocated_qty": allocated_qty,
                    },
                )
            )
            await session.execute(item_statement)
    return order_ids


async def _seed_ledger(
    session: AsyncSession,
    warehouse_ids: dict[str, UUID],
    sku_ids: dict[str, UUID],
) -> None:
    existing_result = await session.execute(
        select(
            InventoryLedger.reference_id,
            InventoryLedger.reason_code,
            InventoryLedger.warehouse_id,
            InventoryLedger.sku_id,
        ).where(InventoryLedger.reference_id.in_(_SEED_ORDER_NUMBERS))
    )
    existing = {
        (str(row.reference_id), str(row.reason_code), row.warehouse_id, row.sku_id)
        for row in existing_result
    }

    rows: list[dict[str, Any]] = []
    for entry in _baseline_ledger():
        warehouse_id = warehouse_ids[str(entry["warehouse_code"])]
        sku_id = sku_ids[str(entry["sku_code"])]
        key = (str(entry["reference_id"]), str(entry["reason_code"]), warehouse_id, sku_id)
        if key in existing:
            continue
        rows.append(
            {
                "warehouse_id": warehouse_id,
                "sku_id": sku_id,
                "delta_on_hand": entry["delta_on_hand"],
                "delta_allocated": entry["delta_allocated"],
                "reason_code": entry["reason_code"],
                "reference_id": entry["reference_id"],
                "created_at": entry["created_at"],
            }
        )

    if rows:
        await session.execute(insert(InventoryLedger).values(rows))


# --- Support-data helpers ---


async def _seed_incidents(session: AsyncSession) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    for incident in _INCIDENTS:
        incident_key = str(incident["incident_key"])
        sla_due_at = _BASELINE_NOW + timedelta(minutes=int(incident["sla_offset_minutes"]))
        created_at = _BASELINE_NOW + timedelta(minutes=int(incident["created_offset_minutes"]))
        statement = (
            insert(Incident)
            .values(
                incident_key=incident_key,
                scenario_code=incident["scenario_code"],
                title=incident["title"],
                description=incident["description"],
                severity=incident["severity"],
                status="OPEN",
                correlation_id=incident["correlation_id"],
                error_code=incident["error_code"],
                sla_due_at=sla_due_at,
                created_at=created_at,
                resolved_at=None,
            )
            .on_conflict_do_update(
                index_elements=[Incident.incident_key],
                set_={
                    "scenario_code": incident["scenario_code"],
                    "title": incident["title"],
                    "description": incident["description"],
                    "severity": incident["severity"],
                    "status": "OPEN",
                    "correlation_id": incident["correlation_id"],
                    "error_code": incident["error_code"],
                    "sla_due_at": sla_due_at,
                    "resolved_at": None,
                },
            )
            .returning(Incident.id)
        )
        ids[incident_key] = (await session.execute(statement)).scalar_one()
    return ids


async def _seed_incident_logs(
    session: AsyncSession,
    incident_ids: dict[str, UUID],
) -> None:
    existing_result = await session.execute(
        select(IncidentLog.incident_id, IncidentLog.event).where(
            IncidentLog.incident_id.in_(tuple(incident_ids.values()))
        )
    )
    existing = {(row.incident_id, str(row.event)) for row in existing_result}
    incident_by_key = {str(item["incident_key"]): item for item in _INCIDENTS}

    rows: list[dict[str, Any]] = []
    for log_entry in _INCIDENT_LOGS:
        incident_key = str(log_entry["incident_key"])
        incident_id = incident_ids[incident_key]
        if (incident_id, str(log_entry["event"])) in existing:
            continue
        incident = incident_by_key[incident_key]
        created_at = _BASELINE_NOW + timedelta(minutes=int(incident["created_offset_minutes"]) + 1)
        rows.append(
            {
                "incident_id": incident_id,
                "correlation_id": incident["correlation_id"],
                "service": log_entry["service"],
                "level": log_entry["level"],
                "event": log_entry["event"],
                "message": log_entry["message"],
                "context_json": log_entry["context_json"],
                "created_at": created_at,
            }
        )

    if rows:
        await session.execute(insert(IncidentLog).values(rows))


async def _seed_dlq(session: AsyncSession) -> None:
    idempotency_keys = tuple(str(entry["idempotency_key"]) for entry in _DLQ_ENTRIES)
    existing_result = await session.execute(
        select(IntegrationDlq.source_system, IntegrationDlq.idempotency_key).where(
            IntegrationDlq.idempotency_key.in_(idempotency_keys)
        )
    )
    existing = {(str(row.source_system), str(row.idempotency_key)) for row in existing_result}

    rows: list[dict[str, Any]] = []
    for entry in _DLQ_ENTRIES:
        key = (str(entry["source_system"]), str(entry["idempotency_key"]))
        if key in existing:
            continue
        rows.append(
            {
                "source_system": entry["source_system"],
                "idempotency_key": entry["idempotency_key"],
                "raw_payload": entry["raw_payload"],
                "patched_payload": entry["patched_payload"],
                "error_code": entry["error_code"],
                "validation_errors": entry["validation_errors"],
                "status": entry["status"],
                "created_at": _BASELINE_NOW
                + timedelta(minutes=int(entry["created_offset_minutes"])),
            }
        )

    if rows:
        await session.execute(insert(IntegrationDlq).values(rows))


async def _seed_runbooks(
    session: AsyncSession,
    contents: dict[str, str],
) -> None:
    for runbook in _RUNBOOKS:
        runbook_code = str(runbook["runbook_code"])
        error_codes = list(runbook["error_codes"])
        statement = (
            insert(SopRunbook)
            .values(
                runbook_code=runbook_code,
                title=runbook["title"],
                category=runbook["category"],
                error_codes=error_codes,
                content_markdown=contents[runbook_code],
                updated_at=_BASELINE_NOW,
            )
            .on_conflict_do_update(
                index_elements=[SopRunbook.runbook_code],
                set_={
                    "title": runbook["title"],
                    "category": runbook["category"],
                    "error_codes": error_codes,
                    "content_markdown": contents[runbook_code],
                    "updated_at": _BASELINE_NOW,
                },
            )
        )
        await session.execute(statement)


async def _table_counts(session: AsyncSession) -> dict[str, int]:
    models: dict[str, type[Any]] = {
        "warehouses": Warehouse,
        "skus": Sku,
        "inventory": Inventory,
        "orders": Order,
        "order_items": OrderItem,
        "inventory_ledger": InventoryLedger,
        "incidents": Incident,
        "incident_logs": IncidentLog,
        "integration_dlq": IntegrationDlq,
        "sop_runbooks": SopRunbook,
    }
    counts: dict[str, int] = {}
    for name, model in models.items():
        result = await session.execute(select(func.count()).select_from(model))
        counts[name] = int(result.scalar_one())
    return counts


async def seed() -> dict[str, int]:
    """Seed the complete baseline dataset inside one transaction."""
    configure_logging(settings.log_level, settings.log_format, "seed")
    log = get_logger("seed_db")
    started = time.perf_counter()
    runbook_contents = _load_runbook_contents()
    counts: dict[str, int] = {}

    try:
        async with app_session_factory() as session, session.begin():
            warehouse_ids = await _upsert_warehouses(session)
            sku_ids = await _upsert_skus(session)
            await _seed_inventory(session, warehouse_ids, sku_ids)
            await _seed_orders(session, warehouse_ids, sku_ids)
            await _seed_ledger(session, warehouse_ids, sku_ids)
            incident_ids = await _seed_incidents(session)
            await _seed_incident_logs(session, incident_ids)
            await _seed_dlq(session)
            await _seed_runbooks(session, runbook_contents)

            counts = await _table_counts(session)
            drift = int((await session.execute(_ATP_DRIFT_SQL)).scalar_one())
            if drift != 0:
                raise RuntimeError(f"Baseline ATP drift detected in {drift} inventory rows")
    finally:
        await dispose_engines()

    duration_ms = round((time.perf_counter() - started) * 1000)
    log.info(
        "seed.completed",
        duration_ms=duration_ms,
        atp_drift_rows=0,
        **counts,
    )
    return counts


def main() -> None:
    asyncio.run(seed())


if __name__ == "__main__":
    main()
