"""Deterministic Chaos Lab injectors and one-click sandbox reset.

This module owns the write-side fault injection for ``INC-01`` through
``INC-05``. Every injector reuses the baseline scenario incident and leaves a
correlated structured log row. Reset releases managed lock holders, removes only
chaos-created artifacts, and restores the affected baseline rows.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import app_session_factory, readonly_session_factory
from app.core.errors import DatabaseError, NotFoundError
from app.core.logging import get_logger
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
from app.schemas.chaos import (
    ChaosResetResponse,
    ChaosTriggerResponse,
    ImplementedChaosScenarioId,
)
from app.schemas.common import LogLevel
from app.services import chaos_locks, incident_service

__all__ = [
    "is_statement_timeout_error",
    "normalize_scenario_id",
    "reset_chaos",
    "trigger_scenario",
]

logger = get_logger(__name__)

_SUPPORTED_SCENARIOS: frozenset[str] = frozenset({"INC-01", "INC-02", "INC-03", "INC-04", "INC-05"})
_SCENARIO_SLA_MINUTES: dict[str, int] = {
    "INC-01": 30,
    "INC-02": 30,
    "INC-03": 120,
    "INC-04": 120,
    "INC-05": 120,
}
_CHAOS_CORRELATION_PREFIX = "corr-chaos-"

_INC01_LOCK_KEY = "INC-01"
_INC01_WAREHOUSE_CODE = "WH-CHN-01"
_INC01_SKU_CODE = "SKU-1001"
_INC01_LOCK_TIMEOUT_MS = 5000
_INC01_ORDER_NUMBERS = (
    "ORD-2026-9101",
    "ORD-2026-9102",
    "ORD-2026-9103",
)
_INC01_EXTERNAL_REFS = (
    "CHAOS-INC-01-STUCK-1",
    "CHAOS-INC-01-STUCK-2",
    "CHAOS-INC-01-STUCK-3",
)
# (priority, requested quantity, SLA minutes remaining) for each stuck order.
_INC01_ORDER_SPECS: tuple[tuple[str, int, int], ...] = (
    ("EXPEDITED", 2, 25),
    ("HIGH", 1, 40),
    ("STANDARD", 2, 55),
)

_INC04_QUERY_FINGERPRINT = "batch-dispatch-wildcard-scan"
_INC04_JOB_NAME = "dispatch-monitor"
_INC04_SEQ_SCAN_TABLES = ("inventory_ledger", "incident_logs")

_NEGATIVE_ATP_ORDER_NUMBER = "ORD-2026-1002"
_NEGATIVE_ATP_WAREHOUSE_CODE = "WH-CHN-01"
_NEGATIVE_ATP_SKU_CODE = "SKU-1002"
_NEGATIVE_ATP_DRIFT_QTY = 3

_STOCKOUT_ORDER_NUMBER = "ORD-2026-9005"
_STOCKOUT_EXTERNAL_REF = "CHAOS-INC-05-EXPEDITED"
_STOCKOUT_WAREHOUSE_CODE = "WH-CHN-01"
_STOCKOUT_SKU_CODE = "SKU-1008"
_STOCKOUT_REQUESTED_QTY = 6
_STOCKOUT_SLA_MINUTES = 30
# Baseline seed value for WH-CHN-01 / SKU-1008 (no baseline shipments).
_STOCKOUT_BASELINE_ON_HAND = 60

_RESET_ALLOCATION_SKUS = frozenset({"SKU-1001", "SKU-1002", "SKU-1003"})

_CHAOS_DLQ_KEYS = (
    "chaos-inc03-qty-string",
    "chaos-inc03-unknown-sku",
    "chaos-inc03-missing-city",
)
_CHAOS_DLQ_EXTERNAL_REFS = (
    "ERP-CHAOS-9001",
    "ERP-CHAOS-9002",
    "ERP-CHAOS-9003",
)
_CHAOS_DLQ_ENTRIES: tuple[dict[str, Any], ...] = (
    {
        "source_system": "PARTNER_ERP",
        "idempotency_key": _CHAOS_DLQ_KEYS[0],
        "raw_payload": {
            "order_number": "ORD-2026-9001",
            "external_order_ref": _CHAOS_DLQ_EXTERNAL_REFS[0],
            "customer_name": "Chaos Lab Quantity Failure",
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
    },
    {
        "source_system": "PARTNER_ERP",
        "idempotency_key": _CHAOS_DLQ_KEYS[1],
        "raw_payload": {
            "order_number": "ORD-2026-9002",
            "external_order_ref": _CHAOS_DLQ_EXTERNAL_REFS[1],
            "customer_name": "Chaos Lab Unknown SKU Failure",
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
    },
    {
        "source_system": "PARTNER_ERP",
        "idempotency_key": _CHAOS_DLQ_KEYS[2],
        "raw_payload": {
            "order_number": "ORD-2026-9003",
            "external_order_ref": _CHAOS_DLQ_EXTERNAL_REFS[2],
            "customer_name": "Chaos Lab Missing City Failure",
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
    },
)


def normalize_scenario_id(scenario_id: str) -> ImplementedChaosScenarioId:
    """Normalize a path scenario ID and reject unknown scenarios."""
    normalized = scenario_id.strip().upper()
    if normalized not in _SUPPORTED_SCENARIOS:
        raise NotFoundError(
            "Chaos scenario is not available.",
            details={
                "scenario_id": scenario_id,
                "supported_scenarios": sorted(_SUPPORTED_SCENARIOS),
            },
        )
    return cast(ImplementedChaosScenarioId, normalized)


def is_statement_timeout_error(exc: BaseException) -> bool:
    """Return True when an exception chain represents PostgreSQL query cancellation."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        sqlstate = getattr(current, "sqlstate", None) or getattr(current, "pgcode", None)
        if sqlstate == "57014":
            return True
        message = str(current).lower()
        if "statement timeout" in message:
            return True
        current = current.__cause__ or current.__context__
    return False


async def trigger_scenario(scenario_id: str) -> ChaosTriggerResponse:
    """Inject one supported scenario inside a single database transaction."""
    normalized = normalize_scenario_id(scenario_id)
    now = datetime.now(UTC)

    try:
        async with app_session_factory() as session, session.begin():
            if normalized == "INC-01":
                response = await _inject_lock_contention(session, now)
            elif normalized == "INC-02":
                response = await _inject_negative_atp(session, now)
            elif normalized == "INC-03":
                response = await _inject_malformed_edi(session, now)
            elif normalized == "INC-04":
                response = await _inject_slow_query_timeout(session, now)
            else:
                response = await _inject_chennai_stockout(session, now)
    except Exception:
        if normalized == "INC-01":
            await chaos_locks.release_lock(_INC01_LOCK_KEY, reason="injection_failed")
        raise

    logger.info(
        "chaos.scenario_injected",
        scenario_id=normalized,
        incident_key=response.incident_key,
    )
    return response


async def reset_chaos() -> ChaosResetResponse:
    """Release managed locks, remove chaos artifacts, and restore baseline rows."""
    now = datetime.now(UTC)
    released_lock_holders = await chaos_locks.release_all_locks(reason="sandbox_reset")

    async with app_session_factory() as session, session.begin():
        removed_orders = await _delete_chaos_orders(session)
        await _restore_negative_atp_order(session, now)
        restored_inventory_rows = await _restore_inventory(session, now)

        dlq_result = await session.execute(
            delete(IntegrationDlq).where(IntegrationDlq.idempotency_key.in_(_CHAOS_DLQ_KEYS))
        )
        log_result = await session.execute(
            delete(IncidentLog).where(
                IncidentLog.correlation_id.like(f"{_CHAOS_CORRELATION_PREFIX}%")
            )
        )

        incidents = (
            (
                await session.execute(
                    select(Incident)
                    .where(Incident.scenario_code.in_(tuple(_SCENARIO_SLA_MINUTES)))
                    .order_by(Incident.incident_key)
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )
        incident_ids = [incident.id for incident in incidents]
        incident_keys = [incident.incident_key for incident in incidents]
        ledger_result = await session.execute(
            delete(InventoryLedger).where(
                InventoryLedger.reason_code == "PATCH_RECONCILE",
                InventoryLedger.reference_id.in_(incident_keys),
            )
        )
        triage_result = await session.execute(
            delete(TriageRun).where(TriageRun.incident_id.in_(incident_ids))
        )
        for incident in incidents:
            scenario_code = str(incident.scenario_code)
            _open_incident(incident, now, _SCENARIO_SLA_MINUTES[scenario_code])

    response = ChaosResetResponse(
        restored_inventory_rows=restored_inventory_rows,
        removed_orders=removed_orders,
        cleared_dlq_rows=_rowcount(dlq_result),
        cleared_incident_logs=_rowcount(log_result),
        cleared_triage_runs=_rowcount(triage_result),
    )
    logger.info(
        "chaos.sandbox_reset",
        restored_inventory_rows=response.restored_inventory_rows,
        removed_orders=response.removed_orders,
        cleared_dlq_rows=response.cleared_dlq_rows,
        cleared_ledger_rows=_rowcount(ledger_result),
        released_lock_holders=released_lock_holders,
    )
    return response


async def _inject_lock_contention(
    session: AsyncSession,
    now: datetime,
) -> ChaosTriggerResponse:
    """Hold a managed row lock and leave orders stuck in ``ALLOCATING``."""
    incident = await _load_scenario_incident(session, "INC-01")
    warehouse = await _load_warehouse(session, _INC01_WAREHOUSE_CODE)
    sku = await _load_sku(session, _INC01_SKU_CODE)
    snapshot = await chaos_locks.acquire_inventory_lock(
        key=_INC01_LOCK_KEY,
        warehouse_code=warehouse.code,
        sku_code=sku.sku_code,
        ttl_seconds=settings.chaos_lock_max_ttl_seconds,
    )

    await _delete_orders_matching(
        session,
        order_numbers=_INC01_ORDER_NUMBERS,
        external_refs=_INC01_EXTERNAL_REFS,
    )

    oldest_created_at = now - timedelta(minutes=4)
    for order_number, external_ref, (priority, quantity, sla_minutes) in zip(
        _INC01_ORDER_NUMBERS,
        _INC01_EXTERNAL_REFS,
        _INC01_ORDER_SPECS,
        strict=True,
    ):
        order = Order(
            order_number=order_number,
            external_order_ref=external_ref,
            customer_name=f"Chaos Lab Lock Contention {order_number[-1]}",
            ship_to_city="Chennai",
            assigned_warehouse_id=warehouse.id,
            priority=priority,
            status="ALLOCATING",
            sla_due_at=now + timedelta(minutes=sla_minutes),
            created_at=oldest_created_at,
            updated_at=now,
        )
        session.add(order)
        await session.flush()
        session.add(
            OrderItem(
                order_id=order.id,
                sku_id=sku.id,
                ordered_qty=quantity,
                allocated_qty=0,
            )
        )

    _open_incident(incident, now, _SCENARIO_SLA_MINUTES["INC-01"])
    context = {
        "warehouse_code": warehouse.code,
        "sku_code": sku.sku_code,
        "blocking_pid": snapshot.blocking_pid,
        "ttl_seconds": snapshot.ttl_seconds,
        "expires_at": snapshot.expires_at.isoformat(),
        "lock_timeout_ms": _INC01_LOCK_TIMEOUT_MS,
        "stuck_order_numbers": list(_INC01_ORDER_NUMBERS),
        "stuck_order_count": len(_INC01_ORDER_NUMBERS),
        "oldest_wait_seconds": int((now - oldest_created_at).total_seconds()),
    }
    await _append_chaos_log(
        session,
        incident=incident,
        correlation_id=f"{_CHAOS_CORRELATION_PREFIX}inc01-lock-contention",
        level="ERROR",
        event="lock_timeout.detected",
        message="Chaos Lab managed lock holder blocked inventory allocation",
        context=context,
    )
    await _append_chaos_log(
        session,
        incident=incident,
        correlation_id=f"{_CHAOS_CORRELATION_PREFIX}inc01-lock-contention",
        level="WARNING",
        event="order.allocation.stalled",
        message="Three orders are stuck in ALLOCATING behind the managed lock holder",
        context={
            "stuck_order_count": len(_INC01_ORDER_NUMBERS),
            "oldest_wait_seconds": context["oldest_wait_seconds"],
            "blocking_pid": snapshot.blocking_pid,
        },
    )

    return ChaosTriggerResponse(
        scenario_id="INC-01",
        incident_id=incident.id,
        incident_key=incident.incident_key,
        summary="Managed row lock is blocking allocation on WH-CHN-01 / SKU-1001.",
        details=context,
    )


async def _inject_slow_query_timeout(
    session: AsyncSession,
    now: datetime,
) -> ChaosTriggerResponse:
    """Run a read-only query long enough to trip ``statement_timeout``."""
    incident = await _load_scenario_incident(session, "INC-04")
    timeout_ms = settings.db_diagnostic_statement_timeout_ms
    sleep_seconds = (timeout_ms / 1000) + 1.0
    started = time.perf_counter()
    timed_out = False

    async with readonly_session_factory() as readonly_session:
        try:
            await readonly_session.execute(
                text("SELECT pg_sleep(:seconds)"),
                {"seconds": sleep_seconds},
            )
        except DBAPIError as exc:
            if not is_statement_timeout_error(exc):
                raise
            timed_out = True

    if not timed_out:
        raise DatabaseError(
            "INC-04 injection did not trigger a statement timeout.",
            details={"statement_timeout_ms": timeout_ms},
        )

    elapsed_ms = max(int((time.perf_counter() - started) * 1000), timeout_ms)
    context = {
        "statement_timeout_ms": timeout_ms,
        "observed_elapsed_ms": elapsed_ms,
        "query_fingerprint": _INC04_QUERY_FINGERPRINT,
        "job_name": _INC04_JOB_NAME,
        "missed_cycles": 2,
        "seq_scan_tables": list(_INC04_SEQ_SCAN_TABLES),
    }
    _open_incident(incident, now, _SCENARIO_SLA_MINUTES["INC-04"])
    await _append_chaos_log(
        session,
        incident=incident,
        correlation_id=f"{_CHAOS_CORRELATION_PREFIX}inc04-query-timeout",
        level="ERROR",
        event="query.statement_timeout",
        message="Chaos Lab batch query exceeded the read-only statement timeout",
        context=context,
    )
    await _append_chaos_log(
        session,
        incident=incident,
        correlation_id=f"{_CHAOS_CORRELATION_PREFIX}inc04-query-timeout",
        level="WARNING",
        event="batch.dispatch.stalled",
        message="Dispatch monitor checkpoint did not advance for two cycles",
        context={
            "job_name": _INC04_JOB_NAME,
            "missed_cycles": 2,
            "query_fingerprint": _INC04_QUERY_FINGERPRINT,
        },
    )

    return ChaosTriggerResponse(
        scenario_id="INC-04",
        incident_id=incident.id,
        incident_key=incident.incident_key,
        summary="Read-only batch query timed out and the dispatch monitor stalled.",
        details=context,
    )


async def _inject_negative_atp(
    session: AsyncSession,
    now: datetime,
) -> ChaosTriggerResponse:
    """Cancel an allocated order while leaving inventory allocation behind."""
    incident = await _load_scenario_incident(session, "INC-02")
    warehouse = await _load_warehouse(session, _NEGATIVE_ATP_WAREHOUSE_CODE)
    target_sku = await _load_sku(session, _NEGATIVE_ATP_SKU_CODE)
    order = (
        await session.execute(
            select(Order).where(Order.order_number == _NEGATIVE_ATP_ORDER_NUMBER).with_for_update()
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError(
            "Baseline order for INC-02 was not found.",
            details={"order_number": _NEGATIVE_ATP_ORDER_NUMBER},
        )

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
    inventory_by_sku = await _lock_inventory(
        session,
        warehouse_id=warehouse.id,
        sku_ids=[item.sku_id for item in items],
    )
    for item in items:
        item.allocated_qty = item.ordered_qty
        inventory = inventory_by_sku.get(item.sku_id)
        if inventory is not None:
            inventory.allocated_qty = max(inventory.allocated_qty, item.ordered_qty)
            inventory.updated_at = now

    target_inventory = inventory_by_sku.get(target_sku.id)
    if target_inventory is None:
        raise NotFoundError(
            "Baseline inventory for INC-02 was not found.",
            details={
                "warehouse_code": _NEGATIVE_ATP_WAREHOUSE_CODE,
                "sku_code": _NEGATIVE_ATP_SKU_CODE,
            },
        )

    target_inventory.allocated_qty = target_inventory.on_hand_qty + _NEGATIVE_ATP_DRIFT_QTY
    target_inventory.version += 1
    target_inventory.updated_at = now

    order.status = "CANCELLED"
    order.updated_at = now
    await session.flush()

    true_open_allocated = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(OrderItem.allocated_qty), 0))
                .join(Order, Order.id == OrderItem.order_id)
                .where(
                    Order.assigned_warehouse_id == warehouse.id,
                    OrderItem.sku_id == target_sku.id,
                    Order.status.in_(("ALLOCATING", "ALLOCATED")),
                )
            )
        ).scalar_one()
    )
    available_to_promise = target_inventory.on_hand_qty - target_inventory.allocated_qty
    context = {
        "warehouse_code": warehouse.code,
        "sku_code": target_sku.sku_code,
        "order_number": order.order_number,
        "recorded_allocated": target_inventory.allocated_qty,
        "true_open_allocated": true_open_allocated,
        "available_to_promise": available_to_promise,
    }
    _open_incident(incident, now, _SCENARIO_SLA_MINUTES["INC-02"])
    await _append_chaos_log(
        session,
        incident=incident,
        correlation_id=f"{_CHAOS_CORRELATION_PREFIX}inc02-atp-drift",
        level="CRITICAL",
        event="atp.invariant.breach",
        message="Chaos Lab injected orphaned allocation and negative ATP drift",
        context=context,
    )

    return ChaosTriggerResponse(
        scenario_id="INC-02",
        incident_id=incident.id,
        incident_key=incident.incident_key,
        summary="Orphaned allocation created with negative available-to-promise.",
        details=context,
    )


async def _inject_malformed_edi(
    session: AsyncSession,
    now: datetime,
) -> ChaosTriggerResponse:
    """Persist three malformed partner payloads as failed DLQ entries."""
    incident = await _load_scenario_incident(session, "INC-03")
    await session.execute(
        delete(IntegrationDlq).where(IntegrationDlq.idempotency_key.in_(_CHAOS_DLQ_KEYS))
    )
    session.add_all(
        [
            IntegrationDlq(
                source_system=str(entry["source_system"]),
                idempotency_key=str(entry["idempotency_key"]),
                raw_payload=entry["raw_payload"],
                patched_payload=entry["patched_payload"],
                error_code=str(entry["error_code"]),
                validation_errors=entry["validation_errors"],
                status=str(entry["status"]),
                created_at=now,
            )
            for entry in _CHAOS_DLQ_ENTRIES
        ]
    )

    _open_incident(incident, now, _SCENARIO_SLA_MINUTES["INC-03"])
    context = {
        "dlq_entry_count": len(_CHAOS_DLQ_ENTRIES),
        "idempotency_keys": list(_CHAOS_DLQ_KEYS),
        "error_code": "EDI_SCHEMA_VALIDATION_FAILED",
    }
    await _append_chaos_log(
        session,
        incident=incident,
        correlation_id=f"{_CHAOS_CORRELATION_PREFIX}inc03-edi-dlq",
        level="ERROR",
        event="edi.schema.validation_failed",
        message="Chaos Lab injected malformed partner EDI payloads into the DLQ",
        context=context,
    )

    return ChaosTriggerResponse(
        scenario_id="INC-03",
        incident_id=incident.id,
        incident_key=incident.incident_key,
        summary="Three malformed partner payloads were routed to integration_dlq.",
        details=context,
    )


async def _inject_chennai_stockout(
    session: AsyncSession,
    now: datetime,
) -> ChaosTriggerResponse:
    """Drop Chennai stock below safety stock and create a backordered SLA risk."""
    incident = await _load_scenario_incident(session, "INC-05")
    warehouse = await _load_warehouse(session, _STOCKOUT_WAREHOUSE_CODE)
    sku = await _load_sku(session, _STOCKOUT_SKU_CODE)
    await _delete_chaos_orders(session)

    inventory = (
        await session.execute(
            select(Inventory)
            .where(
                Inventory.warehouse_id == warehouse.id,
                Inventory.sku_id == sku.id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if inventory is None:
        raise NotFoundError(
            "Baseline inventory for INC-05 was not found.",
            details={
                "warehouse_code": _STOCKOUT_WAREHOUSE_CODE,
                "sku_code": _STOCKOUT_SKU_CODE,
            },
        )

    inventory.on_hand_qty = max(inventory.safety_stock - 1, 0)
    inventory.allocated_qty = 0
    inventory.version += 1
    inventory.updated_at = now

    order = Order(
        order_number=_STOCKOUT_ORDER_NUMBER,
        external_order_ref=_STOCKOUT_EXTERNAL_REF,
        customer_name="Chaos Lab Chennai Expedited",
        ship_to_city="Chennai",
        assigned_warehouse_id=warehouse.id,
        priority="EXPEDITED",
        status="BACKORDERED",
        sla_due_at=now + timedelta(minutes=_STOCKOUT_SLA_MINUTES),
        created_at=now,
        updated_at=now,
    )
    session.add(order)
    await session.flush()
    session.add(
        OrderItem(
            order_id=order.id,
            sku_id=sku.id,
            ordered_qty=_STOCKOUT_REQUESTED_QTY,
            allocated_qty=0,
        )
    )

    _open_incident(incident, now, _SCENARIO_SLA_MINUTES["INC-05"])
    context = {
        "order_number": order.order_number,
        "warehouse_code": warehouse.code,
        "sku_code": sku.sku_code,
        "on_hand_qty": inventory.on_hand_qty,
        "safety_stock": inventory.safety_stock,
        "requested_qty": _STOCKOUT_REQUESTED_QTY,
        "sla_minutes_remaining": _STOCKOUT_SLA_MINUTES,
    }
    await _append_chaos_log(
        session,
        incident=incident,
        correlation_id=f"{_CHAOS_CORRELATION_PREFIX}inc05-stockout-sla",
        level="ERROR",
        event="allocation.stockout",
        message="Chaos Lab injected a Chennai stockout with expedited SLA risk",
        context=context,
    )

    return ChaosTriggerResponse(
        scenario_id="INC-05",
        incident_id=incident.id,
        incident_key=incident.incident_key,
        summary="Chennai stock is below safety stock and an expedited order is backordered.",
        details=context,
    )


async def _load_scenario_incident(
    session: AsyncSession,
    scenario_code: str,
) -> Incident:
    """Lock and return the seeded incident for one scenario."""
    incident = (
        await session.execute(
            select(Incident)
            .where(Incident.scenario_code == scenario_code)
            .order_by(Incident.incident_key)
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if incident is None:
        raise NotFoundError(
            "Baseline incident for this scenario was not found. Run the seed script.",
            details={"scenario_code": scenario_code},
        )
    return incident


async def _load_warehouse(session: AsyncSession, code: str) -> Warehouse:
    warehouse = (
        await session.execute(select(Warehouse).where(Warehouse.code == code))
    ).scalar_one_or_none()
    if warehouse is None:
        raise NotFoundError(
            "Baseline warehouse was not found. Run the seed script.",
            details={"warehouse_code": code},
        )
    return warehouse


async def _load_sku(session: AsyncSession, sku_code: str) -> Sku:
    sku = (await session.execute(select(Sku).where(Sku.sku_code == sku_code))).scalar_one_or_none()
    if sku is None:
        raise NotFoundError(
            "Baseline SKU was not found. Run the seed script.",
            details={"sku_code": sku_code},
        )
    return sku


async def _lock_inventory(
    session: AsyncSession,
    *,
    warehouse_id: UUID,
    sku_ids: list[UUID],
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


def _open_incident(incident: Incident, now: datetime, sla_minutes: int) -> None:
    incident.status = "OPEN"
    incident.resolved_at = None
    incident.sla_due_at = now + timedelta(minutes=sla_minutes)


async def _append_chaos_log(
    session: AsyncSession,
    *,
    incident: Incident,
    correlation_id: str,
    level: LogLevel,
    event: str,
    message: str,
    context: dict[str, Any],
) -> None:
    """Append one idempotent, redacted correlated incident log row."""
    await incident_service.emit_incident_log(
        session,
        incident=incident,
        correlation_id=correlation_id,
        service="chaos-lab",
        level=level,
        event=event,
        message=message,
        context=context,
        dedupe=True,
    )


async def _delete_chaos_orders(session: AsyncSession) -> int:
    """Delete INC-01/INC-05 orders and any orders replayed from chaos DLQ rows."""
    return await _delete_orders_matching(
        session,
        order_numbers=(_STOCKOUT_ORDER_NUMBER, *_INC01_ORDER_NUMBERS),
        external_refs=(
            *_CHAOS_DLQ_EXTERNAL_REFS,
            _STOCKOUT_EXTERNAL_REF,
            *_INC01_EXTERNAL_REFS,
        ),
    )


async def _delete_orders_matching(
    session: AsyncSession,
    *,
    order_numbers: tuple[str, ...],
    external_refs: tuple[str, ...],
) -> int:
    """Delete orders matching either the numbers or external references."""
    orders = (
        (
            await session.execute(
                select(Order)
                .where(
                    Order.order_number.in_(order_numbers)
                    | Order.external_order_ref.in_(external_refs)
                )
                .order_by(Order.id)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if not orders:
        return 0

    order_ids = [order.id for order in orders]
    matched_numbers = [order.order_number for order in orders]
    await session.execute(
        delete(InventoryLedger).where(InventoryLedger.reference_id.in_(matched_numbers))
    )
    await session.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
    await session.execute(delete(Order).where(Order.id.in_(order_ids)))
    return len(orders)


async def _restore_negative_atp_order(session: AsyncSession, now: datetime) -> None:
    """Restore the INC-02 order to its baseline ALLOCATED state."""
    order = (
        await session.execute(
            select(Order).where(Order.order_number == _NEGATIVE_ATP_ORDER_NUMBER).with_for_update()
        )
    ).scalar_one_or_none()
    if order is None:
        return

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
    for item in items:
        item.allocated_qty = item.ordered_qty
    order.status = "ALLOCATED"
    order.updated_at = now


async def _restore_inventory(session: AsyncSession, now: datetime) -> int:
    """Restore the Chennai rows mutated by INC-01, INC-02, and INC-05."""
    warehouse = await _load_warehouse(session, _STOCKOUT_WAREHOUSE_CODE)
    inventory_rows = (
        (
            await session.execute(
                select(Inventory)
                .where(Inventory.warehouse_id == warehouse.id)
                .order_by(Inventory.warehouse_id, Inventory.sku_id)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    sku_by_id = {
        sku.id: sku
        for sku in (
            await session.execute(
                select(Sku).where(Sku.id.in_([row.sku_id for row in inventory_rows]))
            )
        )
        .scalars()
        .all()
    }
    open_allocations = {
        sku_id: int(total)
        for sku_id, total in (
            await session.execute(
                select(
                    OrderItem.sku_id,
                    func.coalesce(func.sum(OrderItem.allocated_qty), 0),
                )
                .join(Order, Order.id == OrderItem.order_id)
                .where(
                    Order.assigned_warehouse_id == warehouse.id,
                    Order.status.in_(("ALLOCATING", "ALLOCATED")),
                )
                .group_by(OrderItem.sku_id)
            )
        ).all()
    }

    restored = 0
    for inventory in inventory_rows:
        sku = sku_by_id.get(inventory.sku_id)
        if sku is None:
            continue
        should_restore_allocation = sku.sku_code in _RESET_ALLOCATION_SKUS
        should_restore_stockout = sku.sku_code == _STOCKOUT_SKU_CODE
        if not should_restore_allocation and not should_restore_stockout:
            continue

        if should_restore_allocation or should_restore_stockout:
            inventory.allocated_qty = open_allocations.get(inventory.sku_id, 0)
        if should_restore_stockout:
            inventory.on_hand_qty = _STOCKOUT_BASELINE_ON_HAND
        inventory.version = 1
        inventory.updated_at = now
        restored += 1
    return restored


def _rowcount(result: object) -> int:
    """Return a non-negative DELETE row count across SQLAlchemy result types."""
    rowcount = getattr(result, "rowcount", 0)
    return max(int(rowcount), 0)
