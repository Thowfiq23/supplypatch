"""Integration coverage for read-only DB role enforcement and diagnostics.

The first half proves the PostgreSQL-level safety net directly on
``readonly_engine`` (bypassing ``sqlglot``). The second half exercises the
whitelisted diagnostic toolkit against real Chaos Lab scenarios.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.copilot.diagnostics import (
    DiagnosticParameters,
    DiagnosticQueryResult,
    run_readonly_diagnostics,
)
from app.core.config import settings
from app.core.database import readonly_engine, readonly_session_factory
from app.safety.readonly import execute_readonly_query
from app.schemas.triage import BlastRadius
from app.services import chaos_service

pytestmark = pytest.mark.integration

INC01_ORDER_NUMBERS = ("ORD-2026-9101", "ORD-2026-9102", "ORD-2026-9103")
INC03_ORDER_NUMBERS = ("ORD-2026-9001", "ORD-2026-9002", "ORD-2026-9003")


@pytest.fixture
async def clean_sandbox() -> AsyncIterator[None]:
    """Reset Chaos Lab artifacts before and after scenario diagnostics."""
    await chaos_service.reset_chaos()
    yield
    await chaos_service.reset_chaos()


def _statuses(report_queries: list[DiagnosticQueryResult]) -> dict[str, DiagnosticQueryResult]:
    return {query.template_code: query for query in report_queries}


async def test_readonly_role_identity_and_transaction_settings() -> None:
    async with readonly_session_factory() as session:
        row = (
            (
                await session.execute(
                    text(
                        """
                    SELECT current_user AS role,
                           current_setting('transaction_read_only') AS read_only,
                           (SELECT setting::INT FROM pg_settings
                            WHERE name = 'statement_timeout') AS timeout_ms
                    LIMIT 1
                    """
                    )
                )
            )
            .mappings()
            .one()
        )

    assert row["role"] == settings.db_readonly_user
    assert row["read_only"] == "on"
    assert row["timeout_ms"] == settings.db_diagnostic_statement_timeout_ms


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE warehouses SET is_active = FALSE WHERE code = 'WH-CHN-01'",
        "INSERT INTO warehouses (code, name, city, region) VALUES ('WH-TEST-99', 'x', 'x', 'x')",
        "DELETE FROM warehouses WHERE code = 'WH-CHN-01'",
        "CREATE TABLE readonly_role_should_not_create (id INT)",
        "SELECT * FROM warehouses FOR UPDATE",
    ],
    ids=["update", "insert", "delete", "ddl", "locking-select"],
)
async def test_readonly_role_rejects_direct_writes(statement: str) -> None:
    """Bypass sqlglot entirely: PostgreSQL itself must reject the write."""
    with pytest.raises(DBAPIError) as exc_info:
        async with readonly_engine.begin() as connection:
            await connection.execute(text(statement))

    error = exc_info.value
    sqlstate = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
    assert sqlstate == "25006"
    assert "read-only transaction" in str(error).lower()


async def test_rejected_write_leaves_warehouse_untouched() -> None:
    with pytest.raises(DBAPIError):
        async with readonly_engine.begin() as connection:
            await connection.execute(
                text("UPDATE warehouses SET is_active = FALSE WHERE code = 'WH-CHN-01'")
            )

    result = await execute_readonly_query(
        "SELECT is_active FROM warehouses WHERE code = 'WH-CHN-01' LIMIT 1"
    )

    assert result.rows == [{"is_active": True}]


async def test_diagnostics_baseline_is_clean_after_reset(clean_sandbox: None) -> None:
    report = await run_readonly_diagnostics()

    assert report.scenario_code is None
    assert report.error_code is None
    assert [query.template_code for query in report.queries] == [
        "baseline_stuck_orders",
        "baseline_atp_drift",
    ]
    assert all(query.status == "ok" for query in report.queries)
    assert report.blast_radius == BlastRadius()


async def test_diagnostics_detect_inc01_lock_contention(clean_sandbox: None) -> None:
    await chaos_service.trigger_scenario("INC-01")

    report = await run_readonly_diagnostics(
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        parameters=DiagnosticParameters(
            warehouse_code="WH-CHN-01",
            sku_code="SKU-1001",
        ),
    )
    statuses = _statuses(report.queries)

    assert all(query.status == "ok" for query in report.queries)
    stuck = statuses["baseline_stuck_orders"].result
    assert stuck is not None
    assert stuck.row_count == 3
    assert {row["order_number"] for row in stuck.rows} == set(INC01_ORDER_NUMBERS)

    allocation = statuses["inc01_inventory_allocation"].result
    assert allocation is not None
    assert allocation.row_count == 1
    assert allocation.rows[0]["warehouse_code"] == "WH-CHN-01"
    assert allocation.rows[0]["sku_code"] == "SKU-1001"

    assert report.blast_radius.affected_order_ids == sorted(INC01_ORDER_NUMBERS)
    assert report.blast_radius.affected_warehouses == ["WH-CHN-01"]
    assert report.blast_radius.affected_skus == ["SKU-1001"]
    assert report.blast_radius.impacted_units == 5
    assert report.blast_radius.sla_breach_imminent is True


async def test_diagnostics_detect_inc02_atp_drift(clean_sandbox: None) -> None:
    await chaos_service.trigger_scenario("INC-02")

    report = await run_readonly_diagnostics(
        scenario_code="INC-02",
        error_code="ATP_INVARIANT_BREACH",
        parameters=DiagnosticParameters(sku_code="SKU-1002"),
    )
    statuses = _statuses(report.queries)

    assert all(query.status == "ok" for query in report.queries)
    drift = statuses["baseline_atp_drift"].result
    assert drift is not None
    assert drift.row_count >= 1
    drift_row = next(row for row in drift.rows if row["sku_code"] == "SKU-1002")
    assert drift_row["recorded_allocated"] > drift_row["true_open_allocated"]
    assert drift_row["current_atp"] < 0

    cancelled = statuses["inc02_cancelled_allocations"].result
    assert cancelled is not None
    assert cancelled.row_count == 2
    assert {row["order_number"] for row in cancelled.rows} == {"ORD-2026-1002"}

    assert "SKU-1002" in report.blast_radius.affected_skus
    assert report.blast_radius.impacted_units >= 1


async def test_diagnostics_detect_inc03_failed_dlq(clean_sandbox: None) -> None:
    await chaos_service.trigger_scenario("INC-03")

    report = await run_readonly_diagnostics(
        scenario_code="INC-03",
        error_code="EDI_SCHEMA_VALIDATION_FAILED",
    )
    statuses = _statuses(report.queries)

    assert all(query.status == "ok" for query in report.queries)
    dlq = statuses["edi_failed_dlq"].result
    assert dlq is not None
    assert dlq.row_count == 6
    assert {row["order_number"] for row in dlq.rows} >= set(INC03_ORDER_NUMBERS)
    assert set(INC03_ORDER_NUMBERS) <= set(report.blast_radius.affected_order_ids)
    assert report.blast_radius.impacted_units >= 3


async def test_diagnostics_detect_inc04_statement_timeout_evidence(
    clean_sandbox: None,
) -> None:
    await chaos_service.trigger_scenario("INC-04")

    report = await run_readonly_diagnostics(
        scenario_code="INC-04",
        error_code="QUERY_TIMEOUT_EXCEEDED",
    )
    statuses = _statuses(report.queries)

    assert all(query.status == "ok" for query in report.queries)
    table_sizes = statuses["perf_table_sizes"].result
    assert table_sizes is not None
    assert table_sizes.row_count >= 1
    assert {row["table_name"] for row in table_sizes.rows} >= {
        "inventory_ledger",
        "incident_logs",
    }
    indexes = statuses["perf_indexes"].result
    assert indexes is not None
    assert indexes.row_count >= 1


async def test_diagnostics_detect_inc05_stockout(clean_sandbox: None) -> None:
    await chaos_service.trigger_scenario("INC-05")

    report = await run_readonly_diagnostics(
        scenario_code="INC-05",
        error_code="STOCKOUT_ALLOCATION_FAILED",
        parameters=DiagnosticParameters(
            order_number="ORD-2026-9005",
            warehouse_code="WH-CHN-01",
            sku_code="SKU-1008",
        ),
    )
    statuses = _statuses(report.queries)

    assert all(query.status == "ok" for query in report.queries)
    context = statuses["sla_order_context"].result
    assert context is not None
    assert context.row_count == 1
    assert context.rows[0]["status"] == "BACKORDERED"
    assert context.rows[0]["priority"] == "EXPEDITED"
    assert context.rows[0]["sla_minutes_remaining"] <= 45

    items = statuses["sla_order_items"].result
    assert items is not None
    assert items.row_count == 1
    assert items.rows[0]["sku_code"] == "SKU-1008"
    assert items.rows[0]["ordered_qty"] == 6

    alternative = statuses["sla_alternative_atp"].result
    assert alternative is not None
    assert alternative.row_count >= 1

    assert report.blast_radius.affected_order_ids == ["ORD-2026-9005"]
    assert report.blast_radius.affected_skus == ["SKU-1008"]
    assert report.blast_radius.impacted_units == 6
    assert report.blast_radius.sla_breach_imminent is True


async def test_diagnostics_skip_missing_context_parameters(clean_sandbox: None) -> None:
    report = await run_readonly_diagnostics(scenario_code="INC-05")
    statuses = _statuses(report.queries)

    for code in (
        "sla_order_context",
        "sla_alternative_atp",
        "sla_order_items",
        "sla_primary_inventory",
    ):
        assert statuses[code].status == "skipped"
        assert "Missing required parameters" in (statuses[code].error or "")

    assert statuses["baseline_stuck_orders"].status == "ok"
    assert statuses["baseline_atp_drift"].status == "ok"
    assert report.blast_radius == BlastRadius()
