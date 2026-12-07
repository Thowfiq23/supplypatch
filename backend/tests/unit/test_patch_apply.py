"""Offline unit coverage for T4.2 apply contracts and the RCA renderer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.core.errors import ConflictError, ValidationError
from app.models import Incident, IncidentLog, PatchAuditLog, TriageRun
from app.schemas.patch import ApplyPatchRequest, PatchAuditRead
from app.schemas.triage import ProposedRemediation, TriagePlanOutput
from app.services.patch_applier import (
    _normalize_operator_note,
    _parse_plan,
    _utc_now,
    apply_remediation,
)
from app.services.rca_exporter import export_rca, render_rca_markdown

pytestmark = pytest.mark.unit


def _plan() -> TriagePlanOutput:
    """Build one schema-valid remediation plan for renderer tests."""
    return TriagePlanOutput(
        root_cause="Recorded allocation diverged from the true open allocation.",
        contributing_factors=["Cancellation race left orphaned allocation."],
        cited_runbook_codes=["SOP-INV-002"],
        confidence_score=0.91,
        remediation=ProposedRemediation(
            action_type="RECONCILE_ALLOCATED_INVENTORY",
            target_ids=["WH-CHN-01"],
            parameters={"reconcile_source": "active_order_items"},
            explanation="Recompute allocated quantity from active order items.",
            rollback_strategy="Restore the previous allocated quantity from the audit snapshot.",
        ),
        customer_rca_markdown=(
            "# Customer RCA\n\nAllocation drift was corrected and the incident resolved."
        ),
    )


def _fixtures(
    *,
    with_audit: bool = True,
) -> tuple[
    Incident,
    TriageRun,
    TriagePlanOutput,
    PatchAuditLog | None,
    list[IncidentLog],
    datetime,
]:
    """Build detached model rows without touching a database."""
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    incident = Incident(
        id=uuid4(),
        incident_key="SP-1002",
        title="Orphaned allocation | negative ATP drift",
        description="An order cancellation left inventory allocated after the order closed.",
        severity="P1",
        status="RESOLVED" if with_audit else "PATCH_READY",
        correlation_id="corr-sp-1002-atp-drift",
        error_code="ATP_INVARIANT_BREACH",
        sla_due_at=now + timedelta(minutes=30),
        created_at=now - timedelta(minutes=9),
        resolved_at=now if with_audit else None,
    )
    plan = _plan()
    triage_run = TriageRun(
        id=uuid4(),
        incident_id=incident.id,
        llm_provider="mock",
        llm_model="mock-triage-v1",
        diagnostic_results={
            "queries": [
                {
                    "template_code": "baseline_atp_drift",
                    "title": "ATP drift scan",
                    "status": "ok",
                    "blast_radius_role": "impact",
                    "result": {
                        "columns": ["sku_code", "available_to_promise"],
                        "rows": [{"sku_code": "SKU-1002", "available_to_promise": -3}],
                        "row_count": 1,
                        "duration_ms": 12.5,
                        "truncated": False,
                    },
                }
            ]
        },
        blast_radius={
            "affected_order_ids": ["ORD-2026-1002"],
            "affected_warehouses": ["WH-CHN-01"],
            "affected_skus": ["SKU-1002"],
            "impacted_units": 3,
            "sla_breach_imminent": True,
        },
        retrieved_runbooks={
            "runbooks": [
                {
                    "runbook_code": "SOP-INV-002",
                    "title": "ATP reconciliation",
                    "score": 0.87,
                    "content_markdown": "Recompute allocation from active order items.",
                }
            ]
        },
        triage_plan=plan.model_dump(mode="json"),
        critic_status="APPROVED_FOR_DRYRUN",
        critic_notes="Deterministic critic approved the plan.",
        duration_ms=42,
        created_at=now - timedelta(minutes=5),
    )
    audit_log = (
        PatchAuditLog(
            id=uuid4(),
            incident_id=incident.id,
            triage_run_id=triage_run.id,
            action_type="RECONCILE_ALLOCATED_INVENTORY",
            executed_sql_summary="Recomputed allocated_qty for one inventory row.",
            before_snapshot={"inventory": [{"sku_code": "SKU-1002", "recorded_allocated": 93}]},
            after_snapshot={
                "inventory": [{"sku_code": "SKU-1002", "recorded_allocated": 0}],
                "skipped_entries": [{"idempotency_key": "chaos-inc03-unknown-sku"}],
            },
            rollback_strategy="Restore the previous allocated quantity from the audit snapshot.",
            operator_note="Reviewed the diff and approved.",
            applied_at=now,
        )
        if with_audit
        else None
    )
    logs = [
        IncidentLog(
            id=1,
            incident_id=incident.id,
            correlation_id=incident.correlation_id,
            service="inventory-auditor",
            level="CRITICAL",
            event="atp.invariant.breach",
            message="Recorded allocation differs from open order-item allocation.",
            context_json={},
            created_at=now - timedelta(minutes=8),
        )
    ]
    return incident, triage_run, plan, audit_log, logs, now


def test_apply_patch_request_forbids_extra_fields_and_blank_tokens() -> None:
    """The apply contract rejects unknown keys and empty approval tokens."""
    with pytest.raises(PydanticValidationError):
        ApplyPatchRequest(approval_token="", operator_note="")
    with pytest.raises(PydanticValidationError):
        ApplyPatchRequest.model_validate(
            {"approval_token": "v1.token.signature", "unexpected": True}
        )


def test_apply_patch_request_bounds_operator_note() -> None:
    """Operator notes are bounded so audit rows cannot grow unbounded."""
    with pytest.raises(PydanticValidationError):
        ApplyPatchRequest(approval_token="v1.token.signature", operator_note="x" * 2001)


def test_patch_audit_read_rejects_unknown_action_types() -> None:
    """The audit list contract only exposes allowlisted action types."""
    _, _, _, audit_log, _, _ = _fixtures()
    assert audit_log is not None
    payload = {
        "id": audit_log.id,
        "incident_id": audit_log.incident_id,
        "incident_key": "SP-1002",
        "triage_run_id": audit_log.triage_run_id,
        "action_type": "DROP TABLE incidents",
        "executed_sql_summary": audit_log.executed_sql_summary,
        "before_snapshot": audit_log.before_snapshot,
        "after_snapshot": audit_log.after_snapshot,
        "rollback_strategy": audit_log.rollback_strategy,
        "operator_note": audit_log.operator_note,
        "applied_at": audit_log.applied_at,
    }
    with pytest.raises(PydanticValidationError):
        PatchAuditRead.model_validate(payload)


def test_render_rca_markdown_contains_all_required_sections() -> None:
    """The exporter renders summary, evidence, patch diff, and follow-ups."""
    incident, triage_run, plan, audit_log, logs, now = _fixtures()

    markdown = render_rca_markdown(
        incident=incident,
        triage_run=triage_run,
        plan=plan,
        audit_log=audit_log,
        logs=logs,
        generated_at=now,
    )

    headings = [
        "# Root Cause Analysis — SP-1002",
        "## 1. Summary",
        "## 2. Timeline",
        "## 3. Root Cause vs. Contributing Factors",
        "## 4. Blast Radius",
        "## 5. SQL Evidence",
        "## 6. Cited SOPs",
        "## 7. Applied Patch Diff",
        "## 8. Follow-Up Actions",
    ]
    for heading in headings:
        assert heading in markdown
    assert "Orphaned allocation \\| negative ATP drift" in markdown
    assert "Recorded allocation diverged from the true open allocation." in markdown
    assert "SOP-INV-002" in markdown
    assert "baseline_atp_drift" in markdown
    assert "SELECT" in markdown
    assert "SKU-1002" in markdown
    assert "Reviewed the diff and approved." in markdown
    assert "chaos-inc03-unknown-sku" in markdown
    assert "Restore the previous allocated quantity from the audit snapshot." in markdown


def test_render_rca_markdown_without_audit_reports_pending_patch() -> None:
    """An unapplied incident still exports a report with a pending outcome."""
    incident, triage_run, plan, audit_log, logs, now = _fixtures(with_audit=False)

    markdown = render_rca_markdown(
        incident=incident,
        triage_run=triage_run,
        plan=plan,
        audit_log=audit_log,
        logs=logs,
        generated_at=now,
    )

    assert "No patch has been applied to this incident yet." in markdown
    assert "Complete the transactional dry-run" in markdown


def test_render_rca_markdown_handles_missing_runbooks_and_queries() -> None:
    """Missing evidence degrades cleanly instead of raising."""
    incident, triage_run, plan, audit_log, logs, now = _fixtures()
    triage_run.diagnostic_results = {}
    triage_run.retrieved_runbooks = {}

    markdown = render_rca_markdown(
        incident=incident,
        triage_run=triage_run,
        plan=plan,
        audit_log=audit_log,
        logs=logs,
        generated_at=now,
    )

    assert "No diagnostic queries were persisted" in markdown
    assert "runbook excerpts were not persisted" in markdown


def test_normalize_operator_note_trims_and_bounds_length() -> None:
    """The service-level note guard mirrors the Pydantic contract."""
    assert _normalize_operator_note("  reviewed  ") == "reviewed"
    with pytest.raises(ValidationError) as exc_info:
        _normalize_operator_note("x" * 2001)
    assert exc_info.value.status_code == 422


def test_parse_plan_maps_corrupted_json_to_conflict() -> None:
    """A corrupted persisted plan never reaches a remediation handler."""
    run_id = uuid4()
    run = TriageRun(id=run_id, triage_plan={"not": "a triage plan"})

    with pytest.raises(ConflictError) as exc_info:
        _parse_plan(run)

    assert exc_info.value.status_code == 409
    assert exc_info.value.details["triage_run_id"] == str(run_id)


def test_utc_now_rejects_naive_datetimes() -> None:
    """Naive clocks are rejected before any transaction is opened."""
    naive = datetime(2026, 12, 6, 12, 0, tzinfo=UTC).replace(tzinfo=None)

    with pytest.raises(ValueError, match="timezone-aware"):
        _utc_now(naive)


async def test_apply_remediation_rejects_naive_now_before_database_access() -> None:
    """The public apply entry point validates ``now`` before the engine."""
    naive = datetime(2026, 12, 6, 12, 0, tzinfo=UTC).replace(tzinfo=None)

    with pytest.raises(ValueError, match="timezone-aware"):
        await apply_remediation(uuid4(), approval_token="v1.token.signature", now=naive)


async def test_export_rca_rejects_naive_now_before_database_access() -> None:
    """The RCA entry point validates ``now`` before the read-only engine."""
    naive = datetime(2026, 12, 6, 12, 0, tzinfo=UTC).replace(tzinfo=None)

    with pytest.raises(ValueError, match="timezone-aware"):
        await export_rca(uuid4(), now=naive)
