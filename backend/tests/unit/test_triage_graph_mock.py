"""Offline end-to-end coverage for the five-node triage LangGraph workflow."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest

from app.copilot.diagnostics import DiagnosticQueryResult, DiagnosticReport
from app.copilot.graph import build_triage_graph
from app.copilot.llm_client import LLMClient, MockLLMClient
from app.copilot.nodes import (
    IncidentContext,
    TriageGraphState,
    TriageNodeSet,
)
from app.schemas.incident import IncidentLogRead, IncidentRead
from app.schemas.runbook import RunbookSearchResult
from app.schemas.sql import ReadOnlyQueryResult
from app.schemas.triage import (
    BlastRadius,
    LLMPlanResult,
    ProposedRemediation,
    TriagePlanOutput,
    TriagePlanRequest,
)

pytestmark = [pytest.mark.unit, pytest.mark.eval]

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
NODE_ORDER = [
    "collect_context",
    "run_readonly_diagnostics",
    "retrieve_runbooks",
    "synthesize_triage_plan",
    "safety_critic_gate",
]


def _incident(
    *,
    incident_id: UUID,
    scenario_code: str | None,
    error_code: str,
    status: Literal["OPEN", "TRIAGING", "PATCH_READY", "RESOLVED"] = "OPEN",
) -> IncidentRead:
    label = scenario_code or "unclassified"
    return IncidentRead(
        id=incident_id,
        incident_key=f"SP-{scenario_code[-2:] if scenario_code else '99'}",
        scenario_code=scenario_code,
        title=f"{label} supply chain incident",
        description="Deterministic fixture incident for the triage graph.",
        severity="P1",
        status=status,
        correlation_id=f"corr-{label.lower().replace(' ', '-')}",
        error_code=error_code,
        sla_due_at=NOW + timedelta(minutes=20),
        created_at=NOW - timedelta(minutes=10),
        resolved_at=None,
    )


def _log(
    incident_id: UUID,
    *,
    message: str = "Deterministic incident log.",
    context_json: dict[str, Any] | None = None,
) -> IncidentLogRead:
    return IncidentLogRead(
        id=1,
        incident_id=incident_id,
        correlation_id="corr-fixture",
        service="wms-allocator",
        level="ERROR",
        event="allocation.failed",
        message=message,
        context_json=context_json or {},
        created_at=NOW,
    )


def _report(
    *,
    scenario_code: str,
    error_code: str,
    rows: list[dict[str, Any]],
    blast_radius: BlastRadius,
) -> DiagnosticReport:
    query = DiagnosticQueryResult(
        template_code="fixture_query",
        title="Fixture diagnostic",
        status="ok",
        blast_radius_role="impact",
        result=ReadOnlyQueryResult(
            columns=sorted({key for row in rows for key in row}),
            rows=rows,
            row_count=len(rows),
            duration_ms=1.0,
        ),
    )
    return DiagnosticReport(
        scenario_code=scenario_code,
        error_code=error_code,
        queries=[query],
        blast_radius=blast_radius,
    )


def _runbook(code: str) -> RunbookSearchResult:
    return RunbookSearchResult(
        runbook_code=code,
        title=f"{code} runbook",
        score=0.91,
        content_markdown=f"# {code}\n\nDeterministic SOP content.",
    )


def _loader(context: IncidentContext) -> Any:
    async def load(_: UUID) -> IncidentContext:
        return context

    return load


def _diagnostics(
    report: DiagnosticReport,
    captured: list[Any] | None = None,
) -> Any:
    async def run(
        *,
        scenario_code: str | None = None,
        error_code: str | None = None,
        parameters: Any = None,
    ) -> DiagnosticReport:
        if captured is not None:
            captured.append(parameters)
        return report

    return run


def _retriever(runbooks: Sequence[RunbookSearchResult]) -> Any:
    async def retrieve(
        query: str,
        *,
        error_code: str | None = None,
        limit: int = 3,
    ) -> list[RunbookSearchResult]:
        return list(runbooks)

    return retrieve


def _nodes(
    *,
    context: IncidentContext,
    report: DiagnosticReport,
    runbooks: Sequence[RunbookSearchResult],
    llm_client: LLMClient | None = None,
    captured_parameters: list[Any] | None = None,
) -> TriageNodeSet:
    return TriageNodeSet(
        llm_client=llm_client or MockLLMClient(),
        context_loader=_loader(context),
        diagnostics_runner=_diagnostics(report, captured_parameters),
        runbook_retriever=_retriever(runbooks),
    )


async def _invoke(nodes: TriageNodeSet, incident_id: UUID) -> TriageGraphState:
    graph = build_triage_graph(nodes)
    return await graph.ainvoke({"incident_id": incident_id})


class _StubLLMClient(LLMClient):
    """Return one predetermined plan without network access."""

    def __init__(self, plan: TriagePlanOutput) -> None:
        self._plan = plan

    @property
    def provider_name(self) -> Literal["mock"]:
        return "mock"

    @property
    def model_name(self) -> str:
        return "stub-triage-plan-v1"

    async def synthesize_triage_plan(self, request: TriagePlanRequest) -> LLMPlanResult:
        return LLMPlanResult(
            plan=self._plan,
            provider="mock",
            model=self.model_name,
            attempts=1,
        )

    async def aclose(self) -> None:
        return None


def _plan(
    *,
    action_type: Literal[
        "RELEASE_STALE_LOCK_AND_REQUEUE",
        "RECONCILE_ALLOCATED_INVENTORY",
        "PATCH_AND_REPLAY_DLQ",
        "REROUTE_ORDER_WAREHOUSE",
        "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
        "MANUAL_ESCALATION_ONLY",
    ],
    cited_runbook_codes: list[str],
    target_ids: list[str],
) -> TriagePlanOutput:
    return TriagePlanOutput(
        root_cause="A deterministic root cause with sufficient detail for the incident.",
        contributing_factors=["A contributing factor."],
        cited_runbook_codes=cited_runbook_codes,
        confidence_score=0.88,
        remediation=ProposedRemediation(
            action_type=action_type,
            target_ids=target_ids,
            parameters={"fixture": True},
            explanation="A deterministic remediation explanation for this incident.",
            rollback_strategy="A deterministic rollback strategy for this incident.",
        ),
        customer_rca_markdown=(
            "# Incident RCA\n\nDetailed customer-facing root cause and remediation."
        ),
    )


SCENARIO_FIXTURES: tuple[
    tuple[str, str, str, str, list[dict[str, Any]], BlastRadius],
    ...,
] = (
    (
        "INC-01",
        "DB_LOCK_TIMEOUT",
        "SOP-LOCK-001",
        "RELEASE_STALE_LOCK_AND_REQUEUE",
        [
            {
                "order_number": "ORD-2026-9101",
                "warehouse_code": "WH-CHN-01",
                "sku_code": "SKU-1001",
                "ordered_qty": 2,
            }
        ],
        BlastRadius(
            affected_order_ids=["ORD-2026-9101"],
            affected_warehouses=["WH-CHN-01"],
            affected_skus=["SKU-1001"],
            impacted_units=2,
            sla_breach_imminent=True,
        ),
    ),
    (
        "INC-02",
        "ATP_INVARIANT_BREACH",
        "SOP-INV-002",
        "RECONCILE_ALLOCATED_INVENTORY",
        [
            {
                "order_number": "ORD-2026-1002",
                "warehouse_code": "WH-CHN-01",
                "sku_code": "SKU-1002",
                "recorded_allocated": 93,
                "true_open_allocated": 0,
            }
        ],
        BlastRadius(
            affected_order_ids=["ORD-2026-1002"],
            affected_warehouses=["WH-CHN-01"],
            affected_skus=["SKU-1002"],
            impacted_units=93,
        ),
    ),
    (
        "INC-03",
        "EDI_SCHEMA_VALIDATION_FAILED",
        "SOP-EDI-003",
        "PATCH_AND_REPLAY_DLQ",
        [
            {
                "order_number": "ORD-2026-9001",
                "dlq_id": "11111111-1111-1111-1111-111111111111",
                "sku_code": "SKU-1001",
                "quantity_text": "five",
            }
        ],
        BlastRadius(
            affected_order_ids=["ORD-2026-9001"],
            affected_skus=["SKU-1001"],
        ),
    ),
    (
        "INC-04",
        "QUERY_TIMEOUT_EXCEEDED",
        "SOP-PERF-004",
        "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
        [
            {"table_name": "inventory_ledger"},
            {"table_name": "incident_logs"},
            {"indexname": "idx_sop_fts"},
        ],
        BlastRadius(),
    ),
    (
        "INC-05",
        "STOCKOUT_ALLOCATION_FAILED",
        "SOP-SLA-005",
        "REROUTE_ORDER_WAREHOUSE",
        [
            {
                "order_number": "ORD-2026-9005",
                "warehouse_code": "WH-CHN-01",
                "sku_code": "SKU-1008",
                "ordered_qty": 6,
            }
        ],
        BlastRadius(
            affected_order_ids=["ORD-2026-9005"],
            affected_warehouses=["WH-CHN-01"],
            affected_skus=["SKU-1008"],
            impacted_units=6,
            sla_breach_imminent=True,
        ),
    ),
)


@pytest.mark.parametrize(
    ("scenario_code", "error_code", "runbook_code", "action_type", "rows", "blast_radius"),
    SCENARIO_FIXTURES,
)
async def test_graph_runs_all_five_nodes_for_each_scenario(
    scenario_code: str,
    error_code: str,
    runbook_code: str,
    action_type: str,
    rows: list[dict[str, Any]],
    blast_radius: BlastRadius,
) -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code=scenario_code,
            error_code=error_code,
        ),
        logs=[
            _log(
                incident_id,
                context_json={
                    "warehouse_code": "WH-CHN-01",
                    "sku_code": "SKU-1001",
                    "order_number": "ORD-2026-9101",
                },
            )
        ],
    )
    report = _report(
        scenario_code=scenario_code,
        error_code=error_code,
        rows=rows,
        blast_radius=blast_radius,
    )
    runbooks = [_runbook(runbook_code)]

    state = await _invoke(
        _nodes(context=context, report=report, runbooks=runbooks),
        incident_id,
    )

    assert state["critic_status"] == "APPROVED_FOR_DRYRUN"
    assert state["critic_notes"] == "All deterministic safety checks passed."
    assert state["triage_plan"].remediation.action_type == action_type
    assert state["triage_plan"].cited_runbook_codes == [runbook_code]
    assert state["triage_plan"].remediation.target_ids
    assert state["diagnostic_report"] == report
    assert state["blast_radius"] == blast_radius
    assert state["retrieved_runbooks"] == runbooks
    assert state["llm_result"].provider == "mock"
    assert [trace.node for trace in state["node_trace"]] == NODE_ORDER
    assert all(trace.status == "completed" for trace in state["node_trace"])


async def test_collect_context_redacts_secrets_and_extracts_parameters() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-01",
            error_code="DB_LOCK_TIMEOUT",
        ),
        logs=[
            _log(
                incident_id,
                message=(
                    "Lock held with gsk_" + "a" * 30 + " by ops@example.com on WH-CHN-01 / SKU-1001"
                ),
                context_json={
                    "warehouse_code": "WH-CHN-01",
                    "nested": {"sku_code": "SKU-1001", "api_key": "super-secret"},
                },
            )
        ],
    )
    report = _report(
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        rows=[],
        blast_radius=BlastRadius(),
    )
    captured: list[Any] = []

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            captured_parameters=captured,
        ),
        incident_id,
    )

    assert captured
    assert captured[0].warehouse_code == "WH-CHN-01"
    assert captured[0].sku_code == "SKU-1001"
    assert captured[0].order_number is None
    serialized_evidence = json.dumps(state["evidence"])
    assert "[REDACTED_GROQ_KEY]" in serialized_evidence
    assert "[REDACTED_EMAIL]" in serialized_evidence
    assert '"api_key": "[REDACTED]"' in serialized_evidence


async def test_critic_blocks_hallucinated_runbook_citation() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-01",
            error_code="DB_LOCK_TIMEOUT",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        rows=[{"order_number": "ORD-2026-9101"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9101"]),
    )
    plan = _plan(
        action_type="RELEASE_STALE_LOCK_AND_REQUEUE",
        cited_runbook_codes=["SOP-FAKE-999"],
        target_ids=["ORD-2026-9101"],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "Hallucinated runbook citation" in state["critic_notes"]
    assert "SOP-FAKE-999" in state["critic_notes"]


async def test_critic_blocks_targets_absent_from_diagnostic_evidence() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-01",
            error_code="DB_LOCK_TIMEOUT",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        rows=[{"order_number": "ORD-2026-9101"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9101"]),
    )
    plan = _plan(
        action_type="RELEASE_STALE_LOCK_AND_REQUEUE",
        cited_runbook_codes=["SOP-LOCK-001"],
        target_ids=["ORD-DOES-NOT-EXIST"],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "not present in diagnostic evidence" in state["critic_notes"]


async def test_critic_blocks_incompatible_action_type() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-01",
            error_code="DB_LOCK_TIMEOUT",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        rows=[{"order_number": "ORD-2026-9101"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9101"]),
    )
    plan = _plan(
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        cited_runbook_codes=["SOP-LOCK-001"],
        target_ids=["ORD-2026-9101"],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "not compatible" in state["critic_notes"]


async def test_critic_blocks_manual_escalation_fallback() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-02",
            error_code="ATP_INVARIANT_BREACH",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-02",
        error_code="ATP_INVARIANT_BREACH",
        rows=[{"sku_code": "SKU-1002"}],
        blast_radius=BlastRadius(affected_skus=["SKU-1002"]),
    )
    plan = TriagePlanOutput.manual_escalation(
        incident_key="SP-02",
        cited_runbook_codes=["SOP-INV-002"],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-INV-002")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "Manual escalation" in state["critic_notes"]


async def test_critic_blocks_malformed_and_duplicate_targets() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-01",
            error_code="DB_LOCK_TIMEOUT",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        rows=[{"order_number": "ORD-2026-9101"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9101"]),
    )
    plan = _plan(
        action_type="RELEASE_STALE_LOCK_AND_REQUEUE",
        cited_runbook_codes=["SOP-LOCK-001"],
        target_ids=["ORD-2026-9101", "ORD-2026-9101", "bad target with spaces"],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "duplicates" in state["critic_notes"]
    assert "invalid identifiers" in state["critic_notes"]


async def test_graph_blocks_when_no_runbooks_are_retrieved() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-03",
            error_code="EDI_SCHEMA_VALIDATION_FAILED",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-03",
        error_code="EDI_SCHEMA_VALIDATION_FAILED",
        rows=[{"order_number": "ORD-2026-9001"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9001"]),
    )

    state = await _invoke(
        _nodes(context=context, report=report, runbooks=[]),
        incident_id,
    )

    assert state["retrieved_runbooks"] == []
    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "Hallucinated runbook citation" in state["critic_notes"]


async def test_critic_blocks_blank_citations_and_targets() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-01",
            error_code="DB_LOCK_TIMEOUT",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        rows=[{"order_number": "ORD-2026-9101"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9101"]),
    )
    plan = _plan(
        action_type="RELEASE_STALE_LOCK_AND_REQUEUE",
        cited_runbook_codes=["   "],
        target_ids=["   "],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "blank runbook citation" in state["critic_notes"]
    assert "must not be blank" in state["critic_notes"]
    assert "must not be empty" in state["critic_notes"]


async def test_critic_only_accepts_identifier_columns_from_diagnostic_evidence() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-01",
            error_code="DB_LOCK_TIMEOUT",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-01",
        error_code="DB_LOCK_TIMEOUT",
        rows=[{"order_number": "ORD-2026-9101", "status": "ALLOCATED"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9101"]),
    )
    plan = _plan(
        action_type="RELEASE_STALE_LOCK_AND_REQUEUE",
        cited_runbook_codes=["SOP-LOCK-001"],
        target_ids=["ALLOCATED"],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "not present in diagnostic evidence" in state["critic_notes"]


async def test_critic_rejects_cross_scenario_action_even_with_matching_error_code() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code="INC-01",
            error_code="ATP_INVARIANT_BREACH",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="INC-01",
        error_code="ATP_INVARIANT_BREACH",
        rows=[{"order_number": "ORD-2026-9101"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9101"]),
    )
    plan = _plan(
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        cited_runbook_codes=["SOP-LOCK-001"],
        target_ids=["ORD-2026-9101"],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "BLOCKED_UNSAFE"
    assert "not compatible" in state["critic_notes"]


async def test_critic_uses_error_code_allowlist_when_scenario_is_absent() -> None:
    incident_id = uuid4()
    context = IncidentContext(
        incident=_incident(
            incident_id=incident_id,
            scenario_code=None,
            error_code="DB_LOCK_TIMEOUT",
        ),
        logs=[_log(incident_id)],
    )
    report = _report(
        scenario_code="",
        error_code="DB_LOCK_TIMEOUT",
        rows=[{"order_number": "ORD-2026-9101"}],
        blast_radius=BlastRadius(affected_order_ids=["ORD-2026-9101"]),
    )
    plan = _plan(
        action_type="RELEASE_STALE_LOCK_AND_REQUEUE",
        cited_runbook_codes=["SOP-LOCK-001"],
        target_ids=["ORD-2026-9101"],
    )

    state = await _invoke(
        _nodes(
            context=context,
            report=report,
            runbooks=[_runbook("SOP-LOCK-001")],
            llm_client=_StubLLMClient(plan),
        ),
        incident_id,
    )

    assert state["critic_status"] == "APPROVED_FOR_DRYRUN"
