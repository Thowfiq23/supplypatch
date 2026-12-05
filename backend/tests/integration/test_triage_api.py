"""Integration coverage for triage persistence, safety gating, and quota limits."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.api.v1 import triage as triage_api
from app.copilot import graph as triage_graph
from app.copilot.llm_client import LLMClient, MockLLMClient
from app.core.config import settings
from app.core.database import app_session_factory, readonly_session_factory
from app.core.rate_limit import SlidingWindowRateLimiter
from app.main import app
from app.models import Incident, TriageRun
from app.schemas.common import ActionType
from app.schemas.triage import (
    LLMPlanResult,
    ProposedRemediation,
    TriagePlanOutput,
    TriagePlanRequest,
)

pytestmark = pytest.mark.integration

SEEDED_INCIDENT_KEY = "SP-1002"
NODE_ORDER = [
    "collect_context",
    "run_readonly_diagnostics",
    "retrieve_runbooks",
    "synthesize_triage_plan",
    "safety_critic_gate",
]
_ACTION_BY_SCENARIO: dict[str, ActionType] = {
    "INC-01": "RELEASE_STALE_LOCK_AND_REQUEUE",
    "INC-02": "RECONCILE_ALLOCATED_INVENTORY",
    "INC-03": "PATCH_AND_REPLAY_DLQ",
    "INC-04": "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
    "INC-05": "REROUTE_ORDER_WAREHOUSE",
}


@dataclass(frozen=True)
class IncidentSnapshot:
    """Incident state captured before a triage test mutates it."""

    id: UUID
    status: str
    resolved_at: datetime | None


class _FixtureLLMClient(LLMClient):
    """Deterministic approving client that can optionally hallucinate a citation."""

    def __init__(self, *, cite_fake_runbook: bool = False) -> None:
        self._cite_fake_runbook = cite_fake_runbook

    @property
    def provider_name(self) -> Literal["mock"]:
        return "mock"

    @property
    def model_name(self) -> str:
        return "integration-fixture-v1"

    async def synthesize_triage_plan(self, request: TriagePlanRequest) -> LLMPlanResult:
        action = _ACTION_BY_SCENARIO.get(
            request.scenario_code or "",
            "MANUAL_ESCALATION_ONLY",
        )
        cited_code = "SOP-HALLUCINATED-999"
        if not self._cite_fake_runbook:
            cited_code = (
                request.runbooks[0].runbook_code if request.runbooks else "SOP-MANUAL-ESCALATION"
            )
        target = request.target_ids[0] if request.target_ids else request.incident_key
        plan = TriagePlanOutput(
            root_cause="Integration fixture root cause with sufficient detail.",
            contributing_factors=["Integration fixture contributing factor."],
            cited_runbook_codes=[cited_code],
            confidence_score=0.9,
            remediation=ProposedRemediation(
                action_type=action,
                target_ids=[target],
                parameters={"fixture": True},
                explanation="Integration fixture remediation explanation.",
                rollback_strategy="Integration fixture rollback strategy.",
            ),
            customer_rca_markdown=(
                "# Integration RCA\n\nIntegration fixture customer-facing RCA markdown."
            ),
        )
        return LLMPlanResult(
            plan=plan,
            provider="mock",
            model=self.model_name,
            attempts=1,
        )

    async def aclose(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _offline_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force deterministic offline providers regardless of the developer ``.env``."""
    monkeypatch.setattr(settings, "llm_provider", "mock")
    monkeypatch.setattr(settings, "embedding_provider", "mock")


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> Iterator[None]:
    """Keep the process-wide limiter isolated between integration tests."""
    triage_api.triage_rate_limiter.reset()
    yield
    triage_api.triage_rate_limiter.reset()


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Yield an in-process HTTP client bound to the FastAPI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


async def _load_incident(incident_key: str) -> IncidentSnapshot:
    async with readonly_session_factory() as session:
        incident = (
            await session.execute(select(Incident).where(Incident.incident_key == incident_key))
        ).scalar_one()
    return IncidentSnapshot(
        id=incident.id,
        status=incident.status,
        resolved_at=incident.resolved_at,
    )


async def _delete_triage_runs(incident_id: UUID) -> None:
    async with app_session_factory() as session, session.begin():
        await session.execute(delete(TriageRun).where(TriageRun.incident_id == incident_id))


@pytest.fixture
async def seeded_incident() -> AsyncIterator[IncidentSnapshot]:
    """Snapshot SP-1002 and restore its runs/status after each test."""
    snapshot = await _load_incident(SEEDED_INCIDENT_KEY)
    await _delete_triage_runs(snapshot.id)
    try:
        yield snapshot
    finally:
        await _delete_triage_runs(snapshot.id)
        async with app_session_factory() as session, session.begin():
            incident = await session.get(Incident, snapshot.id)
            if incident is not None:
                incident.status = snapshot.status
                incident.resolved_at = snapshot.resolved_at


@pytest.fixture
async def unclassified_incident() -> AsyncIterator[UUID]:
    """Create a temporary incident with no deterministic mock scenario."""
    incident_id = uuid4()
    incident_key = f"SP-TEST-{incident_id.hex[:8]}"
    now = datetime.now(UTC)
    async with app_session_factory() as session, session.begin():
        session.add(
            Incident(
                id=incident_id,
                incident_key=incident_key,
                scenario_code=None,
                title="Unclassified integration fixture incident",
                description="Temporary incident used to exercise LLM fallback persistence.",
                severity="P3",
                status="OPEN",
                correlation_id=f"corr-{incident_key.lower()}",
                error_code="UNCLASSIFIED_FAILURE",
                sla_due_at=now + timedelta(minutes=30),
                created_at=now,
                resolved_at=None,
            )
        )
    try:
        yield incident_id
    finally:
        async with app_session_factory() as session, session.begin():
            await session.execute(delete(TriageRun).where(TriageRun.incident_id == incident_id))
            await session.execute(delete(Incident).where(Incident.id == incident_id))


def _assert_error_envelope(
    body: dict[str, object],
    *,
    error_code: str,
) -> None:
    assert body["error_code"] == error_code
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["details"], dict)
    assert "correlation_id" in body


async def test_triage_route_persists_approved_run_and_marks_patch_ready(
    client: AsyncClient,
    seeded_incident: IncidentSnapshot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(triage_graph, "build_llm_client", _FixtureLLMClient)

    response = await client.post(f"/api/v1/incidents/{seeded_incident.id}/triage")

    assert response.status_code == 200
    body = response.json()
    assert body["incident_id"] == str(seeded_incident.id)
    assert body["critic_status"] == "APPROVED_FOR_DRYRUN"
    assert body["critic_notes"] == "All deterministic safety checks passed."
    assert body["llm_provider"] == "mock"
    assert body["llm_model"] == "integration-fixture-v1"
    assert body["triage_plan"]["remediation"]["action_type"] == ("RECONCILE_ALLOCATED_INVENTORY")
    assert body["triage_plan"]["remediation"]["target_ids"]
    assert body["retrieved_runbooks"]
    assert body["diagnostic_results"]["scenario_code"] == "INC-02"
    assert body["blast_radius"]["impacted_units"] >= 0
    assert [trace["node"] for trace in body["trace"]] == NODE_ORDER
    assert all(trace["status"] == "completed" for trace in body["trace"])

    async with readonly_session_factory() as session:
        run = await session.get(TriageRun, UUID(body["id"]))
        assert run is not None
        assert run.incident_id == seeded_incident.id
        assert run.critic_status == "APPROVED_FOR_DRYRUN"
        assert run.llm_provider == "mock"
        assert run.llm_model == "integration-fixture-v1"
        assert run.duration_ms >= 0
        assert run.retrieved_runbooks["runbooks"] == body["retrieved_runbooks"]

        incident = await session.get(Incident, seeded_incident.id)
        assert incident is not None
        assert incident.status == "PATCH_READY"


async def test_triage_route_persists_blocked_run_without_patch_ready(
    client: AsyncClient,
    seeded_incident: IncidentSnapshot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        triage_graph,
        "build_llm_client",
        lambda: _FixtureLLMClient(cite_fake_runbook=True),
    )

    response = await client.post(f"/api/v1/incidents/{seeded_incident.id}/triage")

    assert response.status_code == 200
    body = response.json()
    assert body["critic_status"] == "BLOCKED_UNSAFE"
    assert "Hallucinated runbook citation" in body["critic_notes"]
    assert "SOP-HALLUCINATED-999" in body["critic_notes"]

    async with readonly_session_factory() as session:
        run = await session.get(TriageRun, UUID(body["id"]))
        assert run is not None
        assert run.critic_status == "BLOCKED_UNSAFE"
        assert "SOP-HALLUCINATED-999" in run.critic_notes

        incident = await session.get(Incident, seeded_incident.id)
        assert incident is not None
        assert incident.status == seeded_incident.status


async def test_triage_route_falls_back_to_manual_escalation(
    client: AsyncClient,
    unclassified_incident: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(triage_graph, "build_llm_client", MockLLMClient)

    response = await client.post(f"/api/v1/incidents/{unclassified_incident}/triage")

    assert response.status_code == 200
    body = response.json()
    assert body["llm_provider"] == "mock"
    assert body["critic_status"] == "BLOCKED_UNSAFE"
    assert body["triage_plan"]["remediation"]["action_type"] == "MANUAL_ESCALATION_ONLY"
    assert body["triage_plan"]["confidence_score"] == 0.0
    assert "Manual escalation" in body["critic_notes"]

    async with readonly_session_factory() as session:
        run = await session.get(TriageRun, UUID(body["id"]))
        assert run is not None
        assert run.critic_status == "BLOCKED_UNSAFE"
        incident = await session.get(Incident, unclassified_incident)
        assert incident is not None
        assert incident.status == "OPEN"


async def test_triage_route_returns_not_found_for_unknown_incident(
    client: AsyncClient,
) -> None:
    missing_id = uuid4()

    response = await client.post(f"/api/v1/incidents/{missing_id}/triage")

    assert response.status_code == 404
    body = response.json()
    _assert_error_envelope(body, error_code="NOT_FOUND")
    assert body["details"]["incident_id"] == str(missing_id)


async def test_triage_route_rejects_resolved_incident(
    client: AsyncClient,
    seeded_incident: IncidentSnapshot,
) -> None:
    async with app_session_factory() as session, session.begin():
        incident = await session.get(Incident, seeded_incident.id)
        assert incident is not None
        incident.status = "RESOLVED"
        incident.resolved_at = datetime.now(UTC)

    response = await client.post(f"/api/v1/incidents/{seeded_incident.id}/triage")

    assert response.status_code == 409
    body = response.json()
    _assert_error_envelope(body, error_code="CONFLICT")
    assert body["details"]["status"] == "RESOLVED"

    async with readonly_session_factory() as session:
        runs = (
            (
                await session.execute(
                    select(TriageRun).where(TriageRun.incident_id == seeded_incident.id)
                )
            )
            .scalars()
            .all()
        )
        assert runs == []


async def test_triage_route_rejects_malformed_incident_id(client: AsyncClient) -> None:
    response = await client.post("/api/v1/incidents/not-a-uuid/triage")

    assert response.status_code == 422
    _assert_error_envelope(response.json(), error_code="VALIDATION_ERROR")


async def test_triage_route_rate_limits_per_client(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = SlidingWindowRateLimiter(limit=1, window_seconds=60)
    monkeypatch.setattr(triage_api, "triage_rate_limiter", limiter)

    first = await client.post(f"/api/v1/incidents/{uuid4()}/triage")
    assert first.status_code == 404

    second = await client.post(f"/api/v1/incidents/{uuid4()}/triage")
    assert second.status_code == 429
    _assert_error_envelope(second.json(), error_code="RATE_LIMITED")
    assert int(second.headers["Retry-After"]) >= 1
