"""Integration coverage for the HTTP dry-run contract.

Each test exercises the real FastAPI route against the sandbox database. The
autouse fixture resets Chaos Lab state and removes apply artifacts so repeated
runs are isolated. Transient pooler failures and lock timeouts are retried after
a sandbox reset; application errors are never retried.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError

from app.core.config import settings
from app.core.database import app_session_factory
from app.main import app
from app.models import (
    Incident,
    IncidentLog,
    Inventory,
    InventoryLedger,
    PatchAuditLog,
    Sku,
    TriageRun,
    Warehouse,
)
from app.safety.approval import verify_approval_token
from app.schemas.common import ActionType
from app.schemas.triage import ProposedRemediation, TriagePlanOutput
from app.services import chaos_service

pytestmark = pytest.mark.integration

APPROVED_FOR_DRYRUN = "APPROVED_FOR_DRYRUN"
SCENARIO_CODES = ("INC-01", "INC-02", "INC-03", "INC-04", "INC-05")

_TRANSIENT_DB_MESSAGES = (
    "connection was closed",
    "connection does not exist",
    "connection failure",
    "server closed the connection",
    "canceling statement due to statement timeout",
    "deadlock detected",
)
_RETRY_ATTEMPTS = 4
_RETRY_BACKOFF_SECONDS = 3.0


def _is_transient_db_error(error: BaseException) -> bool:
    """Return whether a database error is a transport drop or lock timeout."""
    if isinstance(error, (OSError, asyncio.TimeoutError)):
        return True
    if not isinstance(error, DBAPIError):
        return False
    if error.connection_invalidated:
        return True
    message = str(error.orig).lower()
    return any(marker in message for marker in _TRANSIENT_DB_MESSAGES)


def _retry_test_on_transient_db_error[
    TestFunc: Callable[..., Awaitable[Any]],
](func: TestFunc) -> TestFunc:
    """Retry one whole dry-run test after a transport failure and sandbox reset."""

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        for attempt in range(1, _RETRY_ATTEMPTS + 1):
            try:
                return await func(*args, **kwargs)
            except Exception as error:
                if not _is_transient_db_error(error):
                    raise
                if attempt == _RETRY_ATTEMPTS:
                    raise
                await asyncio.sleep(_RETRY_BACKOFF_SECONDS * attempt)
                await _reset_sandbox()

    return cast(TestFunc, wrapper)


async def _purge_apply_artifacts() -> None:
    """Remove patch audit rows and patch-written logs from scenario incidents."""
    async with app_session_factory() as session, session.begin():
        incident_ids = list(
            (
                await session.execute(
                    select(Incident.id).where(Incident.scenario_code.in_(SCENARIO_CODES))
                )
            )
            .scalars()
            .all()
        )
        if not incident_ids:
            return
        await session.execute(
            delete(PatchAuditLog).where(PatchAuditLog.incident_id.in_(incident_ids))
        )
        await session.execute(
            delete(IncidentLog).where(
                IncidentLog.incident_id.in_(incident_ids),
                IncidentLog.event == "batch.dispatch.cleared",
            )
        )


async def _clear_abandoned_sessions() -> None:
    """Terminate app sessions abandoned mid-transaction by a dropped pooler."""
    async with app_session_factory() as session, session.begin():
        await session.execute(
            text(
                """
                SELECT pg_terminate_backend(pid)
                FROM pg_stat_activity
                WHERE datname = current_database()
                  AND usename = current_user
                  AND pid <> pg_backend_pid()
                  AND state LIKE 'idle in transaction%'
                  AND xact_start < now() - interval '2 seconds'
                """
            )
        )


async def _reset_sandbox() -> None:
    """Clear abandoned sessions and restore the Chaos Lab sandbox."""
    for attempt in range(1, _RETRY_ATTEMPTS + 1):
        try:
            await _clear_abandoned_sessions()
            await chaos_service.reset_chaos()
            await _purge_apply_artifacts()
            return
        except Exception as error:
            if not _is_transient_db_error(error):
                raise
            if attempt == _RETRY_ATTEMPTS:
                raise
            await asyncio.sleep(_RETRY_BACKOFF_SECONDS * attempt)
    raise RuntimeError("unreachable")


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Yield an in-process HTTP client bound to the FastAPI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


@pytest.fixture(autouse=True)
async def _isolated_dry_run_sandbox(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Run offline and reset the shared sandbox before and after every test."""
    monkeypatch.setattr(settings, "llm_provider", "mock")
    monkeypatch.setattr(settings, "embedding_provider", "mock")
    await _reset_sandbox()
    try:
        yield
    finally:
        await _reset_sandbox()


def _plan(
    *,
    action_type: ActionType,
    target_ids: Sequence[str],
    parameters: dict[str, str | int | float | bool] | None = None,
) -> TriagePlanOutput:
    """Build one schema-valid triage plan for a dry-run API fixture."""
    return TriagePlanOutput(
        root_cause="Dry-run API fixture root cause with sufficient detail.",
        contributing_factors=["Dry-run API fixture contributing factor."],
        cited_runbook_codes=["SOP-DRYRUN-001"],
        confidence_score=0.9,
        remediation=ProposedRemediation(
            action_type=action_type,
            target_ids=list(target_ids),
            parameters=dict(parameters or {}),
            explanation="Dry-run API fixture remediation explanation.",
            rollback_strategy="Dry-run API fixture rollback strategy.",
        ),
        customer_rca_markdown=(
            "# Dry-Run API Fixture RCA\n\nIntegration fixture customer-facing RCA markdown."
        ),
    )


async def _trigger(scenario_code: str) -> tuple[UUID, str]:
    """Inject one scenario and return its incident id and key."""
    response = await chaos_service.trigger_scenario(scenario_code)
    return response.incident_id, response.incident_key


async def _seed_run(
    incident_id: UUID,
    *,
    action_type: ActionType,
    target_ids: Sequence[str],
    parameters: dict[str, str | int | float | bool] | None = None,
    critic_status: str = APPROVED_FOR_DRYRUN,
    created_at: datetime | None = None,
    raw_plan: dict[str, Any] | None = None,
) -> UUID:
    """Persist one triage run, mark the incident patch-ready, and return its id."""
    plan = raw_plan
    if plan is None:
        plan = _plan(
            action_type=action_type,
            target_ids=target_ids,
            parameters=parameters,
        ).model_dump(mode="json")
    async with app_session_factory() as session, session.begin():
        incident = await session.get(Incident, incident_id, with_for_update=True)
        assert incident is not None
        run = TriageRun(
            incident_id=incident_id,
            llm_provider="mock",
            llm_model="dry-run-api-fixture-v1",
            diagnostic_results={},
            blast_radius={},
            retrieved_runbooks={"runbooks": []},
            triage_plan=plan,
            critic_status=critic_status,
            critic_notes="dry-run API integration fixture",
            duration_ms=0,
            created_at=created_at or datetime.now(UTC),
        )
        session.add(run)
        await session.flush()
        if critic_status == APPROVED_FOR_DRYRUN and incident.status != "RESOLVED":
            incident.status = "PATCH_READY"
        return run.id


async def _set_incident_status(incident_id: UUID, status: str) -> None:
    """Move an incident into one status without touching triage runs."""
    async with app_session_factory() as session, session.begin():
        incident = await session.get(Incident, incident_id, with_for_update=True)
        assert incident is not None
        incident.status = status
        incident.resolved_at = datetime.now(UTC) if status == "RESOLVED" else None


async def _inventory_state(
    warehouse_code: str,
    sku_codes: Sequence[str],
) -> dict[str, tuple[int, int, int]]:
    """Return ``{sku_code: (on_hand, allocated, version)}`` for one warehouse."""
    async with app_session_factory() as session:
        rows = (
            await session.execute(
                select(
                    Sku.sku_code,
                    Inventory.on_hand_qty,
                    Inventory.allocated_qty,
                    Inventory.version,
                )
                .join(Inventory, Inventory.sku_id == Sku.id)
                .join(Warehouse, Warehouse.id == Inventory.warehouse_id)
                .where(
                    Warehouse.code == warehouse_code,
                    Sku.sku_code.in_(list(sku_codes)),
                )
                .order_by(Sku.sku_code)
            )
        ).all()
    return {
        str(row.sku_code): (
            int(row.on_hand_qty),
            int(row.allocated_qty),
            int(row.version),
        )
        for row in rows
    }


async def _ledger_count(reason_code: str) -> int:
    """Return the number of ledger rows written for one remediation reason."""
    async with app_session_factory() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(InventoryLedger)
                    .where(InventoryLedger.reason_code == reason_code)
                )
            ).scalar_one()
        )


async def _audit_count(incident_id: UUID) -> int:
    """Return the number of applied-patch audit rows for one incident."""
    async with app_session_factory() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(PatchAuditLog)
                    .where(PatchAuditLog.incident_id == incident_id)
                )
            ).scalar_one()
        )


async def _incident_state(incident_id: UUID) -> tuple[str, datetime | None]:
    """Return one incident's status and resolution timestamp."""
    async with app_session_factory() as session:
        incident = await session.get(Incident, incident_id)
        assert incident is not None
        return str(incident.status), incident.resolved_at


def _error_body(response: Response) -> dict[str, Any]:
    """Return the standardized error envelope body."""
    body = response.json()
    assert isinstance(body, dict)
    return cast(dict[str, Any], body)


@_retry_test_on_transient_db_error
async def test_inc02_dry_run_http_returns_diff_and_bound_token(
    client: AsyncClient,
) -> None:
    """INC-02 previews the reconciliation over HTTP and commits nothing."""
    incident_id, _ = await _trigger("INC-02")
    run_id = await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        parameters={"reconcile_source": "active_order_items"},
    )
    inventory_before = await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003"))
    ledger_before = await _ledger_count("PATCH_RECONCILE")
    status_before, resolved_before = await _incident_state(incident_id)
    assert status_before == "PATCH_READY"
    assert resolved_before is None
    assert await _audit_count(incident_id) == 0
    started = datetime.now(UTC)

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["x-correlation-id"].startswith("req_")
    body = response.json()
    assert set(body) == {
        "incident_id",
        "triage_run_id",
        "action_type",
        "target_ids",
        "parameters",
        "before_snapshot",
        "after_snapshot",
        "rows_affected",
        "sql_summary",
        "approval_token",
        "expires_at",
    }
    assert body["incident_id"] == str(incident_id)
    assert body["triage_run_id"] == str(run_id)
    assert body["action_type"] == "RECONCILE_ALLOCATED_INVENTORY"
    assert body["target_ids"] == ["WH-CHN-01"]
    assert body["parameters"] == {"reconcile_source": "active_order_items"}
    assert "PATCH_RECONCILE" in body["sql_summary"]

    before_rows = {
        str(row["sku_code"]): row
        for row in cast(list[dict[str, Any]], body["before_snapshot"]["inventory"])
    }
    after_rows = {
        str(row["sku_code"]): row
        for row in cast(list[dict[str, Any]], body["after_snapshot"]["inventory"])
    }
    assert before_rows["SKU-1002"]["recorded_allocated"] == 93
    assert before_rows["SKU-1002"]["true_open_allocated"] == 0
    assert after_rows["SKU-1002"]["recorded_allocated"] == 0
    assert after_rows["SKU-1003"]["recorded_allocated"] == 0
    assert body["rows_affected"] == 2 * len(after_rows)

    claims = verify_approval_token(
        body["approval_token"],
        expected_incident_id=incident_id,
        expected_triage_run_id=run_id,
        expected_action_type=body["action_type"],
        expected_target_ids=body["target_ids"],
        expected_parameters=body["parameters"],
    )
    assert claims.exp - claims.iat == settings.patch_approval_ttl_seconds
    assert datetime.fromisoformat(body["expires_at"]) == claims.expires_at
    assert started.timestamp() - 1 <= claims.iat <= datetime.now(UTC).timestamp() + 1

    assert await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003")) == inventory_before
    assert await _ledger_count("PATCH_RECONCILE") == ledger_before
    assert await _incident_state(incident_id) == (status_before, resolved_before)
    assert await _audit_count(incident_id) == 0


@_retry_test_on_transient_db_error
async def test_dry_run_http_returns_404_for_unknown_incident(
    client: AsyncClient,
) -> None:
    """An unknown incident id produces the standardized 404 envelope."""
    missing_id = uuid4()

    response = await client.post(f"/api/v1/incidents/{missing_id}/dry-run")

    assert response.status_code == 404
    body = _error_body(response)
    assert body["error_code"] == "NOT_FOUND"
    assert body["details"] == {"incident_id": str(missing_id)}
    assert body["correlation_id"] is not None


@_retry_test_on_transient_db_error
async def test_dry_run_http_requires_an_approved_triage_run(
    client: AsyncClient,
) -> None:
    """An incident without an approved run cannot receive an approval token."""
    incident_id, _ = await _trigger("INC-02")

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 409
    body = _error_body(response)
    assert body["error_code"] == "CONFLICT"
    assert body["details"]["incident_id"] == str(incident_id)
    assert body["details"]["required_critic_status"] == APPROVED_FOR_DRYRUN


@_retry_test_on_transient_db_error
async def test_dry_run_http_rejects_resolved_incident(client: AsyncClient) -> None:
    """A resolved incident can never be previewed again."""
    incident_id, _ = await _trigger("INC-02")
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )
    await _set_incident_status(incident_id, "RESOLVED")

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 409
    body = _error_body(response)
    assert body["error_code"] == "CONFLICT"
    assert body["details"] == {"incident_id": str(incident_id), "status": "RESOLVED"}


@_retry_test_on_transient_db_error
async def test_dry_run_http_rejects_manual_escalation_plan(
    client: AsyncClient,
) -> None:
    """A manual-escalation plan must never receive an approval token."""
    incident_id, _ = await _trigger("INC-02")
    run_id = await _seed_run(
        incident_id,
        action_type="MANUAL_ESCALATION_ONLY",
        target_ids=["SP-1002"],
        parameters={"manual_escalation": True},
    )

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 409
    body = _error_body(response)
    assert body["error_code"] == "CONFLICT"
    assert "manual escalation" in str(body["message"]).lower()
    assert body["details"]["triage_run_id"] == str(run_id)


@_retry_test_on_transient_db_error
async def test_dry_run_http_rejects_a_corrupted_persisted_plan(
    client: AsyncClient,
) -> None:
    """Corrupt persisted plans degrade to a safe conflict instead of executing."""
    incident_id, _ = await _trigger("INC-02")
    run_id = await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        raw_plan={"not": "a triage plan"},
    )

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 409
    body = _error_body(response)
    assert body["error_code"] == "CONFLICT"
    assert "invalid remediation plan" in str(body["message"]).lower()
    assert body["details"]["triage_run_id"] == str(run_id)


@_retry_test_on_transient_db_error
async def test_dry_run_http_uses_the_latest_approved_run(client: AsyncClient) -> None:
    """Newer blocked runs neither shadow nor replace the approved plan."""
    incident_id, _ = await _trigger("INC-02")
    now = datetime.now(UTC).replace(microsecond=0)
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        parameters={"reconcile_source": "older"},
        created_at=now - timedelta(minutes=10),
    )
    latest_id = await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        parameters={"reconcile_source": "newest"},
        created_at=now,
    )
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        parameters={"reconcile_source": "blocked-newer"},
        critic_status="BLOCKED_UNSAFE",
        created_at=now + timedelta(minutes=5),
    )

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["triage_run_id"] == str(latest_id)
    assert body["parameters"] == {"reconcile_source": "newest"}


async def test_dry_run_http_rejects_malformed_incident_id(client: AsyncClient) -> None:
    """Path validation rejects a non-UUID incident id with the standard envelope."""
    response = await client.post("/api/v1/incidents/not-a-uuid/dry-run")

    assert response.status_code == 422
    body = _error_body(response)
    assert body["error_code"] == "VALIDATION_ERROR"
    errors = body["details"]["errors"]
    assert isinstance(errors, list)
    assert errors[0]["loc"] == ["path", "incident_id"]
