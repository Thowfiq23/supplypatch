"""Typed remediation handlers for the five allowlisted SupplyPatch actions.

The LLM never produces SQL. It selects an :class:`ActionType`, and this module
compiles the matching action into parameterized SQLAlchemy statements. Every
handler receives the caller's :class:`~sqlalchemy.ext.asyncio.AsyncSession`; the
dry-run executor opens a ``SAVEPOINT`` around the handler and always rolls it
back, so a handler can perform the real mutations needed to compute an accurate
``after_snapshot`` without committing anything.

``RELEASE_STALE_LOCK_AND_REQUEUE`` is the one exception during ``dry_run=True``:
the Chaos Lab lock holder would block the very row locks the handler needs, so
the handler projects the requeue result from committed reads and reports the
blocking PID without terminating the managed session.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError, ValidationError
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
    Warehouse,
)
from app.schemas.common import ActionType, JsonValue
from app.schemas.triage import ProposedRemediation
from app.services import chaos_locks

__all__ = [
    "MAX_REMEDIATION_TARGETS",
    "REMEDIATION_HANDLERS",
    "HandlerContext",
    "HandlerResult",
    "RemediationHandler",
    "get_remediation_handler",
    "run_remediation_handler",
]

logger = get_logger(__name__)

MAX_REMEDIATION_TARGETS: Final = 25
_MAX_SCOPE_ROWS: Final = 25
_DEFAULT_REPLAY_SLA_HOURS: Final = 4
_IDENTIFIER_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_ORDER_NUMBER_PATTERN: Final = re.compile(r"^ORD-[A-Za-z0-9-]{1,36}$", re.IGNORECASE)

_INDEX_RECOMMENDATION: Final = (
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ledger_wh_sku_created_covering "
    "ON inventory_ledger (warehouse_id, sku_id, created_at DESC) "
    "INCLUDE (delta_on_hand, delta_allocated);"
)
_KEYSET_PAGINATION_RECOMMENDATION: Final = (
    "Replace OFFSET paging with keyset paging: "
    "WHERE (created_at, id) < (:cursor_created_at, :cursor_id) "
    "ORDER BY created_at DESC, id DESC LIMIT :limit;"
)

_NUMBER_WORDS: Final[dict[str, int]] = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


@dataclass(frozen=True, slots=True)
class HandlerContext:
    """Everything a typed remediation handler may use to compute its patch."""

    incident: Incident
    triage_run_id: UUID
    remediation: ProposedRemediation
    diagnostic_results: Mapping[str, Any] | None
    blast_radius: Mapping[str, Any] | None
    dry_run: bool
    now: datetime

    def __post_init__(self) -> None:
        if self.now.tzinfo is None or self.now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")


@dataclass(frozen=True, slots=True)
class HandlerResult:
    """Snapshots and row counts returned by one typed handler execution."""

    before_snapshot: dict[str, JsonValue]
    after_snapshot: dict[str, JsonValue]
    rows_affected: int
    sql_summary: str

    def __post_init__(self) -> None:
        if self.rows_affected < 0:
            raise ValueError("rows_affected must be non-negative")
        if not self.sql_summary.strip():
            raise ValueError("sql_summary must not be blank")


type RemediationHandler = Callable[[AsyncSession, HandlerContext], Awaitable[HandlerResult]]


# ---------------------------------------------------------------------------
# Public registry
# ---------------------------------------------------------------------------


def get_remediation_handler(action_type: ActionType) -> RemediationHandler:
    """Return the handler for one action, rejecting manual escalation."""
    if action_type == "MANUAL_ESCALATION_ONLY":
        raise ValidationError(
            "MANUAL_ESCALATION_ONLY does not support an automated dry-run.",
            details={"action_type": action_type},
        )
    handler = REMEDIATION_HANDLERS.get(action_type)
    if handler is None:
        raise ValidationError(
            "No remediation handler is registered for this action.",
            details={"action_type": action_type},
        )
    return handler


async def run_remediation_handler(
    session: AsyncSession,
    context: HandlerContext,
) -> HandlerResult:
    """Dispatch one remediation action through its typed handler."""
    handler = get_remediation_handler(context.remediation.action_type)
    return await handler(session, context)


# ---------------------------------------------------------------------------
# INC-01: RELEASE_STALE_LOCK_AND_REQUEUE
# ---------------------------------------------------------------------------


async def _release_stale_lock_and_requeue(
    session: AsyncSession,
    context: HandlerContext,
) -> HandlerResult:
    """Requeue stuck allocation orders after releasing managed lock holders."""
    targets = _normalized_targets(context)
    parameters = context.remediation.parameters
    order_numbers = _order_number_targets(targets)
    warehouses = await _warehouses_matching_codes(session, targets)
    skus = await _skus_matching_codes(session, targets)
    all_locks = list(chaos_locks.list_lock_snapshots())
    matching_locks = [
        snapshot
        for snapshot in all_locks
        if snapshot.key in targets
        or snapshot.warehouse_code in targets
        or snapshot.sku_code in targets
    ]

    statement = select(Order).where(Order.status == "ALLOCATING")
    if order_numbers:
        statement = statement.where(Order.order_number.in_(order_numbers))
    else:
        warehouse_codes = {warehouse.code for warehouse in warehouses}
        sku_codes = {sku.sku_code for sku in skus}
        warehouse_parameter = _param_str(parameters, "warehouse_code")
        sku_parameter = _param_str(parameters, "sku_code")
        if warehouse_parameter is not None:
            warehouse_codes.add(warehouse_parameter)
        if sku_parameter is not None:
            sku_codes.add(sku_parameter)
        warehouse_codes.update(snapshot.warehouse_code for snapshot in matching_locks)
        sku_codes.update(snapshot.sku_code for snapshot in matching_locks)
        if warehouse_codes:
            statement = statement.where(
                Order.assigned_warehouse_id.in_(
                    select(Warehouse.id).where(Warehouse.code.in_(warehouse_codes))
                )
            )
        if sku_codes:
            statement = statement.where(
                Order.id.in_(
                    select(OrderItem.order_id)
                    .join(Sku, Sku.id == OrderItem.sku_id)
                    .where(Sku.sku_code.in_(sku_codes))
                )
            )
        if not warehouse_codes and not sku_codes:
            evidence_orders = _evidence_strings(context, "order_number")
            if evidence_orders:
                statement = statement.where(Order.order_number.in_(evidence_orders))

    statement = statement.order_by(Order.sla_due_at, Order.order_number).limit(
        MAX_REMEDIATION_TARGETS
    )
    if not context.dry_run:
        statement = statement.with_for_update()
    orders = list((await session.execute(statement)).scalars().all())

    if not orders and not matching_locks:
        raise ConflictError(
            "No stale managed lock or stuck ALLOCATING order matched the remediation targets.",
            details={"target_ids": list(targets)},
        )

    items_by_order = await _load_items_by_order(
        session,
        [order.id for order in orders],
        lock=not context.dry_run,
    )
    sku_ids = {item.sku_id for items in items_by_order.values() for item in items}
    skus_by_id = await _load_skus_by_id(session, sku_ids)
    warehouse_ids = {
        order.assigned_warehouse_id for order in orders if order.assigned_warehouse_id is not None
    }
    warehouses_by_id = await _load_warehouses_by_id(session, warehouse_ids)
    inventory_rows = await _load_inventory_rows(
        session,
        warehouse_ids=warehouse_ids,
        sku_ids=sku_ids,
        lock=False,
    )

    released_snapshots: list[chaos_locks.LockSnapshot] = []
    if not context.dry_run:
        positions = {
            (
                warehouses_by_id[inventory.warehouse_id].code,
                skus_by_id[inventory.sku_id].sku_code,
            )
            for inventory in inventory_rows
            if inventory.warehouse_id in warehouses_by_id and inventory.sku_id in skus_by_id
        }
        for snapshot in list(chaos_locks.list_lock_snapshots()):
            if (
                snapshot in matching_locks
                or (
                    snapshot.warehouse_code,
                    snapshot.sku_code,
                )
                in positions
            ):
                released = await chaos_locks.release_lock(
                    snapshot.key,
                    reason="remediation_apply",
                )
                if released is not None:
                    released_snapshots.append(released)
        # The registry changed after the read; acquire the inventory row locks now.
        inventory_rows = await _load_inventory_rows(
            session,
            warehouse_ids=warehouse_ids,
            sku_ids=sku_ids,
            lock=True,
        )

    inventory_by_position = {
        (inventory.warehouse_id, inventory.sku_id): inventory for inventory in inventory_rows
    }
    projected_allocated = {inventory.id: inventory.allocated_qty for inventory in inventory_rows}

    before_orders = [
        _order_snapshot(
            order,
            warehouse_code=_warehouse_code(warehouses_by_id, order.assigned_warehouse_id),
            items=items_by_order.get(order.id, []),
            skus_by_id=skus_by_id,
        )
        for order in orders
    ]
    before_inventory = [
        _inventory_snapshot(
            inventory,
            warehouse_code=_warehouse_code(warehouses_by_id, inventory.warehouse_id),
            sku_code=_sku_code(skus_by_id, inventory.sku_id),
        )
        for inventory in inventory_rows
    ]

    after_orders: list[dict[str, JsonValue]] = []
    changed_orders = 0
    allocated_ledger_rows = 0
    changed_inventory_ids: set[UUID] = set()

    for order in orders:
        items = items_by_order.get(order.id, [])
        can_allocate = bool(items) and all(
            _position_inventory(inventory_by_position, order, item) is not None
            and _projected_atp(
                cast(Inventory, _position_inventory(inventory_by_position, order, item)),
                projected_allocated,
            )
            >= item.ordered_qty
            for item in items
        )
        target_status = "ALLOCATED" if can_allocate else "BACKORDERED"
        if can_allocate:
            for item in items:
                inventory = cast(
                    Inventory,
                    _position_inventory(inventory_by_position, order, item),
                )
                projected_allocated[inventory.id] += item.ordered_qty
                changed_inventory_ids.add(inventory.id)
                allocated_ledger_rows += 1
                if not context.dry_run:
                    inventory.allocated_qty += item.ordered_qty
                    inventory.version += 1
                    inventory.updated_at = context.now
                    item.allocated_qty = item.ordered_qty
                    session.add(
                        InventoryLedger(
                            warehouse_id=inventory.warehouse_id,
                            sku_id=inventory.sku_id,
                            delta_on_hand=0,
                            delta_allocated=item.ordered_qty,
                            reason_code="PATCH_REQUEUE",
                            reference_id=order.order_number,
                            created_at=context.now,
                        )
                    )
        if target_status != order.status:
            changed_orders += 1
        if not context.dry_run:
            order.status = target_status
            order.updated_at = context.now
        after_orders.append(
            _order_snapshot(
                order,
                warehouse_code=_warehouse_code(
                    warehouses_by_id,
                    order.assigned_warehouse_id,
                ),
                items=items,
                skus_by_id=skus_by_id,
                status_override=target_status,
                item_allocation_override=(
                    {item.id: item.ordered_qty for item in items}
                    if can_allocate
                    else {item.id: 0 for item in items}
                ),
            )
        )

    after_inventory = [
        _inventory_snapshot(
            inventory,
            warehouse_code=_warehouse_code(warehouses_by_id, inventory.warehouse_id),
            sku_code=_sku_code(skus_by_id, inventory.sku_id),
            allocated_override=(projected_allocated[inventory.id] if context.dry_run else None),
        )
        for inventory in inventory_rows
    ]

    if not context.dry_run and released_snapshots:
        logger.info(
            "remediation.lock_released",
            incident_id=str(context.incident.id),
            released_pids=[snapshot.blocking_pid for snapshot in released_snapshots],
            order_count=len(orders),
        )

    release_summary = (
        "dry-run projection; managed lock sessions are not terminated"
        if context.dry_run
        else f"released {len(released_snapshots)} managed lock holder(s)"
    )
    rows_affected = changed_orders + len(changed_inventory_ids) + allocated_ledger_rows
    return HandlerResult(
        before_snapshot=_json_object(
            {
                "action_type": "RELEASE_STALE_LOCK_AND_REQUEUE",
                "incident_key": context.incident.incident_key,
                "active_locks": [
                    _lock_snapshot(snapshot) for snapshot in (matching_locks or all_locks)
                ],
                "orders": before_orders,
                "inventory": before_inventory,
            }
        ),
        after_snapshot=_json_object(
            {
                "action_type": "RELEASE_STALE_LOCK_AND_REQUEUE",
                "incident_key": context.incident.incident_key,
                "lock_release_executed": not context.dry_run,
                "released_blocking_pids": [
                    snapshot.blocking_pid for snapshot in released_snapshots
                ],
                "orders": after_orders,
                "inventory": after_inventory,
            }
        ),
        rows_affected=rows_affected,
        sql_summary=(
            "RELEASE_STALE_LOCK_AND_REQUEUE: "
            f"{release_summary}; requeued {len(orders)} ALLOCATING order(s) "
            f"({sum(1 for row in after_orders if row['status'] == 'ALLOCATED')} ALLOCATED, "
            f"{sum(1 for row in after_orders if row['status'] == 'BACKORDERED')} BACKORDERED); "
            "inventory allocated_qty increases only for fully available orders."
        ),
    )


# ---------------------------------------------------------------------------
# INC-02: RECONCILE_ALLOCATED_INVENTORY
# ---------------------------------------------------------------------------


async def _reconcile_allocated_inventory(
    session: AsyncSession,
    context: HandlerContext,
) -> HandlerResult:
    """Recompute ``inventory.allocated_qty`` from active order items."""
    targets = _normalized_targets(context)
    inventory_rows = await _resolve_reconcile_inventory(session, context, targets)
    true_allocations = await _true_open_allocations(
        session,
        warehouse_ids={inventory.warehouse_id for inventory in inventory_rows},
    )

    drifted: list[tuple[Inventory, int]] = []
    for inventory in inventory_rows:
        true_allocated = true_allocations.get(
            (inventory.warehouse_id, inventory.sku_id),
            0,
        )
        if inventory.allocated_qty != true_allocated:
            drifted.append((inventory, true_allocated))
    if not drifted:
        raise ConflictError(
            "No allocated-quantity drift matched the remediation targets.",
            details={"target_ids": list(targets)},
        )

    warehouse_ids = {inventory.warehouse_id for inventory, _ in drifted}
    sku_ids = {inventory.sku_id for inventory, _ in drifted}
    warehouses_by_id = await _load_warehouses_by_id(session, warehouse_ids)
    skus_by_id = await _load_skus_by_id(session, sku_ids)

    before_rows: list[dict[str, JsonValue]] = []
    after_rows: list[dict[str, JsonValue]] = []
    ledger_rows = 0
    for inventory, true_allocated in drifted:
        warehouse_code = _warehouse_code(warehouses_by_id, inventory.warehouse_id)
        sku_code = _sku_code(skus_by_id, inventory.sku_id)
        before_rows.append(
            {
                "inventory_id": str(inventory.id),
                "warehouse_code": warehouse_code,
                "sku_code": sku_code,
                "on_hand_qty": inventory.on_hand_qty,
                "recorded_allocated": inventory.allocated_qty,
                "true_open_allocated": true_allocated,
                "available_to_promise": inventory.on_hand_qty - inventory.allocated_qty,
            }
        )
        delta = true_allocated - inventory.allocated_qty
        inventory.allocated_qty = true_allocated
        inventory.version += 1
        inventory.updated_at = context.now
        session.add(
            InventoryLedger(
                warehouse_id=inventory.warehouse_id,
                sku_id=inventory.sku_id,
                delta_on_hand=0,
                delta_allocated=delta,
                reason_code="PATCH_RECONCILE",
                reference_id=context.incident.incident_key,
                created_at=context.now,
            )
        )
        ledger_rows += 1
        after_rows.append(
            {
                "inventory_id": str(inventory.id),
                "warehouse_code": warehouse_code,
                "sku_code": sku_code,
                "on_hand_qty": inventory.on_hand_qty,
                "recorded_allocated": true_allocated,
                "true_open_allocated": true_allocated,
                "available_to_promise": inventory.on_hand_qty - true_allocated,
            }
        )

    return HandlerResult(
        before_snapshot=_json_object(
            {
                "action_type": "RECONCILE_ALLOCATED_INVENTORY",
                "incident_key": context.incident.incident_key,
                "inventory": before_rows,
            }
        ),
        after_snapshot=_json_object(
            {
                "action_type": "RECONCILE_ALLOCATED_INVENTORY",
                "incident_key": context.incident.incident_key,
                "inventory": after_rows,
                "ledger_reason_code": "PATCH_RECONCILE",
            }
        ),
        rows_affected=len(drifted) + ledger_rows,
        sql_summary=(
            "RECONCILE_ALLOCATED_INVENTORY: recomputed allocated_qty for "
            f"{len(drifted)} inventory row(s) from active ALLOCATING/ALLOCATED order items "
            "and appended one PATCH_RECONCILE inventory_ledger row per position."
        ),
    )


# ---------------------------------------------------------------------------
# INC-03: PATCH_AND_REPLAY_DLQ
# ---------------------------------------------------------------------------


class _DlqItemPayload(BaseModel):
    """Validated partner line item after deterministic repair."""

    model_config = ConfigDict(extra="ignore")

    sku_code: str = Field(min_length=1, max_length=32)
    quantity: int = Field(gt=0)


class _DlqOrderPayload(BaseModel):
    """Validated partner order payload after deterministic repair."""

    model_config = ConfigDict(extra="ignore")

    order_number: str = Field(min_length=1, max_length=40)
    external_order_ref: str = Field(min_length=1, max_length=80)
    customer_name: str = Field(min_length=1, max_length=120)
    ship_to_city: str = Field(min_length=1, max_length=80)
    items: list[_DlqItemPayload] = Field(min_length=1)


async def _patch_and_replay_dlq(
    session: AsyncSession,
    context: HandlerContext,
) -> HandlerResult:
    """Repair failed partner payloads and replay them idempotently.

    Entries that still need an operator-supplied value (for example an unknown
    ``sku_code`` or a missing ``ship_to_city``) are reported as ``SKIPPED`` and
    left untouched. The remaining payloads are patched, validated, and replayed
    through the same idempotent order path. When no matched payload can be
    repaired deterministically the handler fails instead of issuing an empty
    approval token.
    """
    targets = _normalized_targets(context)
    entries = await _resolve_dlq_entries(session, context, targets)
    if not entries:
        raise ConflictError(
            "No FAILED DLQ entry matched the remediation targets.",
            details={"target_ids": list(targets)},
        )

    before_rows = [_dlq_snapshot(entry) for entry in entries]
    planned: list[tuple[IntegrationDlq, _DlqOrderPayload]] = []
    skipped: list[dict[str, JsonValue]] = []
    for entry in entries:
        try:
            payload = await _build_patched_payload(session, entry, context)
        except ValidationError as exc:
            skipped.append(
                {
                    "dlq_id": str(entry.id),
                    "idempotency_key": entry.idempotency_key,
                    "status": "SKIPPED_REQUIRES_OPERATOR_INPUT",
                    "reason": exc.message,
                    "details": _json(exc.details),
                }
            )
            continue
        planned.append((entry, payload))

    if not planned:
        raise ValidationError(
            "No matched DLQ payload can be repaired without additional operator input.",
            details={"unrepairable_entries": skipped},
        )

    after_rows: list[dict[str, JsonValue]] = []
    rows_affected = 0
    for entry, payload in planned:
        order, created = await _replay_dlq_order(session, payload, context)

        entry.patched_payload = payload.model_dump(mode="json")
        entry.status = "REPLAYED"
        entry.replayed_order_id = order.id
        entry.replayed_at = context.now
        rows_affected += 1 + (1 if created else 0)
        after_rows.append(
            {
                "dlq_id": str(entry.id),
                "idempotency_key": entry.idempotency_key,
                "status": entry.status,
                "error_code": entry.error_code,
                "patched_payload": _json(entry.patched_payload),
                "replayed_order_id": str(order.id),
                "replayed_order_number": order.order_number,
                "replayed_order_status": order.status,
                "order_created": created,
            }
        )

    return HandlerResult(
        before_snapshot=_json_object(
            {
                "action_type": "PATCH_AND_REPLAY_DLQ",
                "incident_key": context.incident.incident_key,
                "dlq_entries": before_rows,
            }
        ),
        after_snapshot=_json_object(
            {
                "action_type": "PATCH_AND_REPLAY_DLQ",
                "incident_key": context.incident.incident_key,
                "dlq_entries": after_rows,
                "skipped_entries": skipped,
            }
        ),
        rows_affected=rows_affected,
        sql_summary=(
            "PATCH_AND_REPLAY_DLQ: validated, patched, and replayed "
            f"{len(planned)} DLQ payload(s) through the idempotent order path; "
            f"{len(skipped)} unrepairable payload(s) were skipped and left untouched "
            "for operator correction."
        ),
    )


# ---------------------------------------------------------------------------
# INC-04: CLEAR_STALLED_BATCH_AND_INDEX_ADVICE
# ---------------------------------------------------------------------------


async def _clear_stalled_batch_and_index_advice(
    session: AsyncSession,
    context: HandlerContext,
) -> HandlerResult:
    """Record a batch-clear audit event plus deterministic index advice."""
    targets = _normalized_targets(context)
    parameters = context.remediation.parameters
    parameter_job_name = _param_str(parameters, "batch_job", "job_name")
    evidence_job_names = _evidence_strings(context, "job_name")
    job_name = (
        parameter_job_name
        or (evidence_job_names[0] if evidence_job_names else None)
        or "dispatch-monitor"
    )
    if not _IDENTIFIER_PATTERN.fullmatch(job_name):
        raise ValidationError(
            "batch_job must be a valid identifier.",
            details={"field": "batch_job"},
        )
    missed_cycles = _param_int(parameters, "missed_cycles") or _evidence_int(
        context,
        "missed_cycles",
    )
    missed_cycles = max(missed_cycles or 0, 0)

    existing = (
        await session.execute(
            select(IncidentLog)
            .where(
                IncidentLog.incident_id == context.incident.id,
                IncidentLog.event == "batch.dispatch.cleared",
            )
            .order_by(IncidentLog.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    context_json: dict[str, Any] = {
        "job_name": job_name,
        "missed_cycles": missed_cycles,
        "query_fingerprint": _evidence_strings(context, "query_fingerprint")[:1]
        or ["batch-dispatch-wildcard-scan"],
        "index_recommendation": _INDEX_RECOMMENDATION,
        "keyset_pagination": _KEYSET_PAGINATION_RECOMMENDATION,
        "advised_tables": list(targets),
    }
    before_snapshot = _json_object(
        {
            "action_type": "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
            "incident_key": context.incident.incident_key,
            "job_name": job_name,
            "already_cleared": existing is not None,
            "existing_clear_log_id": str(existing.id) if existing is not None else None,
        }
    )

    if existing is not None:
        return HandlerResult(
            before_snapshot=before_snapshot,
            after_snapshot=before_snapshot,
            rows_affected=0,
            sql_summary=(
                "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE: the batch job already has a "
                "clear/requeue audit entry; no duplicate row was written."
            ),
        )

    log = IncidentLog(
        incident_id=context.incident.id,
        correlation_id=context.incident.correlation_id,
        service="patch-executor",
        level="INFO",
        event="batch.dispatch.cleared",
        message=(
            f"Batch job {job_name} marked clean and requeued; index and keyset "
            "pagination recommendations recorded."
        ),
        context_json=context_json,
        created_at=context.now,
    )
    session.add(log)
    await session.flush()

    return HandlerResult(
        before_snapshot=before_snapshot,
        after_snapshot=_json_object(
            {
                "action_type": "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
                "incident_key": context.incident.incident_key,
                "job_name": job_name,
                "already_cleared": False,
                "cleared_log_id": str(log.id),
                "index_recommendation": _INDEX_RECOMMENDATION,
                "keyset_pagination": _KEYSET_PAGINATION_RECOMMENDATION,
            }
        ),
        rows_affected=1,
        sql_summary=(
            "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE: inserted one "
            "incident_logs('batch.dispatch.cleared') audit row with the composite "
            "index and keyset pagination recommendations; no schema DDL was executed."
        ),
    )


# ---------------------------------------------------------------------------
# INC-05: REROUTE_ORDER_WAREHOUSE
# ---------------------------------------------------------------------------


async def _reroute_order_warehouse(
    session: AsyncSession,
    context: HandlerContext,
) -> HandlerResult:
    """Move under-served orders to the highest-ATP active warehouse."""
    targets = _normalized_targets(context)
    parameters = context.remediation.parameters
    order_numbers = _order_number_targets(targets)
    if not order_numbers:
        order_numbers = _evidence_strings(context, "order_number")
    if not order_numbers:
        raise ConflictError(
            "REROUTE_ORDER_WAREHOUSE requires at least one order target.",
            details={"target_ids": list(targets)},
        )

    orders = await _load_orders_by_number(session, order_numbers, lock=True)
    if not orders:
        raise NotFoundError(
            "No order matched the remediation targets.",
            details={"order_numbers": list(order_numbers)},
        )

    before_rows: list[dict[str, JsonValue]] = []
    after_rows: list[dict[str, JsonValue]] = []
    rows_affected = 0

    for order in orders:
        items = await _load_items_for_order(session, order.id, lock=True)
        skus_by_id = await _load_skus_by_id(
            session,
            {item.sku_id for item in items},
        )
        if not items:
            raise ConflictError(
                "Order has no line items to reroute.",
                details={"order_number": order.order_number},
            )

        source_warehouse_id = order.assigned_warehouse_id
        warehouses_by_id = await _load_warehouses_by_id(
            session,
            {source_warehouse_id} if source_warehouse_id is not None else set(),
        )
        source_code = _warehouse_code(warehouses_by_id, source_warehouse_id)
        before_rows.append(
            _order_snapshot(
                order,
                warehouse_code=source_code,
                items=items,
                skus_by_id=skus_by_id,
            )
        )

        source_inventory = await _load_inventory_rows(
            session,
            warehouse_ids={source_warehouse_id} if source_warehouse_id is not None else set(),
            sku_ids={item.sku_id for item in items},
            lock=True,
        )
        source_by_sku = {inventory.sku_id: inventory for inventory in source_inventory}
        released_rows = _release_order_allocations(
            session,
            order=order,
            items=items,
            inventory_by_sku=source_by_sku,
            now=context.now,
            reason_code="PATCH_REROUTE_RELEASE",
        )
        rows_affected += released_rows

        candidate_warehouses = await _candidate_warehouses(
            session,
            source_warehouse_id=source_warehouse_id,
            target_code=_param_str(parameters, "target_warehouse_code"),
        )
        if not candidate_warehouses:
            raise ConflictError(
                "No active alternative warehouse is available for the reroute.",
                details={"order_number": order.order_number},
            )

        candidate_ids = {warehouse.id for warehouse in candidate_warehouses}
        candidate_inventory = await _load_inventory_rows(
            session,
            warehouse_ids=candidate_ids,
            sku_ids={item.sku_id for item in items},
            lock=True,
        )
        inventory_by_position = {
            (inventory.warehouse_id, inventory.sku_id): inventory
            for inventory in candidate_inventory
        }
        selected = _select_reroute_warehouse(
            candidate_warehouses,
            items=items,
            inventory_by_position=inventory_by_position,
        )
        if selected is None:
            raise ConflictError(
                "No active warehouse has the inventory rows required for the reroute.",
                details={"order_number": order.order_number},
            )

        target_inventory = {
            item.sku_id: inventory_by_position.get((selected.id, item.sku_id)) for item in items
        }
        can_allocate = all(
            inventory is not None
            and inventory.on_hand_qty - inventory.allocated_qty >= item.ordered_qty
            for item in items
            for inventory in (target_inventory[item.sku_id],)
        )
        target_status = "ALLOCATED" if can_allocate else "BACKORDERED"
        order.assigned_warehouse_id = selected.id
        order.status = target_status
        order.updated_at = context.now

        if can_allocate:
            for item in items:
                inventory = cast(Inventory, target_inventory[item.sku_id])
                inventory.allocated_qty += item.ordered_qty
                inventory.version += 1
                inventory.updated_at = context.now
                item.allocated_qty = item.ordered_qty
                session.add(
                    InventoryLedger(
                        warehouse_id=selected.id,
                        sku_id=item.sku_id,
                        delta_on_hand=0,
                        delta_allocated=item.ordered_qty,
                        reason_code="PATCH_REROUTE",
                        reference_id=order.order_number,
                        created_at=context.now,
                    )
                )
                rows_affected += 1
        else:
            for item in items:
                item.allocated_qty = 0

        rows_affected += 1
        warehouses_by_id[selected.id] = selected
        after_rows.append(
            _order_snapshot(
                order,
                warehouse_code=selected.code,
                items=items,
                skus_by_id=skus_by_id,
            )
        )

    return HandlerResult(
        before_snapshot=_json_object(
            {
                "action_type": "REROUTE_ORDER_WAREHOUSE",
                "incident_key": context.incident.incident_key,
                "orders": before_rows,
            }
        ),
        after_snapshot=_json_object(
            {
                "action_type": "REROUTE_ORDER_WAREHOUSE",
                "incident_key": context.incident.incident_key,
                "orders": after_rows,
            }
        ),
        rows_affected=rows_affected,
        sql_summary=(
            "REROUTE_ORDER_WAREHOUSE: released prior allocations, selected the active "
            f"warehouse with the highest available-to-promise for {len(orders)} order(s), "
            "reassigned the order, and allocated stock when every line fit."
        ),
    )


# ---------------------------------------------------------------------------
# Handler registry
# ---------------------------------------------------------------------------


REMEDIATION_HANDLERS: Final[dict[ActionType, RemediationHandler]] = {
    "RELEASE_STALE_LOCK_AND_REQUEUE": _release_stale_lock_and_requeue,
    "RECONCILE_ALLOCATED_INVENTORY": _reconcile_allocated_inventory,
    "PATCH_AND_REPLAY_DLQ": _patch_and_replay_dlq,
    "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE": _clear_stalled_batch_and_index_advice,
    "REROUTE_ORDER_WAREHOUSE": _reroute_order_warehouse,
}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _normalized_targets(context: HandlerContext) -> tuple[str, ...]:
    """Normalize and bound the plan targets before any database work."""
    targets: list[str] = []
    for raw_target in context.remediation.target_ids:
        target = raw_target.strip()
        if not target:
            raise ValidationError(
                "Remediation target_ids must not contain blank values.",
                details={"field": "target_ids"},
            )
        if not _IDENTIFIER_PATTERN.fullmatch(target):
            raise ValidationError(
                "Remediation target_ids contain an invalid identifier.",
                details={"target_id": target},
            )
        if target not in targets:
            targets.append(target)
    if not targets:
        raise ValidationError(
            "Remediation target_ids must not be empty.",
            details={"field": "target_ids"},
        )
    if len(targets) > MAX_REMEDIATION_TARGETS:
        raise ValidationError(
            f"Remediation targets exceed the {MAX_REMEDIATION_TARGETS}-target safety limit.",
            details={"target_count": len(targets)},
        )
    return tuple(targets)


def _order_number_targets(targets: Sequence[str]) -> list[str]:
    """Return target tokens shaped like order numbers."""
    return [target for target in targets if _ORDER_NUMBER_PATTERN.fullmatch(target)]


def _param_str(
    parameters: Mapping[str, str | int | float | bool],
    *names: str,
) -> str | None:
    """Return the first non-blank string parameter among ``names``."""
    for name in names:
        value = parameters.get(name)
        if isinstance(value, str):
            normalized = value.strip()
            if normalized:
                return normalized
    return None


def _param_int(
    parameters: Mapping[str, str | int | float | bool],
    *names: str,
) -> int | None:
    """Return the first integer parameter among ``names``, if any."""
    for name in names:
        value = parameters.get(name)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                continue
    return None


def _evidence_rows(context: HandlerContext) -> list[Mapping[str, Any]]:
    """Return successful diagnostic rows from the persisted triage report."""
    report = context.diagnostic_results
    if not isinstance(report, Mapping):
        return []
    queries = report.get("queries")
    if not isinstance(queries, list):
        return []
    rows: list[Mapping[str, Any]] = []
    for query in queries:
        if not isinstance(query, Mapping) or query.get("status") != "ok":
            continue
        result = query.get("result")
        if not isinstance(result, Mapping):
            continue
        query_rows = result.get("rows")
        if not isinstance(query_rows, list):
            continue
        rows.extend(row for row in query_rows if isinstance(row, Mapping))
    return rows


def _evidence_strings(context: HandlerContext, *keys: str) -> list[str]:
    """Return unique non-blank evidence strings for the given row keys."""
    values: list[str] = []
    for row in _evidence_rows(context):
        for key in keys:
            value = row.get(key)
            if isinstance(value, str):
                normalized = value.strip()
                if normalized and normalized not in values:
                    values.append(normalized)
    return values[:_MAX_SCOPE_ROWS]


def _evidence_int(context: HandlerContext, key: str) -> int | None:
    """Return the first integer-like evidence value for ``key``."""
    for row in _evidence_rows(context):
        value = row.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                continue
    return None


def _uuid_values(values: Sequence[str]) -> list[UUID]:
    """Parse UUID-shaped strings, ignoring non-UUID identifiers."""
    parsed: list[UUID] = []
    for value in values:
        try:
            parsed.append(UUID(value))
        except ValueError:
            continue
    return parsed


async def _warehouses_matching_codes(
    session: AsyncSession,
    targets: Sequence[str],
) -> list[Warehouse]:
    """Load warehouses whose codes appear in the target list."""
    rows = (
        (
            await session.execute(
                select(Warehouse).where(Warehouse.code.in_(list(targets))).order_by(Warehouse.code)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def _skus_matching_codes(
    session: AsyncSession,
    targets: Sequence[str],
) -> list[Sku]:
    """Load SKUs whose codes appear in the target list."""
    rows = (
        (
            await session.execute(
                select(Sku).where(Sku.sku_code.in_(list(targets))).order_by(Sku.sku_code)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def _load_warehouses_by_id(
    session: AsyncSession,
    warehouse_ids: set[UUID] | Sequence[UUID],
) -> dict[UUID, Warehouse]:
    """Load warehouses keyed by primary key."""
    if not warehouse_ids:
        return {}
    rows = (
        (await session.execute(select(Warehouse).where(Warehouse.id.in_(list(warehouse_ids)))))
        .scalars()
        .all()
    )
    return {warehouse.id: warehouse for warehouse in rows}


async def _load_skus_by_id(
    session: AsyncSession,
    sku_ids: set[UUID] | Sequence[UUID],
) -> dict[UUID, Sku]:
    """Load SKUs keyed by primary key."""
    if not sku_ids:
        return {}
    rows = (await session.execute(select(Sku).where(Sku.id.in_(list(sku_ids))))).scalars().all()
    return {sku.id: sku for sku in rows}


async def _load_orders_by_number(
    session: AsyncSession,
    order_numbers: Sequence[str],
    *,
    lock: bool,
) -> list[Order]:
    """Load orders in deterministic order, optionally locking them."""
    if not order_numbers:
        return []
    statement = (
        select(Order)
        .where(Order.order_number.in_(list(order_numbers)))
        .order_by(Order.order_number)
        .limit(MAX_REMEDIATION_TARGETS)
    )
    if lock:
        statement = statement.with_for_update()
    return list((await session.execute(statement)).scalars().all())


async def _load_items_by_order(
    session: AsyncSession,
    order_ids: Sequence[UUID],
    *,
    lock: bool,
) -> dict[UUID, list[OrderItem]]:
    """Load order items grouped by order id in deterministic order."""
    if not order_ids:
        return {}
    statement = (
        select(OrderItem)
        .where(OrderItem.order_id.in_(list(order_ids)))
        .order_by(OrderItem.order_id, OrderItem.sku_id)
    )
    if lock:
        statement = statement.with_for_update()
    rows = (await session.execute(statement)).scalars().all()
    grouped: dict[UUID, list[OrderItem]] = {}
    for item in rows:
        grouped.setdefault(item.order_id, []).append(item)
    return grouped


async def _load_items_for_order(
    session: AsyncSession,
    order_id: UUID,
    *,
    lock: bool,
) -> list[OrderItem]:
    """Load one order's line items in deterministic SKU order."""
    statement = select(OrderItem).where(OrderItem.order_id == order_id).order_by(OrderItem.sku_id)
    if lock:
        statement = statement.with_for_update()
    return list((await session.execute(statement)).scalars().all())


async def _load_inventory_rows(
    session: AsyncSession,
    *,
    warehouse_ids: set[UUID] | Sequence[UUID],
    sku_ids: set[UUID] | Sequence[UUID],
    lock: bool,
) -> list[Inventory]:
    """Load scoped inventory rows in deterministic ``(warehouse, sku)`` order."""
    if not warehouse_ids or not sku_ids:
        return []
    statement = (
        select(Inventory)
        .where(
            Inventory.warehouse_id.in_(list(warehouse_ids)),
            Inventory.sku_id.in_(list(sku_ids)),
        )
        .order_by(Inventory.warehouse_id, Inventory.sku_id)
    )
    if lock:
        statement = statement.with_for_update()
    return list((await session.execute(statement)).scalars().all())


async def _resolve_reconcile_inventory(
    session: AsyncSession,
    context: HandlerContext,
    targets: Sequence[str],
) -> list[Inventory]:
    """Resolve the exact inventory rows a reconciliation may touch."""
    inventory_id_targets = _uuid_values(targets)
    order_targets = _order_number_targets(targets)
    warehouses = await _warehouses_matching_codes(session, targets)
    skus = await _skus_matching_codes(session, targets)

    statement = select(Inventory)
    has_filter = False
    if inventory_id_targets:
        statement = statement.where(Inventory.id.in_(inventory_id_targets))
        has_filter = True
    elif order_targets:
        pairs = list(
            (
                await session.execute(
                    select(Order.assigned_warehouse_id, OrderItem.sku_id)
                    .join(OrderItem, OrderItem.order_id == Order.id)
                    .where(
                        Order.order_number.in_(order_targets),
                        Order.assigned_warehouse_id.is_not(None),
                    )
                )
            ).all()
        )
        normalized_pairs = [
            (warehouse_id, sku_id) for warehouse_id, sku_id in pairs if warehouse_id is not None
        ]
        if normalized_pairs:
            statement = statement.where(
                tuple_(Inventory.warehouse_id, Inventory.sku_id).in_(normalized_pairs)
            )
            has_filter = True
    elif warehouses and skus:
        statement = statement.where(
            Inventory.warehouse_id.in_([warehouse.id for warehouse in warehouses]),
            Inventory.sku_id.in_([sku.id for sku in skus]),
        )
        has_filter = True
    elif warehouses:
        statement = statement.where(
            Inventory.warehouse_id.in_([warehouse.id for warehouse in warehouses])
        )
        has_filter = True
    elif skus:
        statement = statement.where(Inventory.sku_id.in_([sku.id for sku in skus]))
        has_filter = True

    if not has_filter:
        evidence_inventory_ids = _uuid_values(_evidence_strings(context, "inventory_id"))
        if evidence_inventory_ids:
            statement = statement.where(Inventory.id.in_(evidence_inventory_ids))

    rows = list(
        (
            await session.execute(
                statement.order_by(Inventory.warehouse_id, Inventory.sku_id)
                .limit(200)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    return rows


async def _true_open_allocations(
    session: AsyncSession,
    *,
    warehouse_ids: set[UUID],
) -> dict[tuple[UUID, UUID], int]:
    """Return ``SUM(order_items.allocated_qty)`` for active orders by position."""
    if not warehouse_ids:
        return {}
    rows = (
        await session.execute(
            select(
                Order.assigned_warehouse_id,
                OrderItem.sku_id,
                func.coalesce(func.sum(OrderItem.allocated_qty), 0),
            )
            .join(OrderItem, OrderItem.order_id == Order.id)
            .where(
                Order.status.in_(("ALLOCATING", "ALLOCATED")),
                Order.assigned_warehouse_id.in_(warehouse_ids),
            )
            .group_by(Order.assigned_warehouse_id, OrderItem.sku_id)
        )
    ).all()
    return {
        (cast(UUID, warehouse_id), cast(UUID, sku_id)): int(total)
        for warehouse_id, sku_id, total in rows
        if warehouse_id is not None
    }


async def _resolve_dlq_entries(
    session: AsyncSession,
    context: HandlerContext,
    targets: Sequence[str],
) -> list[IntegrationDlq]:
    """Resolve FAILED DLQ rows by id, idempotency key, order number, or ref."""
    rows = list(
        (
            await session.execute(
                select(IntegrationDlq)
                .where(IntegrationDlq.status == "FAILED")
                .order_by(IntegrationDlq.created_at, IntegrationDlq.id)
                .limit(100)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []
    target_set = set(targets)
    target_set.add(context.incident.incident_key)
    matched = [
        entry
        for entry in rows
        if str(entry.id) in target_set
        or entry.idempotency_key in target_set
        or _payload_text(entry.raw_payload, "order_number") in target_set
        or _payload_text(entry.raw_payload, "external_order_ref") in target_set
    ]
    if matched:
        return matched
    if context.incident.incident_key in target_set:
        return rows
    return []


async def _build_patched_payload(
    session: AsyncSession,
    entry: IntegrationDlq,
    context: HandlerContext,
) -> _DlqOrderPayload:
    """Apply operator overrides and deterministic repairs to one DLQ payload."""
    parameters = context.remediation.parameters
    payload = copy.deepcopy(dict(entry.raw_payload))
    patch_json = _param_str(
        parameters,
        "patched_payload",
        "payload_patch",
        "patch",
        "payload",
    )
    if patch_json is not None:
        try:
            patch = json.loads(patch_json)
        except json.JSONDecodeError as exc:
            raise ValidationError(
                "patched_payload must be valid JSON.",
                details={"idempotency_key": entry.idempotency_key},
            ) from exc
        if not isinstance(patch, dict):
            raise ValidationError(
                "patched_payload must be a JSON object.",
                details={"idempotency_key": entry.idempotency_key},
            )
        _merge_payload(payload, patch)

    for field_name in (
        "order_number",
        "external_order_ref",
        "customer_name",
        "ship_to_city",
    ):
        override = _param_str(parameters, field_name)
        if override is not None:
            payload[field_name] = override

    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise ValidationError(
            "DLQ payload items must be a non-empty array.",
            details={"idempotency_key": entry.idempotency_key},
        )
    repaired_items: list[dict[str, Any]] = []
    for index, raw_item in enumerate(items):
        if not isinstance(raw_item, dict):
            raise ValidationError(
                "DLQ payload item must be a JSON object.",
                details={
                    "idempotency_key": entry.idempotency_key,
                    "field": f"items[{index}]",
                },
            )
        item = dict(raw_item)
        sku_override = _param_str(
            parameters,
            "sku_code",
            "item_sku_code",
            "target_sku_code",
        )
        if sku_override is not None:
            item["sku_code"] = sku_override
        quantity_override = _param_int(
            parameters,
            "quantity",
            "item_quantity",
            "ordered_qty",
        )
        if quantity_override is not None:
            item["quantity"] = quantity_override
        repaired_quantity = _coerce_quantity(item.get("quantity"))
        if repaired_quantity is None or repaired_quantity <= 0:
            raise ValidationError(
                "DLQ payload quantity requires an explicit numeric override.",
                details={
                    "idempotency_key": entry.idempotency_key,
                    "field": f"items[{index}].quantity",
                    "required_parameter": "quantity",
                },
            )
        item["quantity"] = repaired_quantity
        repaired_items.append(item)
    payload["items"] = repaired_items

    try:
        validated = _DlqOrderPayload.model_validate(payload)
    except PydanticValidationError as exc:
        raise ValidationError(
            "DLQ payload still fails order validation after patching.",
            details={
                "idempotency_key": entry.idempotency_key,
                "errors": exc.errors(include_url=False),
            },
        ) from exc

    sku_codes = {item.sku_code for item in validated.items}
    known_skus = set(
        (await session.execute(select(Sku.sku_code).where(Sku.sku_code.in_(sku_codes))))
        .scalars()
        .all()
    )
    unknown_skus = sorted(sku_codes - known_skus)
    if unknown_skus:
        raise ValidationError(
            "DLQ payload references unknown SKU codes; supply a sku_code override.",
            details={
                "idempotency_key": entry.idempotency_key,
                "unknown_sku_codes": unknown_skus,
                "required_parameter": "sku_code",
            },
        )
    return validated


async def _replay_dlq_order(
    session: AsyncSession,
    payload: _DlqOrderPayload,
    context: HandlerContext,
) -> tuple[Order, bool]:
    """Replay a repaired payload exactly once, returning ``(order, created)``."""
    existing_rows = list(
        (
            await session.execute(
                select(Order)
                .where(
                    (Order.external_order_ref == payload.external_order_ref)
                    | (Order.order_number == payload.order_number)
                )
                .order_by(Order.order_number)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if len(existing_rows) > 1:
        raise ConflictError(
            "DLQ replay matches multiple existing orders.",
            details={
                "order_number": payload.order_number,
                "external_order_ref": payload.external_order_ref,
            },
        )
    if existing_rows:
        existing = existing_rows[0]
        if (
            existing.external_order_ref != payload.external_order_ref
            and existing.order_number == payload.order_number
        ) or (
            existing.order_number != payload.order_number
            and existing.external_order_ref == payload.external_order_ref
        ):
            raise ConflictError(
                "DLQ replay would collide with a different existing order.",
                details={
                    "order_number": payload.order_number,
                    "external_order_ref": payload.external_order_ref,
                },
            )
        return existing, False

    skus = {
        sku.sku_code: sku
        for sku in (
            await session.execute(
                select(Sku).where(Sku.sku_code.in_({item.sku_code for item in payload.items}))
            )
        )
        .scalars()
        .all()
    }
    warehouse = await _select_replay_warehouse(
        session,
        ship_to_city=payload.ship_to_city,
        sku_ids={sku.id for sku in skus.values()},
    )
    now = context.now
    order = Order(
        order_number=payload.order_number,
        external_order_ref=payload.external_order_ref,
        customer_name=payload.customer_name,
        ship_to_city=payload.ship_to_city,
        assigned_warehouse_id=warehouse.id,
        priority="STANDARD",
        status="ALLOCATING",
        sla_due_at=now + timedelta(hours=_DEFAULT_REPLAY_SLA_HOURS),
        created_at=now,
        updated_at=now,
    )
    session.add(order)
    await session.flush()

    items = [
        OrderItem(
            order_id=order.id,
            sku_id=skus[item.sku_code].id,
            ordered_qty=item.quantity,
            allocated_qty=0,
        )
        for item in payload.items
    ]
    session.add_all(items)
    await session.flush()

    inventory_rows = await _load_inventory_rows(
        session,
        warehouse_ids={warehouse.id},
        sku_ids={item.sku_id for item in items},
        lock=True,
    )
    inventory_by_sku = {inventory.sku_id: inventory for inventory in inventory_rows}
    allocated = _allocate_items(
        session,
        order=order,
        items=items,
        inventory_by_sku=inventory_by_sku,
        now=now,
        reason_code="PATCH_DLQ_REPLAY",
    )
    order.status = "ALLOCATED" if allocated else "BACKORDERED"
    order.updated_at = now
    await session.flush()
    return order, True


async def _select_replay_warehouse(
    session: AsyncSession,
    *,
    ship_to_city: str,
    sku_ids: set[UUID],
) -> Warehouse:
    """Prefer the destination-city warehouse, else the highest-ATP hub."""
    warehouses = list(
        (
            await session.execute(
                select(Warehouse).where(Warehouse.is_active.is_(True)).order_by(Warehouse.code)
            )
        )
        .scalars()
        .all()
    )
    if not warehouses:
        raise ConflictError("No active warehouse is available for DLQ replay.")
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
    atp_by_warehouse = {
        cast(UUID, warehouse_id): int(total)
        for warehouse_id, total in (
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
    }
    return max(
        warehouses,
        key=lambda warehouse: (
            atp_by_warehouse.get(warehouse.id, 0),
            warehouse.code,
        ),
    )


async def _candidate_warehouses(
    session: AsyncSession,
    *,
    source_warehouse_id: UUID | None,
    target_code: str | None,
) -> list[Warehouse]:
    """Return active reroute candidates, excluding the source warehouse."""
    statement = select(Warehouse).where(Warehouse.is_active.is_(True))
    if target_code is not None:
        statement = statement.where(Warehouse.code == target_code)
    elif source_warehouse_id is not None:
        statement = statement.where(Warehouse.id != source_warehouse_id)
    return list((await session.execute(statement.order_by(Warehouse.code))).scalars().all())


def _select_reroute_warehouse(
    warehouses: Sequence[Warehouse],
    *,
    items: Sequence[OrderItem],
    inventory_by_position: Mapping[tuple[UUID, UUID], Inventory],
) -> Warehouse | None:
    """Pick the fully-capable warehouse with the highest deterministic ATP."""

    def score(warehouse: Warehouse) -> tuple[int, int, int, str]:
        surpluses: list[int] = []
        for item in items:
            inventory = inventory_by_position.get((warehouse.id, item.sku_id))
            if inventory is None:
                return (-1, -1, -1, warehouse.code)
            surpluses.append(inventory.on_hand_qty - inventory.allocated_qty - item.ordered_qty)
        fully_capable = all(surplus >= 0 for surplus in surpluses)
        return (
            1 if fully_capable else 0,
            min(surpluses),
            sum(surpluses),
            warehouse.code,
        )

    scored = [(warehouse, score(warehouse)) for warehouse in warehouses]
    viable = [entry for entry in scored if entry[1][0] >= 0]
    if not viable:
        return None
    return max(viable, key=lambda entry: entry[1])[0]


def _allocate_items(
    session: AsyncSession,
    *,
    order: Order,
    items: Sequence[OrderItem],
    inventory_by_sku: Mapping[UUID, Inventory],
    now: datetime,
    reason_code: str,
) -> bool:
    """Allocate every line if ATP allows; otherwise leave all rows untouched."""
    for item in items:
        inventory = inventory_by_sku.get(item.sku_id)
        if inventory is None or inventory.on_hand_qty - inventory.allocated_qty < (
            item.ordered_qty
        ):
            return False
    for item in items:
        inventory = inventory_by_sku[item.sku_id]
        inventory.allocated_qty += item.ordered_qty
        inventory.version += 1
        inventory.updated_at = now
        item.allocated_qty = item.ordered_qty
        session.add(
            InventoryLedger(
                warehouse_id=inventory.warehouse_id,
                sku_id=inventory.sku_id,
                delta_on_hand=0,
                delta_allocated=item.ordered_qty,
                reason_code=reason_code,
                reference_id=order.order_number,
                created_at=now,
            )
        )
    return True


def _release_order_allocations(
    session: AsyncSession,
    *,
    order: Order,
    items: Sequence[OrderItem],
    inventory_by_sku: Mapping[UUID, Inventory],
    now: datetime,
    reason_code: str,
) -> int:
    """Release all currently allocated units for one order."""
    rows = 0
    for item in items:
        if item.allocated_qty <= 0:
            item.allocated_qty = 0
            continue
        inventory = inventory_by_sku.get(item.sku_id)
        if inventory is None:
            raise ConflictError(
                "Order allocation is inconsistent: inventory row is missing.",
                details={"order_number": order.order_number},
            )
        released = min(inventory.allocated_qty, item.allocated_qty)
        inventory.allocated_qty -= released
        inventory.version += 1
        inventory.updated_at = now
        item.allocated_qty = 0
        session.add(
            InventoryLedger(
                warehouse_id=inventory.warehouse_id,
                sku_id=inventory.sku_id,
                delta_on_hand=0,
                delta_allocated=-released,
                reason_code=reason_code,
                reference_id=order.order_number,
                created_at=now,
            )
        )
        rows += 1
    return rows


def _position_inventory(
    inventory_by_position: Mapping[tuple[UUID, UUID], Inventory],
    order: Order,
    item: OrderItem,
) -> Inventory | None:
    if order.assigned_warehouse_id is None:
        return None
    return inventory_by_position.get((order.assigned_warehouse_id, item.sku_id))


def _projected_atp(
    inventory: Inventory,
    projected_allocated: Mapping[UUID, int],
) -> int:
    return inventory.on_hand_qty - projected_allocated.get(
        inventory.id,
        inventory.allocated_qty,
    )


def _warehouse_code(
    warehouses_by_id: Mapping[UUID, Warehouse],
    warehouse_id: UUID | None,
) -> str | None:
    if warehouse_id is None:
        return None
    warehouse = warehouses_by_id.get(warehouse_id)
    return warehouse.code if warehouse is not None else None


def _sku_code(skus_by_id: Mapping[UUID, Sku], sku_id: UUID) -> str:
    sku = skus_by_id.get(sku_id)
    return sku.sku_code if sku is not None else str(sku_id)


def _order_snapshot(
    order: Order,
    *,
    warehouse_code: str | None,
    items: Sequence[OrderItem],
    skus_by_id: Mapping[UUID, Sku],
    status_override: str | None = None,
    item_allocation_override: Mapping[UUID, int] | None = None,
) -> dict[str, JsonValue]:
    """Serialize one order and its lines into a JSON-safe snapshot."""
    return {
        "order_id": str(order.id),
        "order_number": order.order_number,
        "status": status_override or order.status,
        "priority": order.priority,
        "warehouse_code": warehouse_code,
        "sla_due_at": _json(order.sla_due_at),
        "items": [
            {
                "sku_code": _sku_code(skus_by_id, item.sku_id),
                "ordered_qty": item.ordered_qty,
                "allocated_qty": (
                    item_allocation_override.get(item.id, item.allocated_qty)
                    if item_allocation_override is not None
                    else item.allocated_qty
                ),
            }
            for item in items
        ],
    }


def _inventory_snapshot(
    inventory: Inventory,
    *,
    warehouse_code: str | None,
    sku_code: str,
    allocated_override: int | None = None,
) -> dict[str, JsonValue]:
    """Serialize one inventory position into a JSON-safe snapshot."""
    allocated = inventory.allocated_qty if allocated_override is None else allocated_override
    return {
        "inventory_id": str(inventory.id),
        "warehouse_code": warehouse_code,
        "sku_code": sku_code,
        "on_hand_qty": inventory.on_hand_qty,
        "allocated_qty": allocated,
        "available_to_promise": inventory.on_hand_qty - allocated,
        "version": inventory.version,
    }


def _lock_snapshot(snapshot: chaos_locks.LockSnapshot) -> dict[str, JsonValue]:
    """Serialize one managed lock snapshot without exposing connection state."""
    return {
        "key": snapshot.key,
        "warehouse_code": snapshot.warehouse_code,
        "sku_code": snapshot.sku_code,
        "blocking_pid": snapshot.blocking_pid,
        "acquired_at": _json(snapshot.acquired_at),
        "expires_at": _json(snapshot.expires_at),
        "ttl_seconds": snapshot.ttl_seconds,
    }


def _dlq_snapshot(entry: IntegrationDlq) -> dict[str, JsonValue]:
    """Serialize one DLQ row into a JSON-safe snapshot."""
    return {
        "dlq_id": str(entry.id),
        "source_system": entry.source_system,
        "idempotency_key": entry.idempotency_key,
        "status": entry.status,
        "error_code": entry.error_code,
        "raw_payload": _json(entry.raw_payload),
        "patched_payload": _json(entry.patched_payload),
        "replayed_order_id": (
            str(entry.replayed_order_id) if entry.replayed_order_id is not None else None
        ),
    }


def _json_object(value: Mapping[str, Any]) -> dict[str, JsonValue]:
    """Convert a nested mapping into ``JsonValue`` without losing structure."""
    return {str(key): _json(item) for key, item in value.items()}


def _json(value: object) -> JsonValue:
    """Recursively convert arbitrary snapshot values into JSON-safe values."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(item) for item in value]
    return str(value)


def _payload_text(payload: Mapping[str, Any], key: str) -> str | None:
    """Return a non-blank string field from a partner JSON payload."""
    value = payload.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _merge_payload(target: dict[str, Any], patch: Mapping[str, Any]) -> None:
    """Recursively merge a JSON patch object into a partner payload."""
    for key, value in patch.items():
        existing = target.get(key)
        if isinstance(existing, dict) and isinstance(value, Mapping):
            _merge_payload(existing, value)
        else:
            target[key] = copy.deepcopy(value)


def _coerce_quantity(value: object) -> int | None:
    """Parse an integer quantity, accepting simple number words."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized.isdigit():
            return int(normalized)
        return _NUMBER_WORDS.get(normalized)
    return None
