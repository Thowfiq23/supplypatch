"""Offline tests for diagnostic selection, execution, and blast-radius math."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from app.copilot import diagnostics
from app.copilot.diagnostics import (
    DIAGNOSTIC_TEMPLATES,
    BlastRadiusRole,
    DiagnosticParameters,
    DiagnosticQueryResult,
    DiagnosticReport,
    DiagnosticTemplate,
    calculate_blast_radius,
    run_readonly_diagnostics,
    select_diagnostic_templates,
)
from app.safety.readonly import ReadOnlyQueryError
from app.safety.sql_guard import validate_select
from app.schemas.sql import ReadOnlyQueryResult
from app.schemas.triage import BlastRadius

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def _result(rows: list[dict[str, Any]]) -> ReadOnlyQueryResult:
    columns = sorted({key for row in rows for key in row})
    return ReadOnlyQueryResult(
        columns=columns,
        rows=rows,
        row_count=len(rows),
        duration_ms=1.0,
    )


def _query(
    template_code: str,
    rows: list[dict[str, Any]],
    *,
    role: BlastRadiusRole = "impact",
) -> DiagnosticQueryResult:
    return DiagnosticQueryResult(
        template_code=template_code,
        title=template_code,
        status="ok",
        blast_radius_role=role,
        result=_result(rows),
    )


def test_registered_templates_all_pass_sql_guard() -> None:
    for template in DIAGNOSTIC_TEMPLATES:
        assert validate_select(template.sql) == template.sql.strip()


def test_registered_template_codes_and_parameters_are_consistent() -> None:
    codes = [template.code for template in DIAGNOSTIC_TEMPLATES]
    assert len(codes) == len(set(codes))

    known_parameters = set(DiagnosticParameters.model_fields)
    for template in DIAGNOSTIC_TEMPLATES:
        assert set(template.parameter_names) <= known_parameters
        assert set(template.required_parameters) <= set(template.parameter_names)


def test_parameter_extraction_ignores_postgres_casts() -> None:
    template = diagnostics._TEMPLATE_BY_CODE["baseline_stuck_orders"]
    assert template.parameter_names == ("warehouse_code", "sku_code")


def test_selection_always_includes_baseline_templates() -> None:
    selected = select_diagnostic_templates()

    assert [template.code for template in selected] == [
        "baseline_stuck_orders",
        "baseline_atp_drift",
    ]


@pytest.mark.parametrize(
    ("scenario_code", "expected_codes"),
    [
        ("INC-01", {"lock_blocking_sessions", "inc01_inventory_allocation"}),
        ("INC-02", {"inc02_cancelled_allocations", "inc02_open_order_items"}),
        ("INC-03", {"edi_failed_dlq"}),
        ("INC-04", {"perf_active_sessions", "perf_table_sizes", "perf_indexes"}),
        (
            "INC-05",
            {
                "sla_order_context",
                "sla_alternative_atp",
                "sla_order_items",
                "sla_primary_inventory",
            },
        ),
    ],
)
def test_selection_includes_scenario_templates(
    scenario_code: str,
    expected_codes: set[str],
) -> None:
    selected = select_diagnostic_templates(scenario_code=scenario_code)
    codes = {template.code for template in selected}

    assert {"baseline_stuck_orders", "baseline_atp_drift"} <= codes
    assert expected_codes <= codes


@pytest.mark.parametrize(
    ("error_code", "expected_template"),
    [
        ("DB_LOCK_TIMEOUT", "lock_blocking_sessions"),
        ("LOCK_CONTENTION", "lock_blocking_sessions"),
        ("ATP_INVARIANT_BREACH", "inc02_cancelled_allocations"),
        ("NEGATIVE_ATP", "inc02_open_order_items"),
        ("EDI_SCHEMA_VALIDATION_FAILED", "edi_failed_dlq"),
        ("QUERY_TIMEOUT_EXCEEDED", "perf_active_sessions"),
        ("STATEMENT_TIMEOUT", "perf_indexes"),
        ("STOCKOUT_ALLOCATION_FAILED", "sla_order_context"),
        ("SLA_BREACH_RISK", "sla_alternative_atp"),
    ],
)
def test_selection_includes_error_code_templates(
    error_code: str,
    expected_template: str,
) -> None:
    codes = {template.code for template in select_diagnostic_templates(error_code=error_code)}

    assert expected_template in codes


def test_selection_deduplicates_scenario_and_error_overlap() -> None:
    selected = select_diagnostic_templates(
        scenario_code="INC-02",
        error_code="ATP_INVARIANT_BREACH",
    )
    codes = [template.code for template in selected]

    assert codes.count("inc02_cancelled_allocations") == 1
    assert codes.count("inc02_open_order_items") == 1


def test_selection_unknown_codes_falls_back_to_baseline() -> None:
    selected = select_diagnostic_templates(scenario_code="INC-99", error_code="UNKNOWN")

    assert [template.code for template in selected] == [
        "baseline_stuck_orders",
        "baseline_atp_drift",
    ]


def test_selection_normalizes_case_and_whitespace() -> None:
    selected = select_diagnostic_templates(
        scenario_code="  inc-01 ",
        error_code=" db_lock_timeout ",
    )
    codes = {template.code for template in selected}

    assert "lock_blocking_sessions" in codes
    assert "inc01_inventory_allocation" in codes


def test_diagnostic_parameters_normalize_blank_strings() -> None:
    parameters = DiagnosticParameters(
        warehouse_code="  WH-CHN-01  ",
        sku_code="   ",
        order_number=None,
    )

    assert parameters.warehouse_code == "WH-CHN-01"
    assert parameters.sku_code is None
    assert parameters.order_number is None


def test_diagnostic_parameters_reject_extra_keys() -> None:
    with pytest.raises(ValidationError) as exc_info:
        DiagnosticParameters.model_validate(
            {"warehouse_code": "WH-CHN-01", "sql": "DROP TABLE warehouses"}
        )

    assert exc_info.value.errors()[0]["type"] == "extra_forbidden"


def test_diagnostic_parameters_reject_overlong_codes() -> None:
    with pytest.raises(ValidationError) as exc_info:
        DiagnosticParameters(warehouse_code="W" * 21)

    assert exc_info.value.errors()[0]["type"] == "string_too_long"


async def test_execute_template_skips_missing_required_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template = diagnostics._TEMPLATE_BY_CODE["inc01_inventory_allocation"]
    called = False

    async def fake_execute(
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        max_rows: int = 100,
    ) -> ReadOnlyQueryResult:
        nonlocal called
        called = True
        await asyncio.sleep(0)
        return _result([])

    monkeypatch.setattr(diagnostics, "execute_readonly_query", fake_execute)

    result = await diagnostics._execute_template(template, DiagnosticParameters())

    assert result.status == "skipped"
    assert "warehouse_code" in (result.error or "")
    assert "sku_code" in (result.error or "")
    assert result.result is None
    assert called is False


async def test_execute_template_rejects_write_sql_before_opening_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template = DiagnosticTemplate(
        code="unsafe_template",
        title="Unsafe template",
        sql="DELETE FROM warehouses LIMIT 1",
    )
    called = False

    async def fake_execute(
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        max_rows: int = 100,
    ) -> ReadOnlyQueryResult:
        nonlocal called
        called = True
        await asyncio.sleep(0)
        return _result([])

    monkeypatch.setattr(diagnostics, "execute_readonly_query", fake_execute)

    result = await diagnostics._execute_template(template, DiagnosticParameters())

    assert result.status == "failed"
    assert "SQL guard rejected template" in (result.error or "")
    assert result.result is None
    assert called is False


async def test_execute_template_records_readonly_query_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template = diagnostics._TEMPLATE_BY_CODE["baseline_atp_drift"]

    async def fake_execute(
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        max_rows: int = 100,
    ) -> ReadOnlyQueryResult:
        await asyncio.sleep(0)
        raise ReadOnlyQueryError("Read-only diagnostic query failed.")

    monkeypatch.setattr(diagnostics, "execute_readonly_query", fake_execute)

    result = await diagnostics._execute_template(template, DiagnosticParameters())

    assert result.status == "failed"
    assert result.error == "Read-only diagnostic query failed."
    assert result.result is None


async def test_run_diagnostics_returns_ordered_ok_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def fake_execute(
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        max_rows: int = 100,
    ) -> ReadOnlyQueryResult:
        await asyncio.sleep(0)
        calls.append(sql)
        return _result([])

    monkeypatch.setattr(diagnostics, "execute_readonly_query", fake_execute)

    report = await run_readonly_diagnostics(
        scenario_code="  inc-01 ",
        error_code=" db_lock_timeout ",
        parameters=DiagnosticParameters(
            warehouse_code="WH-CHN-01",
            sku_code="SKU-1001",
        ),
    )

    assert report.scenario_code == "INC-01"
    assert report.error_code == "DB_LOCK_TIMEOUT"
    assert [query.template_code for query in report.queries] == [
        "baseline_stuck_orders",
        "baseline_atp_drift",
        "lock_blocking_sessions",
        "inc01_inventory_allocation",
    ]
    assert all(query.status == "ok" for query in report.queries)
    assert len(calls) == 4
    assert report.blast_radius == BlastRadius()


async def test_run_diagnostics_binds_only_template_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bindings_by_sql: dict[str, dict[str, object]] = {}

    async def fake_execute(
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        max_rows: int = 100,
    ) -> ReadOnlyQueryResult:
        await asyncio.sleep(0)
        bindings_by_sql[sql] = dict(parameters or {})
        return _result([])

    monkeypatch.setattr(diagnostics, "execute_readonly_query", fake_execute)

    await run_readonly_diagnostics(
        scenario_code="INC-01",
        parameters=DiagnosticParameters(
            warehouse_code="WH-CHN-01",
            sku_code="SKU-1001",
        ),
    )

    baseline_sql = diagnostics._TEMPLATE_BY_CODE["baseline_stuck_orders"].sql
    inventory_sql = diagnostics._TEMPLATE_BY_CODE["inc01_inventory_allocation"].sql
    assert bindings_by_sql[baseline_sql] == {
        "warehouse_code": "WH-CHN-01",
        "sku_code": "SKU-1001",
    }
    assert bindings_by_sql[inventory_sql] == {
        "warehouse_code": "WH-CHN-01",
        "sku_code": "SKU-1001",
    }


async def test_run_diagnostics_skips_templates_without_required_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_execute(
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        max_rows: int = 100,
    ) -> ReadOnlyQueryResult:
        await asyncio.sleep(0)
        return _result([])

    monkeypatch.setattr(diagnostics, "execute_readonly_query", fake_execute)

    report = await run_readonly_diagnostics(scenario_code="INC-05")
    statuses = {query.template_code: query.status for query in report.queries}

    assert statuses["baseline_stuck_orders"] == "ok"
    assert statuses["baseline_atp_drift"] == "ok"
    assert statuses["sla_order_context"] == "skipped"
    assert statuses["sla_alternative_atp"] == "skipped"
    assert statuses["sla_order_items"] == "skipped"
    assert statuses["sla_primary_inventory"] == "skipped"


def test_report_rejects_duplicate_template_codes() -> None:
    query = _query("baseline_atp_drift", [])

    with pytest.raises(ValidationError) as exc_info:
        DiagnosticReport(queries=[query, query])

    assert "unique" in str(exc_info.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"template_code": "x", "title": "x", "status": "ok"},
        {"template_code": "x", "title": "x", "status": "failed"},
        {
            "template_code": "x",
            "title": "x",
            "status": "failed",
            "result": _result([]),
            "error": "failed",
        },
    ],
)
def test_query_result_requires_consistent_outcome(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DiagnosticQueryResult.model_validate(payload)


def test_blast_radius_aggregates_impact_rows() -> None:
    queries = [
        _query(
            "baseline_stuck_orders",
            [
                {
                    "order_number": "ORD-1",
                    "warehouse_code": "WH-CHN-01",
                    "sku_code": "SKU-1001",
                    "ordered_qty": 2,
                    "sla_due_at": (NOW + timedelta(minutes=25)).isoformat(),
                },
                {
                    "order_number": "ORD-2",
                    "warehouse_code": "WH-CHN-01",
                    "sku_code": "SKU-1001",
                    "ordered_qty": 1,
                    "sla_due_at": (NOW + timedelta(minutes=60)).isoformat(),
                },
            ],
        ),
        _query(
            "baseline_atp_drift",
            [
                {
                    "warehouse_code": "WH-CHN-01",
                    "sku_code": "SKU-1002",
                    "recorded_allocated": 5,
                    "true_open_allocated": 2,
                }
            ],
        ),
    ]

    blast = calculate_blast_radius(queries, now=NOW)

    assert blast.affected_order_ids == ["ORD-1", "ORD-2"]
    assert blast.affected_warehouses == ["WH-CHN-01"]
    assert blast.affected_skus == ["SKU-1001", "SKU-1002"]
    assert blast.impacted_units == 6
    assert blast.sla_breach_imminent is True


def test_blast_radius_ignores_context_and_alternative_rows() -> None:
    queries = [
        _query(
            "inc02_cancelled_allocations",
            [
                {
                    "order_number": "ORD-CANCELLED",
                    "warehouse_code": "WH-CHN-01",
                    "sku_code": "SKU-1002",
                    "ordered_qty": 99,
                }
            ],
            role="context",
        ),
        _query(
            "sla_alternative_atp",
            [
                {
                    "warehouse_code": "WH-BLR-01",
                    "sku_code": "SKU-1008",
                    "ordered_qty": 99,
                }
            ],
            role="alternative",
        ),
    ]

    assert calculate_blast_radius(queries, now=NOW) == BlastRadius()


def test_blast_radius_deduplicates_same_order_and_sku() -> None:
    rows = [
        {
            "order_number": "ORD-1",
            "warehouse_code": "WH-CHN-01",
            "sku_code": "SKU-1001",
            "ordered_qty": 2,
        }
    ]
    queries = [
        _query("baseline_stuck_orders", rows),
        _query("sla_order_items", rows),
    ]

    blast = calculate_blast_radius(queries, now=NOW)

    assert blast.affected_order_ids == ["ORD-1"]
    assert blast.impacted_units == 2


def test_blast_radius_does_not_double_count_drift_for_order_position() -> None:
    queries = [
        _query(
            "baseline_stuck_orders",
            [
                {
                    "order_number": "ORD-1",
                    "warehouse_code": "WH-CHN-01",
                    "sku_code": "SKU-1001",
                    "ordered_qty": 2,
                }
            ],
        ),
        _query(
            "baseline_atp_drift",
            [
                {
                    "warehouse_code": "WH-CHN-01",
                    "sku_code": "SKU-1001",
                    "recorded_allocated": 7,
                    "true_open_allocated": 2,
                }
            ],
        ),
    ]

    assert calculate_blast_radius(queries, now=NOW).impacted_units == 2


def test_blast_radius_parses_edi_quantity_text() -> None:
    queries = [
        _query(
            "edi_failed_dlq",
            [
                {
                    "order_number": "ORD-1",
                    "sku_code": "SKU-1001",
                    "quantity_text": "five",
                },
                {
                    "order_number": "ORD-2",
                    "sku_code": "SKU-9999",
                    "quantity_text": "2",
                },
                {
                    "order_number": "ORD-3",
                    "sku_code": "SKU-1003",
                    "quantity_text": "1",
                },
            ],
        )
    ]

    blast = calculate_blast_radius(queries, now=NOW)

    assert blast.affected_order_ids == ["ORD-1", "ORD-2", "ORD-3"]
    assert blast.affected_skus == ["SKU-1001", "SKU-1003", "SKU-9999"]
    assert blast.impacted_units == 3


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [(0, True), (45, True), (46, False), (-10, True)],
)
def test_blast_radius_sla_from_minutes_remaining(
    minutes: int,
    expected: bool,
) -> None:
    queries = [_query("sla_order_context", [{"sla_minutes_remaining": minutes}])]

    assert calculate_blast_radius(queries, now=NOW).sla_breach_imminent is expected


def test_blast_radius_sla_from_due_at() -> None:
    queries = [
        _query(
            "baseline_stuck_orders",
            [{"sla_due_at": (NOW + timedelta(minutes=20)).isoformat()}],
        )
    ]

    assert calculate_blast_radius(queries, now=NOW).sla_breach_imminent is True


def test_blast_radius_rejects_naive_now() -> None:
    naive_now = datetime(2026, 12, 5, 12, 0)  # noqa: DTZ001 - deliberately naive

    with pytest.raises(ValueError, match="timezone-aware"):
        calculate_blast_radius([], now=naive_now)


def test_blast_radius_ignores_failed_and_skipped_queries() -> None:
    queries = [
        DiagnosticQueryResult(
            template_code="failed",
            title="Failed",
            status="failed",
            error="boom",
        ),
        DiagnosticQueryResult(
            template_code="skipped",
            title="Skipped",
            status="skipped",
            error="missing",
        ),
    ]

    assert calculate_blast_radius(queries, now=NOW) == BlastRadius()


def test_report_model_dump_is_json_serializable() -> None:
    report = DiagnosticReport(
        scenario_code="INC-01",
        queries=[_query("baseline_stuck_orders", [])],
        blast_radius=BlastRadius(affected_order_ids=["ORD-1"]),
    )

    serialized = json.dumps(report.model_dump(mode="json"))

    assert '"ORD-1"' in serialized
