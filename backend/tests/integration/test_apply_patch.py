"""Integration coverage for approved patch apply, audit logging, and RCA export.

Every test runs against the real sandbox database. Apply tests commit, so the
autouse fixture resets the Chaos Lab sandbox and removes T4.2 audit artifacts
before and after each test. Transport-only pooler failures are retried after a
sandbox reset; application errors are never retried.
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
from sqlalchemy import delete, func, select
from sqlalchemy.exc import InterfaceError as SqlalchemyInterfaceError
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.core.database import app_session_factory
from app.main import app
from app.models import (
    Incident,
    IncidentLog,
    Inventory,
    InventoryLedger,
    Order,
    OrderItem,
    PatchAuditLog,
    Sku,
    TriageRun,
    Warehouse,
)
from app.safety.approval import sign_approval_token
from app.schemas.common import ActionType
from app.schemas.triage import ProposedRemediation, TriagePlanOutput
from app.services import chaos_locks, chaos_service
from app.services.patch_executor import dry_run_remediation

pytestmark = pytest.mark.integration

APPROVED_FOR_DRYRUN = "APPROVED_FOR_DRYRUN"
SCENARIO_CODES = ("INC-01", "INC-02", "INC-03", "INC-04", "INC-05")

_TRANSIENT_DB_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    asyncio.TimeoutError,
    SqlalchemyInterfaceError,
    OperationalError,
)
_RETRY_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 2.0


async def _retry_transient[OperationT](
    operation: Callable[[], Awaitable[OperationT]],
) -> OperationT:
    """Run one idempotent database operation again after a pooler disconnect."""
    for attempt in range(1, _RETRY_ATTEMPTS + 1):
        try:
            return await operation()
        except _TRANSIENT_DB_ERRORS:
            if attempt == _RETRY_ATTEMPTS:
                raise
            await asyncio.sleep(_RETRY_BACKOFF_SECONDS * attempt)
    raise RuntimeError("unreachable")


def _retry_test_on_transient_db_error[
    TestFunc: Callable[..., Awaitable[Any]],
](func: TestFunc) -> TestFunc:
    """Retry one whole apply test after a transport failure and sandbox reset."""

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        for attempt in range(1, _RETRY_ATTEMPTS + 1):
            try:
                return await func(*args, **kwargs)
            except _TRANSIENT_DB_ERRORS:
                if attempt == _RETRY_ATTEMPTS:
                    raise
                await asyncio.sleep(_RETRY_BACKOFF_SECONDS * attempt)
                await _retry_transient(chaos_service.reset_chaos)
                await _retry_transient(_purge_apply_artifacts)

    return cast(TestFunc, wrapper)


async def _purge_apply_artifacts() -> None:
    """Remove T4.2 audit rows and patch-written logs from scenario incidents."""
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


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Yield an in-process HTTP client bound to the FastAPI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


@pytest.fixture(autouse=True)
async def _isolated_apply_sandbox(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Run offline and reset the shared sandbox before and after every test."""
    monkeypatch.setattr(settings, "llm_provider", "mock")
    monkeypatch.setattr(settings, "embedding_provider", "mock")
    await _retry_transient(chaos_service.reset_chaos)
    await _retry_transient(_purge_apply_artifacts)
    try:
        yield
    finally:
        await _retry_transient(chaos_service.reset_chaos)
        await _retry_transient(_purge_apply_artifacts)


def _plan(
    *,
    action_type: ActionType,
    target_ids: Sequence[str],
    parameters: dict[str, str | int | float | bool] | None = None,
) -> TriagePlanOutput:
    """Build one schema-valid triage plan for an apply fixture."""
    return TriagePlanOutput(
        root_cause="Integration fixture root cause with sufficient detail.",
        contributing_factors=["Integration fixture contributing factor."],
        cited_runbook_codes=["SOP-INV-002"],
        confidence_score=0.9,
        remediation=ProposedRemediation(
            action_type=action_type,
            target_ids=list(target_ids),
            parameters=dict(parameters or {}),
            explanation="Integration fixture remediation explanation.",
            rollback_strategy="Restore the previous state from the immutable audit snapshot.",
        ),
        customer_rca_markdown=(
            "# Integration Fixture RCA\n\nCustomer-facing RCA markdown for the apply test."
        ),
    )


def _diagnostic_results() -> dict[str, Any]:
    """Build persisted diagnostic evidence used by the RCA exporter."""
    return {
        "scenario_code": None,
        "error_code": None,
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
                    "duration_ms": 4.2,
                    "truncated": False,
                },
            }
        ],
        "blast_radius": {
            "affected_order_ids": ["ORD-2026-1002"],
            "affected_warehouses": ["WH-CHN-01"],
            "affected_skus": ["SKU-1002"],
            "impacted_units": 3,
            "sla_breach_imminent": True,
        },
    }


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
) -> UUID:
    """Persist one approved triage run and mark the incident patch-ready."""
    plan = _plan(
        action_type=action_type,
        target_ids=target_ids,
        parameters=parameters,
    )
    async with app_session_factory() as session, session.begin():
        incident = await session.get(Incident, incident_id, with_for_update=True)
        assert incident is not None
        run = TriageRun(
            incident_id=incident_id,
            llm_provider="mock",
            llm_model="apply-fixture-v1",
            diagnostic_results=_diagnostic_results(),
            blast_radius=_diagnostic_results()["blast_radius"],
            retrieved_runbooks={
                "runbooks": [
                    {
                        "runbook_code": "SOP-INV-002",
                        "title": "ATP reconciliation",
                        "score": 0.91,
                        "content_markdown": "Recompute allocation from active order items.",
                    }
                ]
            },
            triage_plan=plan.model_dump(mode="json"),
            critic_status=critic_status,
            critic_notes="apply integration fixture",
            duration_ms=0,
            created_at=datetime.now(UTC),
        )
        session.add(run)
        await session.flush()
        if critic_status == APPROVED_FOR_DRYRUN:
            incident.status = "PATCH_READY"
        return run.id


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


async def _order_state(
    order_number: str,
) -> tuple[str, str | None, dict[str, tuple[int, int]]] | None:
    """Return one order's status, warehouse code, and per-SKU quantities."""
    async with app_session_factory() as session:
        row = (
            await session.execute(
                select(Order, Warehouse.code)
                .join(Warehouse, Warehouse.id == Order.assigned_warehouse_id, isouter=True)
                .where(Order.order_number == order_number)
            )
        ).first()
        if row is None:
            return None
        order, warehouse_code = row
        item_rows = (
            await session.execute(
                select(Sku.sku_code, OrderItem.ordered_qty, OrderItem.allocated_qty)
                .join(Sku, Sku.id == OrderItem.sku_id)
                .where(OrderItem.order_id == order.id)
                .order_by(Sku.sku_code)
            )
        ).all()
    return (
        str(order.status),
        str(warehouse_code) if warehouse_code is not None else None,
        {
            str(item.sku_code): (int(item.ordered_qty), int(item.allocated_qty))
            for item in item_rows
        },
    )


async def _incident_state(incident_id: UUID) -> tuple[str, datetime | None]:
    """Return one incident's status and resolution timestamp."""
    async with app_session_factory() as session:
        incident = await session.get(Incident, incident_id)
        assert incident is not None
        return str(incident.status), incident.resolved_at


async def _audit_rows(incident_id: UUID) -> list[PatchAuditLog]:
    """Return audit rows for one incident in application order."""
    async with app_session_factory() as session:
        return list(
            (
                await session.execute(
                    select(PatchAuditLog)
                    .where(PatchAuditLog.incident_id == incident_id)
                    .order_by(PatchAuditLog.applied_at, PatchAuditLog.id)
                )
            )
            .scalars()
            .all()
        )


async def _ledger_count(reason_code: str, *, reference_id: str | None = None) -> int:
    """Return the number of ledger rows written for one remediation reason."""
    statement = (
        select(func.count())
        .select_from(InventoryLedger)
        .where(InventoryLedger.reason_code == reason_code)
    )
    if reference_id is not None:
        statement = statement.where(InventoryLedger.reference_id == reference_id)
    async with app_session_factory() as session:
        return int((await session.execute(statement)).scalar_one())


async def _cleared_logs(incident_id: UUID) -> list[IncidentLog]:
    """Return patch-written batch-clear audit rows for one incident."""
    async with app_session_factory() as session:
        return list(
            (
                await session.execute(
                    select(IncidentLog)
                    .where(
                        IncidentLog.incident_id == incident_id,
                        IncidentLog.event == "batch.dispatch.cleared",
                    )
                    .order_by(IncidentLog.created_at, IncidentLog.id)
                )
            )
            .scalars()
            .all()
        )


def _error_body(response: Response) -> dict[str, Any]:
    """Return the standardized error envelope body."""
    body = response.json()
    assert isinstance(body, dict)
    return cast(dict[str, Any], body)


@_retry_test_on_transient_db_error
async def test_inc02_apply_commits_patch_audit_and_resolves(
    client: AsyncClient,
) -> None:
    """INC-02 commits the reconciliation, writes audit, and resolves the incident."""
    incident_id, incident_key = await _trigger("INC-02")
    run_id = await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        parameters={"reconcile_source": "active_order_items"},
    )
    dry_run = await dry_run_remediation(incident_id)
    inventory_before = await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003"))
    ledger_before = await _ledger_count("PATCH_RECONCILE", reference_id=incident_key)

    response = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={
            "approval_token": dry_run.approval_token,
            "operator_note": "  Approved after diff review.  ",
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "RESOLVED"
    audit_id = UUID(body["audit_id"])
    assert body["after_snapshot"] == dry_run.after_snapshot

    audits = await _audit_rows(incident_id)
    assert len(audits) == 1
    audit = audits[0]
    assert audit.id == audit_id
    assert audit.triage_run_id == run_id
    assert audit.action_type == "RECONCILE_ALLOCATED_INVENTORY"
    assert audit.executed_sql_summary == dry_run.sql_summary
    assert audit.before_snapshot == dry_run.before_snapshot
    assert audit.after_snapshot == dry_run.after_snapshot
    assert audit.operator_note == "Approved after diff review."
    assert "audit snapshot" in audit.rollback_strategy

    status, resolved_at = await _incident_state(incident_id)
    assert status == "RESOLVED"
    assert resolved_at is not None

    inventory_after = await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003"))
    assert inventory_after["SKU-1002"][0] == inventory_before["SKU-1002"][0]
    assert inventory_after["SKU-1002"][1] == 0
    assert inventory_after["SKU-1003"][1] == 0
    assert inventory_after["SKU-1002"][2] > inventory_before["SKU-1002"][2]
    reconciled_rows = cast(list[dict[str, Any]], dry_run.after_snapshot["inventory"])
    assert len(reconciled_rows) >= 2
    assert await _ledger_count("PATCH_RECONCILE", reference_id=incident_key) == ledger_before + len(
        reconciled_rows
    )

    audit_list = await client.get(
        "/api/v1/audit-logs",
        params={"incident_id": str(incident_id)},
    )
    assert audit_list.status_code == 200, audit_list.text
    audit_rows = audit_list.json()
    assert len(audit_rows) == 1
    assert audit_rows[0]["id"] == str(audit_id)
    assert audit_rows[0]["incident_key"] == incident_key
    assert audit_rows[0]["action_type"] == "RECONCILE_ALLOCATED_INVENTORY"
    assert audit_rows[0]["operator_note"] == "Approved after diff review."

    rca = await client.get(f"/api/v1/incidents/{incident_id}/rca")
    assert rca.status_code == 200, rca.text
    assert rca.headers["content-type"].startswith("text/markdown")
    assert f'filename="RCA-{incident_key}.md"' in rca.headers["content-disposition"]
    assert "# Root Cause Analysis" in rca.text
    assert "## 7. Applied Patch Diff" in rca.text
    assert str(audit_id) in rca.text
    assert "Approved after diff review." in rca.text
    assert "## 8. Follow-Up Actions" in rca.text

    replay = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": dry_run.approval_token, "operator_note": "Replay."},
    )
    assert replay.status_code == 409
    assert _error_body(replay)["error_code"] == "CONFLICT"
    assert len(await _audit_rows(incident_id)) == 1


@_retry_test_on_transient_db_error
async def test_tampered_token_is_rejected_without_mutation(client: AsyncClient) -> None:
    """A tampered signature produces 403 and commits nothing."""
    incident_id, _ = await _trigger("INC-02")
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )
    dry_run = await dry_run_remediation(incident_id)
    inventory_before = await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003"))
    version, payload_b64, signature_b64 = dry_run.approval_token.split(".")
    replacement = "B" if signature_b64[0] != "B" else "A"
    tampered = f"{version}.{payload_b64}.{replacement}{signature_b64[1:]}"

    response = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": tampered, "operator_note": ""},
    )

    assert response.status_code == 403
    body = _error_body(response)
    assert body["error_code"] == "FORBIDDEN"
    assert "signature" in body["details"]["reason"]
    assert await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003")) == inventory_before
    status, resolved_at = await _incident_state(incident_id)
    assert status == "PATCH_READY"
    assert resolved_at is None
    assert await _audit_rows(incident_id) == []


@_retry_test_on_transient_db_error
async def test_expired_token_is_rejected_without_mutation(client: AsyncClient) -> None:
    """A token whose TTL elapsed cannot apply a patch."""
    incident_id, _ = await _trigger("INC-02")
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )
    expired = await dry_run_remediation(
        incident_id,
        now=datetime.now(UTC) - timedelta(minutes=15),
    )
    inventory_before = await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003"))

    response = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": expired.approval_token, "operator_note": ""},
    )

    assert response.status_code == 403
    body = _error_body(response)
    assert body["error_code"] == "FORBIDDEN"
    assert "expired" in body["details"]["reason"]
    assert await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003")) == inventory_before
    assert await _audit_rows(incident_id) == []


@_retry_test_on_transient_db_error
async def test_token_bound_to_different_payload_is_rejected(
    client: AsyncClient,
) -> None:
    """A valid token for different target ids cannot apply the persisted plan."""
    incident_id, _ = await _trigger("INC-02")
    run_id = await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        parameters={"reconcile_source": "active_order_items"},
    )
    token = sign_approval_token(
        incident_id=incident_id,
        triage_run_id=run_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["SKU-1003"],
        parameters={"reconcile_source": "active_order_items"},
    )
    inventory_before = await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003"))

    response = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": token, "operator_note": ""},
    )

    assert response.status_code == 403
    body = _error_body(response)
    assert body["error_code"] == "FORBIDDEN"
    assert "payload" in body["details"]["reason"]
    assert await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003")) == inventory_before
    assert await _audit_rows(incident_id) == []


@_retry_test_on_transient_db_error
async def test_token_bound_to_another_incident_is_rejected(
    client: AsyncClient,
) -> None:
    """A token minted for another incident cannot be replayed here."""
    incident_id, _ = await _trigger("INC-02")
    run_id = await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )
    token = sign_approval_token(
        incident_id=uuid4(),
        triage_run_id=run_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )

    response = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": token, "operator_note": ""},
    )

    assert response.status_code == 403
    body = _error_body(response)
    assert body["error_code"] == "FORBIDDEN"
    assert "incident_id" in body["details"]["reason"]
    assert await _audit_rows(incident_id) == []


@_retry_test_on_transient_db_error
async def test_apply_rejects_unknown_incident(client: AsyncClient) -> None:
    """An unknown incident id produces the standardized 404 envelope."""
    missing_id = uuid4()
    token = sign_approval_token(
        incident_id=missing_id,
        triage_run_id=uuid4(),
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )

    response = await client.post(
        f"/api/v1/incidents/{missing_id}/apply-patch",
        json={"approval_token": token, "operator_note": ""},
    )

    assert response.status_code == 404
    body = _error_body(response)
    assert body["error_code"] == "NOT_FOUND"
    assert body["details"]["incident_id"] == str(missing_id)


@_retry_test_on_transient_db_error
async def test_apply_rejects_missing_approved_run(client: AsyncClient) -> None:
    """A token that names no persisted triage run cannot apply."""
    incident_id, _ = await _trigger("INC-02")
    missing_run_id = uuid4()
    token = sign_approval_token(
        incident_id=incident_id,
        triage_run_id=missing_run_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )

    response = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": token, "operator_note": ""},
    )

    assert response.status_code == 409
    body = _error_body(response)
    assert body["error_code"] == "CONFLICT"
    assert body["details"]["triage_run_id"] == str(missing_run_id)
    assert await _audit_rows(incident_id) == []


@_retry_test_on_transient_db_error
async def test_inc01_apply_releases_lock_and_requeues_atomically(
    client: AsyncClient,
) -> None:
    """INC-01 releases the managed holder before committing the requeue."""
    incident_id, _ = await _trigger("INC-01")
    lock = chaos_locks.get_lock_snapshot("INC-01")
    assert lock is not None
    order_numbers = ("ORD-2026-9101", "ORD-2026-9102", "ORD-2026-9103")
    inventory_before = await _inventory_state("WH-CHN-01", ("SKU-1001",))
    ledger_before = await _ledger_count("PATCH_REQUEUE")
    await _seed_run(
        incident_id,
        action_type="RELEASE_STALE_LOCK_AND_REQUEUE",
        target_ids=[*order_numbers, "WH-CHN-01", "SKU-1001"],
        parameters={"reason": "stale_lock_holder"},
    )
    dry_run = await dry_run_remediation(incident_id)
    assert dry_run.after_snapshot["lock_release_executed"] is False

    response = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": dry_run.approval_token, "operator_note": "Lock released."},
    )

    assert response.status_code == 200, response.text
    assert chaos_locks.get_lock_snapshot("INC-01") is None
    for order_number in order_numbers:
        state = await _order_state(order_number)
        assert state is not None
        status, _, items = state
        assert status == "ALLOCATED"
        assert all(ordered == allocated for ordered, allocated in items.values())

    inventory_after = await _inventory_state("WH-CHN-01", ("SKU-1001",))
    assert inventory_after["SKU-1001"][0] == inventory_before["SKU-1001"][0]
    assert inventory_after["SKU-1001"][1] == inventory_before["SKU-1001"][1] + 5
    assert inventory_after["SKU-1001"][2] > inventory_before["SKU-1001"][2]
    assert await _ledger_count("PATCH_REQUEUE") == ledger_before + 3

    audits = await _audit_rows(incident_id)
    assert len(audits) == 1
    assert audits[0].after_snapshot["lock_release_executed"] is True
    assert audits[0].after_snapshot["released_blocking_pids"] == [lock.blocking_pid]
    assert audits[0].operator_note == "Lock released."


@_retry_test_on_transient_db_error
async def test_inc04_apply_writes_one_batch_clear_log(client: AsyncClient) -> None:
    """INC-04 commits exactly one batch-clear audit log and the patch audit row."""
    incident_id, _ = await _trigger("INC-04")
    await _seed_run(
        incident_id,
        action_type="CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
        target_ids=["inventory_ledger", "incident_logs"],
        parameters={"batch_job": "batch-dispatch-monitor"},
    )
    dry_run = await dry_run_remediation(incident_id)
    cleared_before = await _cleared_logs(incident_id)

    response = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": dry_run.approval_token, "operator_note": "Batch cleared."},
    )

    assert response.status_code == 200, response.text
    cleared_after = await _cleared_logs(incident_id)
    assert len(cleared_after) == len(cleared_before) + 1
    log = cleared_after[-1]
    assert log.service == "patch-executor"
    assert log.event == "batch.dispatch.cleared"
    assert log.context_json["job_name"] == "batch-dispatch-monitor"
    assert "CREATE INDEX CONCURRENTLY" in log.context_json["index_recommendation"]

    audits = await _audit_rows(incident_id)
    assert len(audits) == 1
    assert audits[0].after_snapshot["cleared_log_id"] == str(log.id)

    replay = await client.post(
        f"/api/v1/incidents/{incident_id}/apply-patch",
        json={"approval_token": dry_run.approval_token, "operator_note": "Replay."},
    )
    assert replay.status_code == 409
    assert len(await _cleared_logs(incident_id)) == len(cleared_before) + 1


@_retry_test_on_transient_db_error
async def test_rca_without_apply_reports_pending_patch(client: AsyncClient) -> None:
    """RCA export works before apply and clearly marks the patch as pending."""
    incident_id, incident_key = await _trigger("INC-02")
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )

    response = await client.get(f"/api/v1/incidents/{incident_id}/rca")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/markdown")
    assert f'filename="RCA-{incident_key}.md"' in response.headers["content-disposition"]
    assert "No patch has been applied to this incident yet." in response.text
    assert "pending human confirmation" in response.text
    assert "## 5. SQL Evidence" in response.text
    assert "baseline_atp_drift" in response.text


@_retry_test_on_transient_db_error
async def test_rca_requires_a_triage_run(client: AsyncClient) -> None:
    """RCA export without any triage evidence is a typed conflict."""
    incident_id, _ = await _trigger("INC-02")

    response = await client.get(f"/api/v1/incidents/{incident_id}/rca")

    assert response.status_code == 409
    body = _error_body(response)
    assert body["error_code"] == "CONFLICT"
    assert body["details"]["incident_id"] == str(incident_id)


@_retry_test_on_transient_db_error
async def test_audit_log_unknown_incident_returns_empty_list(
    client: AsyncClient,
) -> None:
    """Filtering the audit trail by an unknown incident returns no rows."""
    response = await client.get(
        "/api/v1/audit-logs",
        params={"incident_id": str(uuid4())},
    )

    assert response.status_code == 200
    assert response.json() == []
