"""Deterministic read-only diagnostics and blast-radius calculation.

The triage pipeline never accepts SQL from an LLM. This module owns the
whitelisted diagnostic templates, validates every template with
:func:`app.safety.sql_guard.validate_select` before execution, and runs it on
the ``supplypatch_readonly`` engine through
:func:`app.safety.readonly.execute_readonly_query`.

Every template is a bounded ``SELECT`` with optional or required bound
parameters. Templates that need context parameters are skipped when the caller
cannot supply them; the baseline stuck-order and ATP-drift checks always run so
a triage run still has deterministic evidence.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.logging import get_logger
from app.safety.readonly import ReadOnlyQueryError, execute_readonly_query
from app.safety.sql_guard import SqlGuardViolationError, validate_select
from app.schemas.common import JsonScalar, JsonValue
from app.schemas.sql import ReadOnlyQueryResult
from app.schemas.triage import BlastRadius

__all__ = [
    "DIAGNOSTIC_TEMPLATES",
    "SLA_BREACH_IMMINENT_SECONDS",
    "BlastRadiusRole",
    "DiagnosticParameters",
    "DiagnosticQueryResult",
    "DiagnosticReport",
    "DiagnosticStatus",
    "DiagnosticTemplate",
    "calculate_blast_radius",
    "run_readonly_diagnostics",
    "select_diagnostic_templates",
]

logger = get_logger(__name__)

type BlastRadiusRole = Literal["impact", "context", "alternative"]
type DiagnosticStatus = Literal["ok", "failed", "skipped"]

SLA_BREACH_IMMINENT_SECONDS: Final = 45 * 60

_PARAMETER_PATTERN: Final = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)")


class DiagnosticParameters(BaseModel):
    """Context values bound into diagnostic SQL templates.

    Values are never interpolated into SQL text; they are passed to SQLAlchemy
    as bound parameters. Blank strings are normalized to ``None`` so optional
    filters behave deterministically.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    warehouse_code: str | None = Field(default=None, max_length=20)
    sku_code: str | None = Field(default=None, max_length=32)
    order_number: str | None = Field(default=None, max_length=40)

    @field_validator("*", mode="before")
    @classmethod
    def _normalize_optional_strings(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            normalized = value.strip()
            return normalized or None
        return value


@dataclass(frozen=True, slots=True)
class DiagnosticTemplate:
    """One immutable, whitelisted diagnostic ``SELECT``."""

    code: str
    title: str
    sql: str
    required_parameters: tuple[str, ...] = ()
    blast_radius_role: BlastRadiusRole = "impact"

    @property
    def parameter_names(self) -> tuple[str, ...]:
        """Return bound parameter names in first-occurrence order."""
        return _extract_parameter_names(self.sql)


class DiagnosticQueryResult(BaseModel):
    """One template execution outcome, including failures and skips."""

    model_config = ConfigDict(extra="forbid")

    template_code: str = Field(min_length=1)
    title: str = Field(min_length=1)
    status: DiagnosticStatus
    blast_radius_role: BlastRadiusRole = "context"
    result: ReadOnlyQueryResult | None = None
    error: str | None = None

    @model_validator(mode="after")
    def _validate_outcome(self) -> Self:
        if self.status == "ok":
            if self.result is None:
                raise ValueError("ok diagnostics require a result")
            if self.error is not None:
                raise ValueError("ok diagnostics must not carry an error")
        else:
            if self.result is not None:
                raise ValueError("failed/skipped diagnostics must not carry a result")
            if self.error is None or not self.error.strip():
                raise ValueError("failed/skipped diagnostics require an error")
        return self


class DiagnosticReport(BaseModel):
    """Complete deterministic diagnostic evidence for one incident."""

    model_config = ConfigDict(extra="forbid")

    scenario_code: str | None = None
    error_code: str | None = None
    queries: list[DiagnosticQueryResult] = Field(default_factory=list)
    blast_radius: BlastRadius = Field(default_factory=BlastRadius)

    @model_validator(mode="after")
    def _validate_unique_templates(self) -> Self:
        codes = [query.template_code for query in self.queries]
        if len(codes) != len(set(codes)):
            raise ValueError("diagnostic template codes must be unique")
        return self


DIAGNOSTIC_TEMPLATES: Final[tuple[DiagnosticTemplate, ...]] = (
    DiagnosticTemplate(
        code="baseline_stuck_orders",
        title="Baseline stuck allocation orders",
        sql="""
            SELECT o.order_number,
                   o.status,
                   o.priority,
                   o.sla_due_at,
                   w.code AS warehouse_code,
                   s.sku_code,
                   oi.ordered_qty,
                   oi.allocated_qty
            FROM orders o
            JOIN warehouses w ON w.id = o.assigned_warehouse_id
            JOIN order_items oi ON oi.order_id = o.id
            JOIN skus s ON s.id = oi.sku_id
            WHERE o.status = 'ALLOCATING'
              AND (CAST(:warehouse_code AS TEXT) IS NULL OR w.code = :warehouse_code)
              AND (CAST(:sku_code AS TEXT) IS NULL OR s.sku_code = :sku_code)
            ORDER BY o.sla_due_at ASC, o.order_number ASC, s.sku_code ASC
            LIMIT 50
        """,
        blast_radius_role="impact",
    ),
    DiagnosticTemplate(
        code="baseline_atp_drift",
        title="Baseline ATP drift audit",
        sql="""
            SELECT i.id::TEXT AS inventory_id,
                   w.code AS warehouse_code,
                   s.sku_code,
                   i.on_hand_qty,
                   i.allocated_qty AS recorded_allocated,
                   COALESCE(SUM(oi.allocated_qty) FILTER (
                       WHERE o.status IN ('ALLOCATING', 'ALLOCATED')
                   ), 0)::INT AS true_open_allocated,
                   (i.on_hand_qty - i.allocated_qty) AS current_atp
            FROM inventory i
            JOIN warehouses w ON w.id = i.warehouse_id
            JOIN skus s ON s.id = i.sku_id
            LEFT JOIN orders o ON o.assigned_warehouse_id = i.warehouse_id
            LEFT JOIN order_items oi ON oi.order_id = o.id AND oi.sku_id = i.sku_id
            GROUP BY i.id, w.code, s.sku_code, i.on_hand_qty, i.allocated_qty
            HAVING i.allocated_qty <> COALESCE(SUM(oi.allocated_qty) FILTER (
                       WHERE o.status IN ('ALLOCATING', 'ALLOCATED')
                   ), 0)
                OR (i.on_hand_qty - i.allocated_qty) < 0
            LIMIT 50
        """,
        blast_radius_role="impact",
    ),
    DiagnosticTemplate(
        code="lock_blocking_sessions",
        title="Blocking database locks",
        sql="""
            SELECT blocked.pid AS blocked_pid,
                   blocking.pid AS blocking_pid,
                   blocked.state,
                   COALESCE(EXTRACT(EPOCH FROM (NOW() - blocked.query_start))::INT, 0)
                       AS wait_seconds,
                   LEFT(blocked.query, 200) AS blocked_query,
                   LEFT(blocking.query, 200) AS blocking_query
            FROM pg_stat_activity blocked
            JOIN pg_locks bl ON bl.pid = blocked.pid AND NOT bl.granted
            JOIN pg_locks kl ON kl.locktype = bl.locktype
                 AND kl.relation IS NOT DISTINCT FROM bl.relation
                 AND kl.page IS NOT DISTINCT FROM bl.page
                 AND kl.tuple IS NOT DISTINCT FROM bl.tuple
                 AND kl.pid <> bl.pid AND kl.granted
            JOIN pg_stat_activity blocking ON blocking.pid = kl.pid
            LIMIT 20
        """,
        blast_radius_role="context",
    ),
    DiagnosticTemplate(
        code="inc01_inventory_allocation",
        title="INC-01 inventory allocation state",
        sql="""
            SELECT w.code AS warehouse_code,
                   s.sku_code,
                   i.allocated_qty AS recorded_allocated,
                   COALESCE(SUM(oi.allocated_qty) FILTER (
                       WHERE o.status IN ('ALLOCATING', 'ALLOCATED')
                   ), 0)::INT AS true_open_allocated,
                   (i.on_hand_qty - i.allocated_qty) AS available_to_promise
            FROM inventory i
            JOIN warehouses w ON w.id = i.warehouse_id
            JOIN skus s ON s.id = i.sku_id
            LEFT JOIN orders o ON o.assigned_warehouse_id = i.warehouse_id
            LEFT JOIN order_items oi ON oi.order_id = o.id AND oi.sku_id = i.sku_id
            WHERE w.code = :warehouse_code
              AND s.sku_code = :sku_code
            GROUP BY i.id, w.code, s.sku_code, i.on_hand_qty, i.allocated_qty
            LIMIT 10
        """,
        required_parameters=("warehouse_code", "sku_code"),
        blast_radius_role="impact",
    ),
    DiagnosticTemplate(
        code="inc02_cancelled_allocations",
        title="INC-02 cancelled order allocations",
        sql="""
            SELECT o.order_number,
                   o.status,
                   w.code AS warehouse_code,
                   s.sku_code,
                   oi.ordered_qty,
                   oi.allocated_qty
            FROM orders o
            JOIN warehouses w ON w.id = o.assigned_warehouse_id
            JOIN order_items oi ON oi.order_id = o.id
            JOIN skus s ON s.id = oi.sku_id
            WHERE o.status = 'CANCELLED'
              AND oi.allocated_qty > 0
            ORDER BY o.updated_at DESC, o.order_number ASC, s.sku_code ASC
            LIMIT 50
        """,
        blast_radius_role="context",
    ),
    DiagnosticTemplate(
        code="inc02_open_order_items",
        title="INC-02 open order items",
        sql="""
            SELECT o.order_number,
                   o.status,
                   w.code AS warehouse_code,
                   s.sku_code,
                   oi.ordered_qty,
                   oi.allocated_qty,
                   o.updated_at
            FROM orders o
            JOIN warehouses w ON w.id = o.assigned_warehouse_id
            JOIN order_items oi ON oi.order_id = o.id
            JOIN skus s ON s.id = oi.sku_id
            WHERE o.status IN ('ALLOCATING', 'ALLOCATED')
              AND (CAST(:sku_code AS TEXT) IS NULL OR s.sku_code = :sku_code)
            ORDER BY o.updated_at ASC, o.order_number ASC, s.sku_code ASC
            LIMIT 100
        """,
        blast_radius_role="impact",
    ),
    DiagnosticTemplate(
        code="edi_failed_dlq",
        title="INC-03 failed EDI DLQ payloads",
        sql="""
            SELECT d.id::TEXT AS dlq_id,
                   d.source_system,
                   d.idempotency_key,
                   d.error_code,
                   d.status,
                   d.created_at,
                   d.validation_errors,
                   d.raw_payload->>'order_number' AS order_number,
                   d.raw_payload->'items'->0->>'sku_code' AS sku_code,
                   d.raw_payload->'items'->0->>'quantity' AS quantity_text,
                   LEFT(d.raw_payload::TEXT, 500) AS raw_payload_preview
            FROM integration_dlq d
            WHERE d.status = 'FAILED'
            ORDER BY d.created_at ASC, d.idempotency_key ASC
            LIMIT 50
        """,
        blast_radius_role="impact",
    ),
    DiagnosticTemplate(
        code="perf_active_sessions",
        title="INC-04 active read-only sessions",
        sql="""
            SELECT pid,
                   usename,
                   state,
                   wait_event_type,
                   wait_event,
                   COALESCE(EXTRACT(EPOCH FROM (NOW() - query_start))::INT, 0)
                       AS runtime_seconds,
                   LEFT(query, 300) AS query_preview
            FROM pg_stat_activity
            WHERE usename = 'supplypatch_readonly'
            ORDER BY runtime_seconds DESC
            LIMIT 20
        """,
        blast_radius_role="context",
    ),
    DiagnosticTemplate(
        code="perf_table_sizes",
        title="INC-04 hot table sizes",
        sql="""
            SELECT relname AS table_name,
                   pg_size_pretty(pg_total_relation_size(relid)) AS total_size,
                   pg_size_pretty(pg_relation_size(relid)) AS heap_size
            FROM pg_catalog.pg_statio_user_tables
            WHERE relname IN ('inventory_ledger', 'incident_logs', 'orders', 'order_items')
            ORDER BY pg_total_relation_size(relid) DESC
            LIMIT 20
        """,
        blast_radius_role="context",
    ),
    DiagnosticTemplate(
        code="perf_indexes",
        title="INC-04 ledger and log indexes",
        sql="""
            SELECT indexname,
                   indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename IN ('inventory_ledger', 'incident_logs')
            ORDER BY tablename, indexname
            LIMIT 50
        """,
        blast_radius_role="context",
    ),
    DiagnosticTemplate(
        code="sla_order_context",
        title="INC-05 order SLA context",
        sql="""
            SELECT o.order_number,
                   o.status,
                   o.priority,
                   o.ship_to_city,
                   o.sla_due_at,
                   EXTRACT(EPOCH FROM (o.sla_due_at - NOW()))::INT / 60
                       AS sla_minutes_remaining,
                   w.code AS warehouse_code
            FROM orders o
            LEFT JOIN warehouses w ON w.id = o.assigned_warehouse_id
            WHERE o.order_number = :order_number
              AND o.status IN ('ALLOCATING', 'ALLOCATED', 'BACKORDERED', 'CREATED')
            LIMIT 10
        """,
        required_parameters=("order_number",),
        blast_radius_role="impact",
    ),
    DiagnosticTemplate(
        code="sla_alternative_atp",
        title="INC-05 alternative warehouse ATP",
        sql="""
            SELECT w.id::TEXT AS warehouse_id,
                   w.code AS warehouse_code,
                   w.city,
                   s.sku_code,
                   i.on_hand_qty,
                   i.allocated_qty,
                   (i.on_hand_qty - i.allocated_qty) AS available_to_promise,
                   i.safety_stock
            FROM inventory i
            JOIN warehouses w ON w.id = i.warehouse_id
            JOIN skus s ON s.id = i.sku_id
            WHERE s.sku_code = :sku_code
              AND w.is_active = TRUE
            ORDER BY (i.on_hand_qty - i.allocated_qty) DESC
            LIMIT 10
        """,
        required_parameters=("sku_code",),
        blast_radius_role="alternative",
    ),
    DiagnosticTemplate(
        code="sla_order_items",
        title="INC-05 order line items",
        sql="""
            SELECT o.order_number,
                   o.status,
                   s.sku_code,
                   oi.ordered_qty,
                   oi.allocated_qty
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.id
            JOIN skus s ON s.id = oi.sku_id
            WHERE o.order_number = :order_number
              AND o.status IN ('ALLOCATING', 'ALLOCATED', 'BACKORDERED', 'CREATED')
            ORDER BY s.sku_code
            LIMIT 50
        """,
        required_parameters=("order_number",),
        blast_radius_role="impact",
    ),
    DiagnosticTemplate(
        code="sla_primary_inventory",
        title="INC-05 primary inventory position",
        sql="""
            SELECT w.code AS warehouse_code,
                   s.sku_code,
                   i.on_hand_qty,
                   i.allocated_qty,
                   i.safety_stock,
                   i.reorder_point,
                   (i.on_hand_qty - i.allocated_qty) AS available_to_promise
            FROM inventory i
            JOIN warehouses w ON w.id = i.warehouse_id
            JOIN skus s ON s.id = i.sku_id
            WHERE w.code = :warehouse_code
              AND s.sku_code = :sku_code
            LIMIT 10
        """,
        required_parameters=("warehouse_code", "sku_code"),
        blast_radius_role="impact",
    ),
)

_TEMPLATE_BY_CODE: Final[dict[str, DiagnosticTemplate]] = {
    template.code: template for template in DIAGNOSTIC_TEMPLATES
}

_BASELINE_TEMPLATE_CODES: Final[tuple[str, ...]] = (
    "baseline_stuck_orders",
    "baseline_atp_drift",
)

_SCENARIO_TEMPLATE_CODES: Final[dict[str, tuple[str, ...]]] = {
    "INC-01": ("lock_blocking_sessions", "inc01_inventory_allocation"),
    "INC-02": ("inc02_cancelled_allocations", "inc02_open_order_items"),
    "INC-03": ("edi_failed_dlq",),
    "INC-04": ("perf_active_sessions", "perf_table_sizes", "perf_indexes"),
    "INC-05": (
        "sla_order_context",
        "sla_alternative_atp",
        "sla_order_items",
        "sla_primary_inventory",
    ),
}

_ERROR_CODE_TEMPLATE_CODES: Final[dict[str, tuple[str, ...]]] = {
    "DB_LOCK_TIMEOUT": _SCENARIO_TEMPLATE_CODES["INC-01"],
    "LOCK_CONTENTION": _SCENARIO_TEMPLATE_CODES["INC-01"],
    "ATP_INVARIANT_BREACH": _SCENARIO_TEMPLATE_CODES["INC-02"],
    "NEGATIVE_ATP": _SCENARIO_TEMPLATE_CODES["INC-02"],
    "EDI_SCHEMA_VALIDATION_FAILED": _SCENARIO_TEMPLATE_CODES["INC-03"],
    "QUERY_TIMEOUT_EXCEEDED": _SCENARIO_TEMPLATE_CODES["INC-04"],
    "STATEMENT_TIMEOUT": _SCENARIO_TEMPLATE_CODES["INC-04"],
    "STOCKOUT_ALLOCATION_FAILED": _SCENARIO_TEMPLATE_CODES["INC-05"],
    "SLA_BREACH_RISK": _SCENARIO_TEMPLATE_CODES["INC-05"],
}


def _validate_registry() -> None:
    """Fail fast if a built-in template or mapping violates the contract."""
    if len(_TEMPLATE_BY_CODE) != len(DIAGNOSTIC_TEMPLATES):
        raise RuntimeError("Diagnostic template codes must be unique.")

    known_parameters = set(DiagnosticParameters.model_fields)
    for template in DIAGNOSTIC_TEMPLATES:
        parameter_names = set(template.parameter_names)
        unknown = parameter_names - known_parameters
        if unknown:
            raise RuntimeError(
                f"Diagnostic template {template.code!r} uses unknown parameters: {sorted(unknown)}"
            )
        missing = set(template.required_parameters) - parameter_names
        if missing:
            raise RuntimeError(
                f"Diagnostic template {template.code!r} declares required parameters "
                f"that are not bound in SQL: {sorted(missing)}"
            )
        try:
            validate_select(template.sql)
        except SqlGuardViolationError as exc:
            raise RuntimeError(
                f"Diagnostic template {template.code!r} failed SQL guard: {exc}"
            ) from exc

    mappings: list[tuple[str, tuple[str, ...]]] = [
        ("baseline", _BASELINE_TEMPLATE_CODES),
        *[(f"scenario {scenario}", codes) for scenario, codes in _SCENARIO_TEMPLATE_CODES.items()],
        *[
            (f"error {error_code}", codes)
            for error_code, codes in _ERROR_CODE_TEMPLATE_CODES.items()
        ],
    ]
    for group_name, codes in mappings:
        for code in codes:
            if code not in _TEMPLATE_BY_CODE:
                raise RuntimeError(f"Unknown diagnostic template {code!r} in {group_name} mapping.")


def select_diagnostic_templates(
    *,
    scenario_code: str | None = None,
    error_code: str | None = None,
) -> tuple[DiagnosticTemplate, ...]:
    """Select baseline plus matching scenario/error templates, deduplicated."""
    normalized_scenario = _normalize_code(scenario_code)
    normalized_error = _normalize_code(error_code)

    selected_codes: list[str] = list(_BASELINE_TEMPLATE_CODES)
    if normalized_scenario is not None:
        selected_codes.extend(_SCENARIO_TEMPLATE_CODES.get(normalized_scenario, ()))
    if normalized_error is not None:
        selected_codes.extend(_ERROR_CODE_TEMPLATE_CODES.get(normalized_error, ()))

    unique_codes: list[str] = []
    seen: set[str] = set()
    for code in selected_codes:
        if code in seen:
            continue
        seen.add(code)
        unique_codes.append(code)
    return tuple(_TEMPLATE_BY_CODE[code] for code in unique_codes)


async def run_readonly_diagnostics(
    *,
    scenario_code: str | None = None,
    error_code: str | None = None,
    parameters: DiagnosticParameters | None = None,
) -> DiagnosticReport:
    """Execute selected templates on the read-only engine and calculate impact."""
    normalized_scenario = _normalize_code(scenario_code)
    normalized_error = _normalize_code(error_code)
    diagnostic_parameters = parameters or DiagnosticParameters()
    templates = select_diagnostic_templates(
        scenario_code=normalized_scenario,
        error_code=normalized_error,
    )

    started = time.perf_counter()
    # Run independent templates concurrently to keep the full triage inside the
    # 8-second budget. ``gather`` preserves template order in the report.
    queries = list(
        await asyncio.gather(
            *(_execute_template(template, diagnostic_parameters) for template in templates)
        )
    )
    blast_radius = calculate_blast_radius(queries)
    duration_ms = round((time.perf_counter() - started) * 1000, 2)

    logger.info(
        "diagnostics.completed",
        scenario_code=normalized_scenario,
        error_code=normalized_error,
        template_count=len(templates),
        ok_count=sum(query.status == "ok" for query in queries),
        failed_count=sum(query.status == "failed" for query in queries),
        skipped_count=sum(query.status == "skipped" for query in queries),
        impacted_units=blast_radius.impacted_units,
        sla_breach_imminent=blast_radius.sla_breach_imminent,
        duration_ms=duration_ms,
    )
    return DiagnosticReport(
        scenario_code=normalized_scenario,
        error_code=normalized_error,
        queries=queries,
        blast_radius=blast_radius,
    )


async def _execute_template(
    template: DiagnosticTemplate,
    parameters: DiagnosticParameters,
) -> DiagnosticQueryResult:
    """Validate, execute, and classify one whitelisted template."""
    bindings: dict[str, JsonScalar] = {
        name: cast(JsonScalar, getattr(parameters, name, None)) for name in template.parameter_names
    }
    missing = [name for name in template.required_parameters if bindings.get(name) is None]
    if missing:
        logger.info(
            "diagnostics.query_skipped",
            template_code=template.code,
            missing_parameters=missing,
        )
        return DiagnosticQueryResult(
            template_code=template.code,
            title=template.title,
            status="skipped",
            blast_radius_role=template.blast_radius_role,
            error=f"Missing required parameters: {', '.join(missing)}",
        )

    try:
        validate_select(template.sql)
    except SqlGuardViolationError as exc:
        logger.error(
            "diagnostics.template_rejected",
            template_code=template.code,
            violation=exc.violation,
        )
        return DiagnosticQueryResult(
            template_code=template.code,
            title=template.title,
            status="failed",
            blast_radius_role=template.blast_radius_role,
            error=f"SQL guard rejected template: {exc}",
        )

    try:
        result = await execute_readonly_query(template.sql, bindings)
    except ReadOnlyQueryError as exc:
        logger.warning(
            "diagnostics.query_failed",
            template_code=template.code,
            error=type(exc).__name__,
        )
        return DiagnosticQueryResult(
            template_code=template.code,
            title=template.title,
            status="failed",
            blast_radius_role=template.blast_radius_role,
            error=str(exc),
        )

    return DiagnosticQueryResult(
        template_code=template.code,
        title=template.title,
        status="ok",
        blast_radius_role=template.blast_radius_role,
        result=result,
    )


def calculate_blast_radius(
    queries: Sequence[DiagnosticQueryResult],
    *,
    now: datetime | None = None,
) -> BlastRadius:
    """Aggregate deterministic impact from successful ``impact`` templates.

    Only rows from templates marked ``impact`` contribute. Context and
    alternative templates remain available in the report but cannot inflate the
    blast radius. Order quantities are deduplicated by ``(order_number,
    sku_code)``; orphaned allocation units are added only for positions not
    already represented by an active order row.
    """
    reference_now = now if now is not None else datetime.now(UTC)
    if reference_now.tzinfo is None or reference_now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")

    order_ids: set[str] = set()
    warehouses: set[str] = set()
    skus: set[str] = set()
    order_units: dict[tuple[str, str], int] = {}
    order_positions: set[tuple[str, str]] = set()
    drift_units: dict[tuple[str, str], int] = {}
    sla_breach_imminent = False

    for query in queries:
        if query.status != "ok" or query.result is None:
            continue
        if query.blast_radius_role != "impact":
            continue
        for row_index, row in enumerate(query.result.rows):
            order_number = _row_text(row, "order_number")
            warehouse_code = _row_text(row, "warehouse_code") or _row_text(
                row, "assigned_warehouse"
            )
            sku_code = _row_text(row, "sku_code")

            if order_number is not None:
                order_ids.add(order_number)
            if warehouse_code is not None:
                warehouses.add(warehouse_code)
            if sku_code is not None:
                skus.add(sku_code)

            quantity = _row_int(row, "ordered_qty")
            if quantity is None:
                quantity = _row_int(row, "quantity_text")
            if quantity is not None and quantity > 0:
                if order_number is not None and sku_code is not None:
                    unit_key = (order_number, sku_code)
                elif order_number is not None:
                    unit_key = (order_number, "")
                elif sku_code is not None:
                    unit_key = ("", sku_code)
                else:
                    unit_key = (query.template_code, f"row-{row_index}")
                order_units[unit_key] = max(order_units.get(unit_key, 0), quantity)
                if warehouse_code is not None and sku_code is not None:
                    order_positions.add((warehouse_code, sku_code))

            recorded_allocated = _row_int(row, "recorded_allocated")
            true_open_allocated = _row_int(row, "true_open_allocated")
            if recorded_allocated is not None and true_open_allocated is not None:
                orphaned_units = max(recorded_allocated - true_open_allocated, 0)
                if orphaned_units > 0:
                    position = (warehouse_code or "", sku_code or "")
                    drift_units[position] = max(
                        drift_units.get(position, 0),
                        orphaned_units,
                    )

            if _sla_is_imminent(row, reference_now):
                sla_breach_imminent = True

    impacted_units = sum(order_units.values())
    for position, orphaned_units in drift_units.items():
        if position not in order_positions:
            impacted_units += orphaned_units

    return BlastRadius(
        affected_order_ids=sorted(order_ids),
        affected_warehouses=sorted(warehouses),
        affected_skus=sorted(skus),
        impacted_units=impacted_units,
        sla_breach_imminent=sla_breach_imminent,
    )


def _extract_parameter_names(sql: str) -> tuple[str, ...]:
    """Return unique ``:name`` bind parameters in first-occurrence order."""
    names: list[str] = []
    seen: set[str] = set()
    for match in _PARAMETER_PATTERN.finditer(sql):
        name = match.group(1)
        if name not in seen:
            seen.add(name)
            names.append(name)
    return tuple(names)


def _normalize_code(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    return normalized or None


def _row_text(row: Mapping[str, JsonValue], key: str) -> str | None:
    value = row.get(key)
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _row_int(row: Mapping[str, JsonValue], key: str) -> int | None:
    value = row.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _row_float(row: Mapping[str, JsonValue], key: str) -> float | None:
    value = row.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _parse_datetime(value: JsonValue) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _sla_is_imminent(row: Mapping[str, JsonValue], now: datetime) -> bool:
    minutes_remaining = _row_float(row, "sla_minutes_remaining")
    if minutes_remaining is not None:
        return minutes_remaining * 60 <= SLA_BREACH_IMMINENT_SECONDS
    due_at = _parse_datetime(row.get("sla_due_at"))
    if due_at is None:
        return False
    return (due_at - now).total_seconds() <= SLA_BREACH_IMMINENT_SECONDS


_validate_registry()
