from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.incident import IncidentRead
from app.schemas.sql import ReadOnlyQueryRequest, ReadOnlyQueryResult
from app.schemas.triage import (
    FALLBACK_RUNBOOK_CODE,
    FALLBACK_TARGET_ID,
    BlastRadius,
    LLMPlanResult,
    TriagePlanOutput,
    TriagePlanRequest,
    TriageRunbookContext,
)
from app.schemas.wms import InventoryRead, OrderCreate


def _valid_plan() -> dict[str, Any]:
    return {
        "root_cause": "Inventory allocation drift caused negative ATP.",
        "contributing_factors": ["Cancellation race"],
        "cited_runbook_codes": ["SOP-INV-002"],
        "confidence_score": 0.91,
        "remediation": {
            "action_type": "RECONCILE_ALLOCATED_INVENTORY",
            "target_ids": ["inv-1"],
            "parameters": {"warehouse_code": "WH-CHN-01"},
            "explanation": "Recompute allocated quantity from active order items.",
            "rollback_strategy": "Restore the previous allocated quantity from the audit snapshot.",
        },
        "customer_rca_markdown": "# RCA\n\nRoot cause and remediation details.",
    }


@pytest.mark.unit
def test_triage_plan_accepts_canonical_payload() -> None:
    plan = TriagePlanOutput.model_validate(_valid_plan())

    assert plan.remediation.action_type == "RECONCILE_ALLOCATED_INVENTORY"
    assert plan.cited_runbook_codes == ["SOP-INV-002"]
    assert plan.confidence_score == 0.91


@pytest.mark.unit
def test_triage_plan_rejects_extra_keys_at_every_level() -> None:
    top_level = _valid_plan()
    top_level["hallucinated_key"] = True
    with pytest.raises(ValidationError) as top_error:
        TriagePlanOutput.model_validate(top_level)
    assert top_error.value.errors()[0]["type"] == "extra_forbidden"

    remediation_level = _valid_plan()
    remediation_level["remediation"]["unexpected"] = "value"
    with pytest.raises(ValidationError) as remediation_error:
        TriagePlanOutput.model_validate(remediation_level)
    assert remediation_error.value.errors()[0]["type"] == "extra_forbidden"

    with pytest.raises(ValidationError) as blast_error:
        BlastRadius.model_validate(
            {
                "affected_order_ids": ["order-1"],
                "impacted_units": 1,
                "unexpected": True,
            }
        )
    assert blast_error.value.errors()[0]["type"] == "extra_forbidden"


@pytest.mark.unit
def test_triage_plan_rejects_invalid_action_type() -> None:
    plan = _valid_plan()
    plan["remediation"]["action_type"] = "DROP_TABLE"

    with pytest.raises(ValidationError) as exc_info:
        TriagePlanOutput.model_validate(plan)

    assert exc_info.value.errors()[0]["type"] == "literal_error"


@pytest.mark.unit
def test_triage_plan_rejects_empty_citations() -> None:
    plan = _valid_plan()
    plan["cited_runbook_codes"] = []

    with pytest.raises(ValidationError) as exc_info:
        TriagePlanOutput.model_validate(plan)

    assert exc_info.value.errors()[0]["type"] == "too_short"


@pytest.mark.unit
def test_triage_plan_rejects_confidence_above_one() -> None:
    plan = _valid_plan()
    plan["confidence_score"] = 1.01

    with pytest.raises(ValidationError) as exc_info:
        TriagePlanOutput.model_validate(plan)

    assert exc_info.value.errors()[0]["type"] == "less_than_equal"


@pytest.mark.unit
def test_triage_plan_rejects_empty_target_ids() -> None:
    plan = _valid_plan()
    plan["remediation"]["target_ids"] = []

    with pytest.raises(ValidationError) as exc_info:
        TriagePlanOutput.model_validate(plan)

    assert exc_info.value.errors()[0]["type"] == "too_short"


@pytest.mark.unit
def test_remediation_parameters_must_be_primitive() -> None:
    plan = _valid_plan()
    plan["remediation"]["parameters"] = {"nested": {"not": "primitive"}}

    with pytest.raises(ValidationError):
        TriagePlanOutput.model_validate(plan)


@pytest.mark.unit
def test_manual_escalation_plan_is_schema_valid_and_safe() -> None:
    plan = TriagePlanOutput.manual_escalation(
        incident_key="SP-1001",
        reason="The LLM response failed Pydantic validation after one retry.",
        cited_runbook_codes=["SOP-LOCK-001", " SOP-LOCK-001 ", ""],
    )

    assert plan.remediation.action_type == "MANUAL_ESCALATION_ONLY"
    assert plan.confidence_score == 0.0
    assert plan.cited_runbook_codes == ["SOP-LOCK-001"]
    assert plan.remediation.target_ids == ["SP-1001"]
    assert plan.remediation.parameters == {"manual_escalation": True}
    assert "Manual Escalation Required" in plan.customer_rca_markdown


@pytest.mark.unit
def test_manual_escalation_plan_uses_sentinels_when_context_is_empty() -> None:
    plan = TriagePlanOutput.manual_escalation(incident_key="  ")

    assert plan.cited_runbook_codes == [FALLBACK_RUNBOOK_CODE]
    assert plan.remediation.target_ids == [FALLBACK_TARGET_ID]
    assert plan.confidence_score == 0.0


@pytest.mark.unit
def test_triage_plan_request_forbids_extra_keys_and_bounds_runbooks() -> None:
    runbook = TriageRunbookContext(
        runbook_code="SOP-LOCK-001",
        title="Inventory Allocation Lock Contention",
        content_markdown="# SOP-LOCK-001",
    )
    request = TriagePlanRequest(
        incident_key="SP-1001",
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        target_ids=["ORD-2026-1001"],
        evidence={"blocking_pid": 1234},
        runbooks=[runbook, runbook, runbook],
    )
    assert request.runbooks[0].runbook_code == "SOP-LOCK-001"

    with pytest.raises(ValidationError) as extra_error:
        TriagePlanRequest(incident_key="SP-1001", unexpected=True)
    assert extra_error.value.errors()[0]["type"] == "extra_forbidden"

    with pytest.raises(ValidationError) as too_many_error:
        TriagePlanRequest(incident_key="SP-1001", runbooks=[runbook] * 4)
    assert too_many_error.value.errors()[0]["type"] == "too_long"

    with pytest.raises(ValidationError) as scenario_error:
        TriagePlanRequest(incident_key="SP-1001", scenario_code="LOCK-01")
    assert scenario_error.value.errors()[0]["type"] == "string_pattern_mismatch"


@pytest.mark.unit
def test_llm_plan_result_enforces_fallback_invariants() -> None:
    fallback_plan = TriagePlanOutput.manual_escalation(incident_key="SP-1001")
    result = LLMPlanResult(
        plan=fallback_plan,
        provider="groq",
        model="llama-3.3-70b-versatile",
        attempts=2,
        used_fallback_plan=True,
        fallback_reason="validation_error",
    )
    assert result.plan.remediation.action_type == "MANUAL_ESCALATION_ONLY"

    with pytest.raises(ValidationError) as missing_reason:
        LLMPlanResult(
            plan=fallback_plan,
            provider="groq",
            model="llama-3.3-70b-versatile",
            attempts=2,
            used_fallback_plan=True,
        )
    assert missing_reason.value.errors()[0]["type"] == "value_error"

    with pytest.raises(ValidationError) as non_manual_action:
        LLMPlanResult(
            plan=TriagePlanOutput.model_validate(_valid_plan()),
            provider="groq",
            model="llama-3.3-70b-versatile",
            attempts=1,
            used_fallback_plan=True,
            fallback_reason="validation_error",
        )
    assert non_manual_action.value.errors()[0]["type"] == "value_error"

    with pytest.raises(ValidationError) as stray_reason:
        LLMPlanResult(
            plan=TriagePlanOutput.model_validate(_valid_plan()),
            provider="groq",
            model="llama-3.3-70b-versatile",
            attempts=1,
            fallback_reason="validation_error",
        )
    assert stray_reason.value.errors()[0]["type"] == "value_error"


@pytest.mark.unit
def test_order_create_normalizes_utc_and_rejects_naive_datetime() -> None:
    order = OrderCreate(
        customer_name="Alice",
        ship_to_city="Chennai",
        sla_due_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        items=[{"sku_code": "SKU-1001", "ordered_qty": 2}],
    )
    assert order.sla_due_at.tzinfo is not None

    with pytest.raises(ValidationError, match="timezone-aware"):
        OrderCreate(
            customer_name="Alice",
            ship_to_city="Chennai",
            sla_due_at=datetime.fromisoformat("2026-01-01T12:00:00"),
            items=[{"sku_code": "SKU-1001", "ordered_qty": 2}],
        )


@pytest.mark.unit
def test_order_create_rejects_duplicate_skus_and_extra_keys() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        OrderCreate(
            customer_name="Alice",
            ship_to_city="Chennai",
            sla_due_at=datetime.now(UTC),
            items=[
                {"sku_code": "SKU-1001", "ordered_qty": 1},
                {"sku_code": "SKU-1001", "ordered_qty": 2},
            ],
        )

    with pytest.raises(ValidationError) as exc_info:
        OrderCreate(
            customer_name="Alice",
            ship_to_city="Chennai",
            sla_due_at=datetime.now(UTC),
            items=[{"sku_code": "SKU-1001", "ordered_qty": 1}],
            unexpected=True,
        )
    assert exc_info.value.errors()[0]["type"] == "extra_forbidden"


@pytest.mark.unit
def test_read_only_query_contracts_validate_bounds_and_extra_keys() -> None:
    request = ReadOnlyQueryRequest(sql="SELECT 1 LIMIT 1", parameters={"value": 1})
    assert request.max_rows == 100

    with pytest.raises(ValidationError) as max_error:
        ReadOnlyQueryRequest(sql="SELECT 1 LIMIT 1", max_rows=101)
    assert max_error.value.errors()[0]["type"] == "less_than_equal"

    with pytest.raises(ValidationError) as min_error:
        ReadOnlyQueryRequest(sql="SELECT 1 LIMIT 1", max_rows=0)
    assert min_error.value.errors()[0]["type"] == "greater_than_equal"

    with pytest.raises(ValidationError) as extra_error:
        ReadOnlyQueryRequest(sql="SELECT 1 LIMIT 1", unexpected=True)
    assert extra_error.value.errors()[0]["type"] == "extra_forbidden"

    result = ReadOnlyQueryResult(
        columns=["value"],
        rows=[{"value": 1}],
        row_count=1,
        duration_ms=1.25,
    )
    assert result.rows == [{"value": 1}]


@pytest.mark.unit
def test_inventory_read_forbids_extra_fields() -> None:
    payload = {
        "id": uuid4(),
        "warehouse_id": uuid4(),
        "warehouse_code": "WH-CHN-01",
        "warehouse_name": "Chennai Fulfillment Hub",
        "warehouse_city": "Chennai",
        "sku_id": uuid4(),
        "sku_code": "SKU-1001",
        "sku_name": "Running Shoe",
        "sku_category": "Footwear",
        "on_hand_qty": 100,
        "allocated_qty": 20,
        "available_to_promise": 80,
        "safety_stock": 15,
        "reorder_point": 30,
        "is_low_stock": False,
        "version": 1,
        "updated_at": datetime.now(UTC),
    }
    position = InventoryRead.model_validate(payload)
    assert position.available_to_promise == 80

    payload["unexpected"] = True
    with pytest.raises(ValidationError) as exc_info:
        InventoryRead.model_validate(payload)
    assert exc_info.value.errors()[0]["type"] == "extra_forbidden"


@pytest.mark.unit
def test_incident_read_supports_orm_attributes() -> None:
    incident = SimpleNamespace(
        id=uuid4(),
        incident_key="SP-1001",
        scenario_code="INC-01",
        title="Lock contention",
        description="Blocking lock detected.",
        severity="P1",
        status="OPEN",
        correlation_id="corr-1",
        error_code="DB_LOCK_TIMEOUT",
        sla_due_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
        resolved_at=None,
    )

    read = IncidentRead.model_validate(incident)
    assert read.incident_key == "SP-1001"
    assert read.sla_remaining_seconds is None
