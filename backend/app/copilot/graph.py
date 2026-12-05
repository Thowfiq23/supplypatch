"""Five-node LangGraph triage workflow and durable run persistence.

The graph is explicit and inspectable:

``collect_context -> run_readonly_diagnostics -> retrieve_runbooks ->
synthesize_triage_plan -> safety_critic_gate``

Only node 4 calls an LLM. Node 5 is a deterministic Python guardrail, and the
persisted run is written in one transaction with the incident status update.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import select

from app.copilot.llm_client import LLMClient, build_llm_client
from app.copilot.nodes import TriageGraphState, TriageNodeSet
from app.core.database import app_session_factory, readonly_session_factory
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.models import Incident, TriageRun
from app.schemas.runbook import RunbookSearchResult
from app.schemas.triage_run import TriageRunRead

__all__ = [
    "TriageCompiledGraph",
    "build_triage_graph",
    "run_triage",
]

logger = get_logger(__name__)

type TriageCompiledGraph = CompiledStateGraph[
    TriageGraphState,
    None,
    TriageGraphState,
    TriageGraphState,
]


def build_triage_graph(nodes: TriageNodeSet) -> TriageCompiledGraph:
    """Compile the explicit five-node triage ``StateGraph``."""
    builder = StateGraph(TriageGraphState)
    builder.add_node("collect_context", nodes.collect_context)
    builder.add_node("run_readonly_diagnostics", nodes.run_readonly_diagnostics)
    builder.add_node("retrieve_runbooks", nodes.retrieve_runbooks)
    builder.add_node("synthesize_triage_plan", nodes.synthesize_triage_plan)
    builder.add_node("safety_critic_gate", nodes.safety_critic_gate)

    builder.add_edge(START, "collect_context")
    builder.add_edge("collect_context", "run_readonly_diagnostics")
    builder.add_edge("run_readonly_diagnostics", "retrieve_runbooks")
    builder.add_edge("retrieve_runbooks", "synthesize_triage_plan")
    builder.add_edge("synthesize_triage_plan", "safety_critic_gate")
    builder.add_edge("safety_critic_gate", END)

    return builder.compile()


async def run_triage(
    incident_id: UUID,
    *,
    llm_client: LLMClient | None = None,
) -> TriageRunRead:
    """Run all five nodes, persist the trace, and return the stored run."""
    await _ensure_triageable(incident_id)

    client = llm_client if llm_client is not None else build_llm_client()
    owns_client = llm_client is None
    started = time.perf_counter()
    try:
        graph = build_triage_graph(TriageNodeSet(llm_client=client))
        final_state = cast(
            TriageGraphState,
            await graph.ainvoke({"incident_id": incident_id}),
        )
        duration_ms = max(int((time.perf_counter() - started) * 1000), 0)
        run = await _persist_triage_run(
            incident_id=incident_id,
            state=final_state,
            duration_ms=duration_ms,
        )
    finally:
        if owns_client:
            await client.aclose()

    logger.info(
        "triage.completed",
        incident_id=str(incident_id),
        critic_status=run.critic_status,
        llm_provider=run.llm_provider,
        llm_model=run.llm_model,
        duration_ms=run.duration_ms,
        trace_nodes=[trace.node for trace in run.trace],
    )
    return run


async def _ensure_triageable(incident_id: UUID) -> None:
    """Reject unknown and already-resolved incidents before spending LLM quota."""
    async with readonly_session_factory() as session:
        incident = await session.get(Incident, incident_id)
    if incident is None:
        raise NotFoundError(
            "Incident was not found.",
            details={"incident_id": str(incident_id)},
        )
    if incident.status == "RESOLVED":
        raise ConflictError(
            "Resolved incidents cannot be triaged again.",
            details={"incident_id": str(incident_id), "status": incident.status},
        )


async def _persist_triage_run(
    *,
    incident_id: UUID,
    state: TriageGraphState,
    duration_ms: int,
) -> TriageRunRead:
    """Persist the run and incident status atomically under a row lock."""
    report = state.get("diagnostic_report")
    plan = state.get("triage_plan")
    llm_result = state.get("llm_result")
    critic_status = state.get("critic_status")
    if report is None or plan is None or llm_result is None or critic_status is None:
        raise RuntimeError("Triage workflow finished without a complete result state.")

    runbooks = state.get("retrieved_runbooks", [])
    runbook_payload = [runbook.model_dump(mode="json") for runbook in runbooks]
    critic_notes = state.get("critic_notes", "")
    created_at = datetime.now(UTC)
    run_id = uuid4()

    async with app_session_factory() as session, session.begin():
        incident = (
            await session.execute(
                select(Incident).where(Incident.id == incident_id).with_for_update()
            )
        ).scalar_one_or_none()
        if incident is None:
            raise NotFoundError(
                "Incident was not found.",
                details={"incident_id": str(incident_id)},
            )
        if incident.status == "RESOLVED":
            raise ConflictError(
                "Resolved incidents cannot be triaged again.",
                details={"incident_id": str(incident_id), "status": incident.status},
            )

        run = TriageRun(
            id=run_id,
            incident_id=incident_id,
            llm_provider=llm_result.provider,
            llm_model=llm_result.model,
            diagnostic_results=cast(dict[str, Any], report.model_dump(mode="json")),
            blast_radius=cast(dict[str, Any], report.blast_radius.model_dump(mode="json")),
            retrieved_runbooks={"runbooks": runbook_payload},
            triage_plan=cast(dict[str, Any], plan.model_dump(mode="json")),
            critic_status=critic_status,
            critic_notes=critic_notes,
            duration_ms=duration_ms,
            created_at=created_at,
        )
        session.add(run)

        if critic_status == "APPROVED_FOR_DRYRUN":
            incident.status = "PATCH_READY"

        await session.flush()

    return TriageRunRead(
        id=run_id,
        incident_id=incident_id,
        llm_provider=llm_result.provider,
        llm_model=llm_result.model,
        diagnostic_results=cast(dict[str, Any], report.model_dump(mode="json")),
        blast_radius=report.blast_radius,
        retrieved_runbooks=[RunbookSearchResult.model_validate(item) for item in runbook_payload],
        triage_plan=plan,
        critic_status=critic_status,
        critic_notes=critic_notes,
        duration_ms=duration_ms,
        created_at=created_at,
        trace=list(state.get("node_trace", [])),
    )
