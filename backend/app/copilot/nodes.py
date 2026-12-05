"""Five deterministic LangGraph nodes for the triage copilot.

Nodes 1-3 are deterministic database work. Node 4 is the only LLM call and
receives a bounded, redacted prompt. Node 5 is a pure Python safety critic that
validates the plan before anything can become patch-ready.

Every node appends a ``TriageNodeTrace`` so the API can expose an inspectable
five-step execution trace without trusting model output.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, TypedDict, cast
from uuid import UUID

from sqlalchemy import select

from app.copilot.diagnostics import (
    DiagnosticParameters,
    DiagnosticReport,
    run_readonly_diagnostics,
)
from app.copilot.llm_client import LLMClient
from app.copilot.retriever import retrieve_runbooks
from app.core.database import readonly_session_factory
from app.core.errors import NotFoundError
from app.core.logging import get_logger
from app.models import Incident, IncidentLog
from app.safety.redactor import redact_payload, redact_text
from app.schemas.common import ActionType, JsonValue
from app.schemas.incident import IncidentLogRead, IncidentRead
from app.schemas.runbook import RunbookSearchResult
from app.schemas.triage import (
    MAX_PROMPT_RUNBOOKS,
    BlastRadius,
    LLMPlanResult,
    TriagePlanOutput,
    TriagePlanRequest,
    TriageRunbookContext,
)
from app.schemas.triage_run import CriticStatus, TriageNodeTrace

__all__ = [
    "MAX_REMEDIATION_TARGETS",
    "TriageGraphState",
    "TriageNodeSet",
    "evaluate_plan_safety",
    "load_incident_context",
]

logger = get_logger(__name__)

MAX_REMEDIATION_TARGETS = 25
MAX_CONTEXT_LOGS = 25
_MAX_SEARCH_QUERY_LENGTH = 500
_MAX_TRACE_TARGET_LENGTH = 128

_TARGET_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_TARGET_ROW_KEYS = (
    "order_number",
    "warehouse_code",
    "sku_code",
    "dlq_id",
    "table_name",
    "indexname",
    "inventory_id",
    "warehouse_id",
)

_ALLOWED_ACTIONS_BY_SCENARIO: dict[str, frozenset[ActionType]] = {
    "INC-01": frozenset({"RELEASE_STALE_LOCK_AND_REQUEUE"}),
    "INC-02": frozenset({"RECONCILE_ALLOCATED_INVENTORY"}),
    "INC-03": frozenset({"PATCH_AND_REPLAY_DLQ"}),
    "INC-04": frozenset({"CLEAR_STALLED_BATCH_AND_INDEX_ADVICE"}),
    "INC-05": frozenset({"REROUTE_ORDER_WAREHOUSE"}),
}
_ALLOWED_ACTIONS_BY_ERROR: dict[str, frozenset[ActionType]] = {
    "DB_LOCK_TIMEOUT": _ALLOWED_ACTIONS_BY_SCENARIO["INC-01"],
    "LOCK_CONTENTION": _ALLOWED_ACTIONS_BY_SCENARIO["INC-01"],
    "ATP_INVARIANT_BREACH": _ALLOWED_ACTIONS_BY_SCENARIO["INC-02"],
    "NEGATIVE_ATP": _ALLOWED_ACTIONS_BY_SCENARIO["INC-02"],
    "EDI_SCHEMA_VALIDATION_FAILED": _ALLOWED_ACTIONS_BY_SCENARIO["INC-03"],
    "QUERY_TIMEOUT_EXCEEDED": _ALLOWED_ACTIONS_BY_SCENARIO["INC-04"],
    "STATEMENT_TIMEOUT": _ALLOWED_ACTIONS_BY_SCENARIO["INC-04"],
    "STOCKOUT_ALLOCATION_FAILED": _ALLOWED_ACTIONS_BY_SCENARIO["INC-05"],
    "SLA_BREACH_RISK": _ALLOWED_ACTIONS_BY_SCENARIO["INC-05"],
}


class TriageGraphState(TypedDict, total=False):
    """State threaded through the five-node LangGraph workflow."""

    incident_id: UUID
    incident: IncidentRead
    logs: list[IncidentLogRead]
    evidence: dict[str, JsonValue]
    diagnostic_parameters: DiagnosticParameters
    diagnostic_report: DiagnosticReport
    blast_radius: BlastRadius
    retrieved_runbooks: list[RunbookSearchResult]
    llm_result: LLMPlanResult
    triage_plan: TriagePlanOutput
    critic_status: CriticStatus
    critic_notes: str
    node_trace: list[TriageNodeTrace]


@dataclass(frozen=True, slots=True)
class IncidentContext:
    """Incident row plus its latest correlated logs."""

    incident: IncidentRead
    logs: list[IncidentLogRead]


class ContextLoader(Protocol):
    """Load the incident and latest logs for node 1."""

    async def __call__(self, incident_id: UUID) -> IncidentContext | None: ...


class DiagnosticsRunner(Protocol):
    """Execute the T3.3 diagnostic toolkit for node 2."""

    async def __call__(
        self,
        *,
        scenario_code: str | None = None,
        error_code: str | None = None,
        parameters: DiagnosticParameters | None = None,
    ) -> DiagnosticReport: ...


class RunbookRetriever(Protocol):
    """Retrieve bounded SOP evidence for node 3."""

    async def __call__(
        self,
        query: str,
        *,
        error_code: str | None = None,
        limit: int = MAX_PROMPT_RUNBOOKS,
    ) -> list[RunbookSearchResult]: ...


async def load_incident_context(incident_id: UUID) -> IncidentContext | None:
    """Load one incident and its 25 newest correlated logs from the RO role."""
    async with readonly_session_factory() as session:
        incident = await session.get(Incident, incident_id)
        if incident is None:
            return None
        logs = (
            (
                await session.execute(
                    select(IncidentLog)
                    .where(IncidentLog.incident_id == incident_id)
                    .order_by(IncidentLog.created_at.desc(), IncidentLog.id.desc())
                    .limit(MAX_CONTEXT_LOGS)
                )
            )
            .scalars()
            .all()
        )
    return IncidentContext(
        incident=IncidentRead.model_validate(incident),
        logs=[IncidentLogRead.model_validate(log) for log in logs],
    )


class TriageNodeSet:
    """Bound node implementations with injectable deterministic dependencies."""

    def __init__(
        self,
        *,
        llm_client: LLMClient,
        context_loader: ContextLoader = load_incident_context,
        diagnostics_runner: DiagnosticsRunner = run_readonly_diagnostics,
        runbook_retriever: RunbookRetriever = retrieve_runbooks,
    ) -> None:
        self._llm_client = llm_client
        self._context_loader = context_loader
        self._diagnostics_runner = diagnostics_runner
        self._runbook_retriever = runbook_retriever

    async def collect_context(self, state: TriageGraphState) -> dict[str, Any]:
        """Node 1: load, redact, and bound the incident context."""
        started = time.perf_counter()
        incident_id = state.get("incident_id")
        if incident_id is None:
            raise ValueError("incident_id is required to start triage")

        context = await self._context_loader(incident_id)
        if context is None:
            raise NotFoundError(
                "Incident was not found.",
                details={"incident_id": str(incident_id)},
            )

        now = datetime.now(UTC)
        sla_remaining_seconds = int((context.incident.sla_due_at - now).total_seconds())
        incident = context.incident.model_copy(
            update={"sla_remaining_seconds": sla_remaining_seconds}
        )
        logs = list(context.logs)

        redacted_logs: list[dict[str, JsonValue]] = [
            {
                "service": log.service,
                "level": log.level,
                "event": log.event,
                "message": redact_text(log.message),
                "context_json": redact_payload(log.context_json),
                "created_at": log.created_at.isoformat(),
            }
            for log in logs
        ]
        evidence = cast(
            dict[str, JsonValue],
            redact_payload(
                {
                    "incident_key": incident.incident_key,
                    "scenario_code": incident.scenario_code,
                    "error_code": incident.error_code,
                    "severity": incident.severity,
                    "title": incident.title,
                    "description": incident.description,
                    "sla_remaining_seconds": sla_remaining_seconds,
                    "logs": redacted_logs,
                }
            ),
        )
        parameters = DiagnosticParameters(
            warehouse_code=_find_context_value(logs, "warehouse_code"),
            sku_code=_find_context_value(logs, "sku_code"),
            order_number=_find_context_value(logs, "order_number"),
        )

        return {
            "incident": incident,
            "logs": logs,
            "evidence": evidence,
            "diagnostic_parameters": parameters,
            "node_trace": _append_trace(state, "collect_context", started),
        }

    async def run_readonly_diagnostics(self, state: TriageGraphState) -> dict[str, Any]:
        """Node 2: execute whitelisted diagnostics and calculate blast radius."""
        started = time.perf_counter()
        incident = _require_incident(state)
        parameters = state.get("diagnostic_parameters", DiagnosticParameters())

        report = await self._diagnostics_runner(
            scenario_code=incident.scenario_code,
            error_code=incident.error_code,
            parameters=parameters,
        )

        return {
            "diagnostic_report": report,
            "blast_radius": report.blast_radius,
            "node_trace": _append_trace(state, "run_readonly_diagnostics", started),
        }

    async def retrieve_runbooks(self, state: TriageGraphState) -> dict[str, Any]:
        """Node 3: hybrid FTS + pgvector retrieval over the SOP corpus."""
        started = time.perf_counter()
        incident = _require_incident(state)
        query = _build_search_query(incident, state.get("logs", []))

        runbooks = await self._runbook_retriever(
            query,
            error_code=incident.error_code,
            limit=MAX_PROMPT_RUNBOOKS,
        )

        return {
            "retrieved_runbooks": runbooks,
            "node_trace": _append_trace(state, "retrieve_runbooks", started),
        }

    async def synthesize_triage_plan(self, state: TriageGraphState) -> dict[str, Any]:
        """Node 4: schema-locked LLM planning with bounded untrusted evidence."""
        started = time.perf_counter()
        incident = _require_incident(state)
        report = state.get("diagnostic_report")
        blast_radius = state.get("blast_radius") or BlastRadius()
        runbooks = state.get("retrieved_runbooks", [])

        request = TriagePlanRequest(
            incident_key=incident.incident_key,
            scenario_code=incident.scenario_code,
            error_code=incident.error_code,
            target_ids=_collect_target_ids(report, blast_radius),
            evidence=_build_plan_evidence(state),
            runbooks=[
                TriageRunbookContext(
                    runbook_code=runbook.runbook_code,
                    title=runbook.title,
                    content_markdown=runbook.content_markdown,
                )
                for runbook in runbooks[:MAX_PROMPT_RUNBOOKS]
            ],
        )
        result = await self._llm_client.synthesize_triage_plan(request)

        return {
            "llm_result": result,
            "triage_plan": result.plan,
            "node_trace": _append_trace(state, "synthesize_triage_plan", started),
        }

    async def safety_critic_gate(self, state: TriageGraphState) -> dict[str, Any]:
        """Node 5: deterministic allowlist, citation, and target validation."""
        started = time.perf_counter()
        incident = _require_incident(state)
        plan = state.get("triage_plan")
        if plan is None:
            raise ValueError("triage_plan is required before the safety critic")

        notes = evaluate_plan_safety(
            plan=plan,
            incident=incident,
            report=state.get("diagnostic_report"),
            runbooks=state.get("retrieved_runbooks", []),
        )
        critic_status: CriticStatus = "BLOCKED_UNSAFE" if notes else "APPROVED_FOR_DRYRUN"
        critic_notes = " ".join(notes) if notes else "All deterministic safety checks passed."

        return {
            "critic_status": critic_status,
            "critic_notes": critic_notes,
            "node_trace": _append_trace(state, "safety_critic_gate", started),
        }


def evaluate_plan_safety(
    *,
    plan: TriagePlanOutput,
    incident: IncidentRead,
    report: DiagnosticReport | None,
    runbooks: Sequence[RunbookSearchResult],
) -> list[str]:
    """Return human-readable safety violations; empty means approved."""
    notes: list[str] = []
    action_type = plan.remediation.action_type

    if action_type == "MANUAL_ESCALATION_ONLY":
        notes.append("Manual escalation requires human review; no automated dry-run is available.")
    else:
        scenario_actions = _ALLOWED_ACTIONS_BY_SCENARIO.get(incident.scenario_code or "")
        if scenario_actions is not None:
            allowed_actions = set(scenario_actions)
        else:
            allowed_actions = set(
                _ALLOWED_ACTIONS_BY_ERROR.get(
                    incident.error_code.strip().upper(),
                    frozenset(),
                )
            )
        if not allowed_actions:
            notes.append("No deterministic remediation action is registered for this incident.")
        elif action_type not in allowed_actions:
            notes.append(
                f"Action {action_type} is not compatible with the incident's "
                "scenario or error code."
            )

    retrieved_codes = {runbook.runbook_code for runbook in runbooks}
    blank_citations = [code for code in plan.cited_runbook_codes if not code.strip()]
    if blank_citations:
        notes.append("Remediation plan contains blank runbook citation(s).")
    unknown_citations = sorted(
        {
            code.strip()
            for code in plan.cited_runbook_codes
            if code.strip() and code.strip() not in retrieved_codes
        }
    )
    if unknown_citations:
        notes.append("Hallucinated runbook citation(s): " + ", ".join(unknown_citations) + ".")

    blank_targets = [target for target in plan.remediation.target_ids if not target.strip()]
    if blank_targets:
        notes.append("Remediation target_ids must not be blank.")
    targets = [target.strip() for target in plan.remediation.target_ids if target.strip()]
    if not targets:
        notes.append("Remediation target_ids must not be empty.")
    if len(targets) > MAX_REMEDIATION_TARGETS:
        notes.append(
            f"Remediation targets exceed the {MAX_REMEDIATION_TARGETS}-target safety limit."
        )
    if len(set(targets)) != len(targets):
        notes.append("Remediation target_ids contain duplicates.")
    malformed_targets = [
        target
        for target in targets
        if len(target) > _MAX_TRACE_TARGET_LENGTH or _TARGET_PATTERN.fullmatch(target) is None
    ]
    if malformed_targets:
        notes.append(
            "Remediation target_ids contain invalid identifiers: "
            + ", ".join(malformed_targets[:5])
            + "."
        )

    allowed_targets = _diagnostic_target_tokens(report, incident.incident_key)
    unknown_targets = [target for target in targets if target not in allowed_targets]
    if unknown_targets:
        notes.append(
            "Remediation target_ids are not present in diagnostic evidence: "
            + ", ".join(unknown_targets[:5])
            + "."
        )

    return notes


def _require_incident(state: TriageGraphState) -> IncidentRead:
    incident = state.get("incident")
    if incident is None:
        raise ValueError("incident context is required for this node")
    return incident


def _append_trace(
    state: TriageGraphState,
    node: str,
    started: float,
) -> list[TriageNodeTrace]:
    trace = list(state.get("node_trace", []))
    trace.append(
        TriageNodeTrace(
            node=node,
            status="completed",
            duration_ms=max(int((time.perf_counter() - started) * 1000), 0),
        )
    )
    return trace


def _build_search_query(incident: IncidentRead, logs: Sequence[IncidentLogRead]) -> str:
    events: list[str] = []
    for log in logs:
        event = log.event.strip()
        if event and event not in events:
            events.append(event)
        if len(events) >= 5:
            break

    parts = [incident.title, incident.error_code, *events]
    query = " ".join(part.strip() for part in parts if part and part.strip())
    return redact_text(query[:_MAX_SEARCH_QUERY_LENGTH])


def _find_context_value(logs: Sequence[IncidentLogRead], key: str) -> str | None:
    for log in logs:
        value = _find_nested_value(log.context_json, key)
        if value is not None:
            return value
    return None


def _find_nested_value(payload: object, key: str) -> str | None:
    if isinstance(payload, Mapping):
        candidate = payload.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
        for value in payload.values():
            found = _find_nested_value(value, key)
            if found is not None:
                return found
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            found = _find_nested_value(item, key)
            if found is not None:
                return found
    return None


def _collect_target_ids(
    report: DiagnosticReport | None,
    blast_radius: BlastRadius,
) -> list[str]:
    targets: list[str] = []
    for value in (
        *blast_radius.affected_order_ids,
        *blast_radius.affected_warehouses,
        *blast_radius.affected_skus,
    ):
        _append_unique(targets, value)

    if report is not None:
        for query in report.queries:
            if query.status != "ok" or query.result is None:
                continue
            for row in query.result.rows:
                for key in _TARGET_ROW_KEYS:
                    candidate = row.get(key)
                    if isinstance(candidate, str):
                        _append_unique(targets, candidate)
    return targets[:MAX_REMEDIATION_TARGETS]


def _append_unique(targets: list[str], value: str) -> None:
    normalized = value.strip()
    if normalized and normalized not in targets and len(targets) < MAX_REMEDIATION_TARGETS:
        targets.append(normalized)


def _build_plan_evidence(state: TriageGraphState) -> dict[str, JsonValue]:
    evidence = dict(state.get("evidence", {}))
    report = state.get("diagnostic_report")
    if report is not None:
        evidence["diagnostic_report"] = cast(JsonValue, report.model_dump(mode="json"))
    return cast(dict[str, JsonValue], redact_payload(evidence))


def _diagnostic_target_tokens(
    report: DiagnosticReport | None,
    incident_key: str,
) -> set[str]:
    tokens: set[str] = {incident_key.strip()}
    if report is None:
        return tokens

    blast_radius = report.blast_radius
    tokens.update(blast_radius.affected_order_ids)
    tokens.update(blast_radius.affected_warehouses)
    tokens.update(blast_radius.affected_skus)
    for query in report.queries:
        if query.status != "ok" or query.result is None:
            continue
        for row in query.result.rows:
            for key in _TARGET_ROW_KEYS:
                candidate = row.get(key)
                if isinstance(candidate, str):
                    normalized = candidate.strip()
                    if normalized:
                        tokens.add(normalized)
    return tokens
