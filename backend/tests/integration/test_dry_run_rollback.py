"""Integration coverage for the transactional ``SAVEPOINT`` dry-run engine.

Every test triggers a real Chaos Lab scenario, seeds a deterministic
``APPROVED_FOR_DRYRUN`` triage run, executes the typed remediation handler through
:func:`dry_run_remediation`, and then proves from fresh database sessions that the
preview left **zero** persisted mutations behind. The required T4.1 regression is
:func:`test_inc02_dry_run_returns_reconciled_diff_and_commits_nothing`.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import InterfaceError as SqlalchemyInterfaceError
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.core.database import app_session_factory
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.models import (
    Incident,
    IncidentLog,
    IntegrationDlq,
    Inventory,
    InventoryLedger,
    Order,
    OrderItem,
    Sku,
    TriageRun,
    Warehouse,
)
from app.safety.approval import (
    ApprovalTokenError,
    compute_payload_hash,
    verify_approval_token,
)
from app.schemas.common import ActionType
from app.schemas.triage import ProposedRemediation, TriagePlanOutput
from app.services import chaos_locks, chaos_service
from app.services.patch_executor import dry_run_remediation

pytestmark = pytest.mark.integration

APPROVED_FOR_DRYRUN = "APPROVED_FOR_DRYRUN"

# The verification suite runs against a remote Supabase pooler. Windows can
# surface a silently dead TLS socket as an ``OSError`` (semaphore timeout) long
# after the dry-run itself completed, so retry only transport-level failures.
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
    """Retry one whole dry-run test after a transport failure.

    Every dry-run rolls back, so replaying a test from a freshly reset sandbox
    can never observe partial patch state. Application errors are not retried.
    """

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

    return cast(TestFunc, wrapper)


@pytest.fixture(autouse=True)
async def _isolated_chaos_sandbox(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Run offline and reset the shared sandbox before and after every test."""
    monkeypatch.setattr(settings, "llm_provider", "mock")
    monkeypatch.setattr(settings, "embedding_provider", "mock")
    await _retry_transient(chaos_service.reset_chaos)
    try:
        yield
    finally:
        await _retry_transient(chaos_service.reset_chaos)


def _plan(
    *,
    action_type: ActionType,
    target_ids: Sequence[str],
    parameters: dict[str, str | int | float | bool] | None = None,
) -> TriagePlanOutput:
    """Build one schema-valid triage plan for a dry-run fixture."""
    return TriagePlanOutput(
        root_cause="Dry-run integration fixture root cause with sufficient detail.",
        contributing_factors=["Dry-run integration fixture contributing factor."],
        cited_runbook_codes=["SOP-DRYRUN-001"],
        confidence_score=0.9,
        remediation=ProposedRemediation(
            action_type=action_type,
            target_ids=list(target_ids),
            parameters=dict(parameters or {}),
            explanation="Dry-run integration fixture remediation explanation.",
            rollback_strategy="Dry-run integration fixture rollback strategy.",
        ),
        customer_rca_markdown=(
            "# Dry-Run Fixture RCA\n\nIntegration fixture customer-facing RCA markdown."
        ),
    )


async def _trigger(scenario_code: str) -> UUID:
    """Inject one scenario and return its incident id."""
    response = await chaos_service.trigger_scenario(scenario_code)
    return response.incident_id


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
    """Persist one triage run and return its primary key."""
    plan = raw_plan
    if plan is None:
        plan = _plan(
            action_type=action_type,
            target_ids=target_ids,
            parameters=parameters,
        ).model_dump(mode="json")
    async with app_session_factory() as session, session.begin():
        run = TriageRun(
            incident_id=incident_id,
            llm_provider="mock",
            llm_model="dry-run-fixture-v1",
            diagnostic_results={},
            blast_radius={},
            retrieved_runbooks={"runbooks": []},
            triage_plan=plan,
            critic_status=critic_status,
            critic_notes="dry-run integration fixture",
            duration_ms=0,
            created_at=created_at or datetime.now(UTC),
        )
        session.add(run)
        await session.flush()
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


async def _order_count() -> int:
    """Return the total number of persisted orders."""
    async with app_session_factory() as session:
        return int((await session.execute(select(func.count()).select_from(Order))).scalar_one())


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


async def _dlq_states(
    idempotency_keys: Sequence[str],
) -> dict[str, tuple[str, dict[str, Any] | None, UUID | None]]:
    """Return persisted DLQ status, patched payload, and replayed order id."""
    async with app_session_factory() as session:
        rows = (
            (
                await session.execute(
                    select(IntegrationDlq)
                    .where(IntegrationDlq.idempotency_key.in_(list(idempotency_keys)))
                    .order_by(IntegrationDlq.idempotency_key)
                )
            )
            .scalars()
            .all()
        )
    return {
        entry.idempotency_key: (
            entry.status,
            entry.patched_payload,
            entry.replayed_order_id,
        )
        for entry in rows
    }


async def _cleared_batch_log_count() -> int:
    """Return the number of persisted batch-clear audit log rows."""
    async with app_session_factory() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(IncidentLog)
                    .where(IncidentLog.event == "batch.dispatch.cleared")
                )
            ).scalar_one()
        )


def _assert_token_binding(
    response: Any,
    *,
    fixed_now: datetime,
) -> None:
    """Verify the signed token binds the exact remediation and TTL window."""
    claims = verify_approval_token(
        response.approval_token,
        expected_incident_id=response.incident_id,
        expected_triage_run_id=response.triage_run_id,
        expected_action_type=response.action_type,
        expected_target_ids=response.target_ids,
        expected_parameters=response.parameters,
    )
    assert claims.iat == int(fixed_now.timestamp())
    assert claims.exp - claims.iat == settings.patch_approval_ttl_seconds
    assert response.expires_at == datetime.fromtimestamp(claims.exp, tz=UTC)
    assert claims.payload_hash == compute_payload_hash(
        response.target_ids,
        response.parameters,
    )


@_retry_test_on_transient_db_error
async def test_inc02_dry_run_returns_reconciled_diff_and_commits_nothing() -> None:
    """INC-02 reconciles negative ATP in the preview and rolls every write back."""
    incident_id = await _trigger("INC-02")
    run_id = await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        parameters={"reconcile_source": "active_order_items"},
    )
    warehouse_before = await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003"))
    ledger_before = await _ledger_count("PATCH_RECONCILE")
    fixed_now = datetime.now(UTC).replace(microsecond=0)

    response = await dry_run_remediation(incident_id, now=fixed_now)

    assert response.incident_id == incident_id
    assert response.triage_run_id == run_id
    assert response.action_type == "RECONCILE_ALLOCATED_INVENTORY"
    assert response.target_ids == ["WH-CHN-01"]
    assert response.parameters == {"reconcile_source": "active_order_items"}
    assert response.rows_affected == 4
    assert "PATCH_RECONCILE" in response.sql_summary

    before_rows = {str(row["sku_code"]): row for row in response.before_snapshot["inventory"]}
    after_rows = {str(row["sku_code"]): row for row in response.after_snapshot["inventory"]}
    assert before_rows["SKU-1002"]["recorded_allocated"] == 93
    assert before_rows["SKU-1002"]["true_open_allocated"] == 0
    assert before_rows["SKU-1002"]["available_to_promise"] == -3
    assert after_rows["SKU-1002"]["recorded_allocated"] == 0
    assert after_rows["SKU-1002"]["available_to_promise"] == 90
    assert (
        after_rows["SKU-1002"]["recorded_allocated"]
        != before_rows["SKU-1002"]["recorded_allocated"]
    )
    assert after_rows["SKU-1003"]["recorded_allocated"] == 0
    assert after_rows["SKU-1003"]["available_to_promise"] == 110

    _assert_token_binding(response, fixed_now=fixed_now)
    replacement = "B" if response.approval_token.endswith("A") else "A"
    tampered = f"{response.approval_token[:-1]}{replacement}"
    with pytest.raises(ApprovalTokenError):
        verify_approval_token(tampered)

    assert await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003")) == warehouse_before
    assert await _ledger_count("PATCH_RECONCILE") == ledger_before


@_retry_test_on_transient_db_error
async def test_dry_run_rejects_resolved_incident() -> None:
    """A resolved incident can never be previewed again."""
    incident_id = await _trigger("INC-02")
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
    )
    await _set_incident_status(incident_id, "RESOLVED")

    with pytest.raises(ConflictError) as exc_info:
        await dry_run_remediation(incident_id)

    assert exc_info.value.status_code == 409
    assert exc_info.value.details["status"] == "RESOLVED"


@_retry_test_on_transient_db_error
async def test_dry_run_requires_an_approved_triage_run() -> None:
    """Blocked-only history is not enough to issue an approval token."""
    incident_id = await _trigger("INC-02")
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        critic_status="BLOCKED_UNSAFE",
    )

    with pytest.raises(ConflictError) as exc_info:
        await dry_run_remediation(incident_id)

    assert exc_info.value.status_code == 409
    assert exc_info.value.details["required_critic_status"] == APPROVED_FOR_DRYRUN
    assert exc_info.value.details["incident_id"] == str(incident_id)


@_retry_test_on_transient_db_error
async def test_dry_run_returns_not_found_for_unknown_incident() -> None:
    """An unknown incident id produces a typed 404."""
    missing_id = uuid4()

    with pytest.raises(NotFoundError) as exc_info:
        await dry_run_remediation(missing_id)

    assert exc_info.value.status_code == 404
    assert exc_info.value.details["incident_id"] == str(missing_id)


@_retry_test_on_transient_db_error
async def test_dry_run_uses_the_latest_approved_run_only() -> None:
    """Newer blocked runs neither shadow nor replace the approved plan."""
    incident_id = await _trigger("INC-02")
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
        target_ids=["SKU-1003"],
        parameters={"reconcile_source": "newest"},
        created_at=now,
    )
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["SKU-1002"],
        parameters={"reconcile_source": "blocked-newer"},
        critic_status="BLOCKED_UNSAFE",
        created_at=now + timedelta(minutes=5),
    )

    response = await dry_run_remediation(incident_id, now=now)

    assert response.triage_run_id == latest_id
    assert response.target_ids == ["SKU-1003"]
    assert response.parameters == {"reconcile_source": "newest"}


@_retry_test_on_transient_db_error
async def test_dry_run_rejects_manual_escalation_plan() -> None:
    """A manual-escalation plan must never receive an approval token."""
    incident_id = await _trigger("INC-02")
    await _seed_run(
        incident_id,
        action_type="MANUAL_ESCALATION_ONLY",
        target_ids=["SP-1002"],
        parameters={"manual_escalation": True},
    )

    with pytest.raises(ConflictError) as exc_info:
        await dry_run_remediation(incident_id)

    assert "manual escalation" in exc_info.value.message.lower()


@_retry_test_on_transient_db_error
async def test_dry_run_rejects_a_corrupted_persisted_plan() -> None:
    """Corrupt JSON plans degrade to a safe conflict instead of executing."""
    incident_id = await _trigger("INC-02")
    await _seed_run(
        incident_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        raw_plan={"not": "a triage plan"},
    )

    with pytest.raises(ConflictError) as exc_info:
        await dry_run_remediation(incident_id)

    assert "invalid remediation plan" in exc_info.value.message.lower()


@_retry_test_on_transient_db_error
async def test_inc01_dry_run_reports_blocking_lock_without_releasing_it() -> None:
    """INC-01 previews the requeue but leaves the managed lock holder untouched."""
    incident_id = await _trigger("INC-01")
    lock = chaos_locks.get_lock_snapshot("INC-01")
    assert lock is not None
    order_numbers = ("ORD-2026-9101", "ORD-2026-9102", "ORD-2026-9103")
    orders_before = {number: await _order_state(number) for number in order_numbers}
    inventory_before = await _inventory_state("WH-CHN-01", ("SKU-1001",))
    fixed_now = datetime.now(UTC).replace(microsecond=0)
    await _seed_run(
        incident_id,
        action_type="RELEASE_STALE_LOCK_AND_REQUEUE",
        target_ids=[*order_numbers, "WH-CHN-01", "SKU-1001"],
        parameters={"reason": "stale_lock_holder"},
    )

    response = await dry_run_remediation(incident_id, now=fixed_now)

    assert response.rows_affected == 7
    active_locks = response.before_snapshot["active_locks"]
    assert isinstance(active_locks, list)
    assert active_locks[0]["key"] == "INC-01"
    assert active_locks[0]["blocking_pid"] == lock.blocking_pid
    assert response.after_snapshot["lock_release_executed"] is False
    assert response.after_snapshot["released_blocking_pids"] == []
    after_orders = response.after_snapshot["orders"]
    assert isinstance(after_orders, list)
    expected_statuses = dict.fromkeys(order_numbers, "ALLOCATED")
    assert {row["order_number"]: row["status"] for row in after_orders} == expected_statuses

    still_active = chaos_locks.get_lock_snapshot("INC-01")
    assert still_active is not None
    assert still_active.blocking_pid == lock.blocking_pid
    assert {number: await _order_state(number) for number in order_numbers} == orders_before
    assert await _inventory_state("WH-CHN-01", ("SKU-1001",)) == inventory_before
    _assert_token_binding(response, fixed_now=fixed_now)


@_retry_test_on_transient_db_error
async def test_inc03_dry_run_skips_unrepairable_payloads_and_writes_nothing() -> None:
    """INC-03 replays only self-repairable rows and leaves DLQ/order state intact."""
    incident_id = await _trigger("INC-03")
    keys = (
        "chaos-inc03-qty-string",
        "chaos-inc03-unknown-sku",
        "chaos-inc03-missing-city",
    )
    dlq_before = await _dlq_states(keys)
    order_count_before = await _order_count()
    fixed_now = datetime.now(UTC).replace(microsecond=0)
    await _seed_run(
        incident_id,
        action_type="PATCH_AND_REPLAY_DLQ",
        target_ids=["ORD-2026-9001", "ORD-2026-9002", "ORD-2026-9003"],
        parameters={"replay_mode": "patched_payload"},
    )

    response = await dry_run_remediation(incident_id, now=fixed_now)

    assert response.rows_affected == 2
    replayed = response.after_snapshot["dlq_entries"]
    assert isinstance(replayed, list) and len(replayed) == 1
    assert replayed[0]["idempotency_key"] == "chaos-inc03-qty-string"
    assert replayed[0]["status"] == "REPLAYED"
    assert replayed[0]["replayed_order_number"] == "ORD-2026-9001"
    assert replayed[0]["order_created"] is True
    patched_payload = replayed[0]["patched_payload"]
    assert isinstance(patched_payload, dict)
    assert patched_payload["items"][0]["quantity"] == 5
    skipped = response.after_snapshot["skipped_entries"]
    assert isinstance(skipped, list)
    assert {row["idempotency_key"] for row in skipped} == {
        "chaos-inc03-unknown-sku",
        "chaos-inc03-missing-city",
    }
    assert all(row["status"] == "SKIPPED_REQUIRES_OPERATOR_INPUT" for row in skipped)

    assert await _dlq_states(keys) == dlq_before
    assert await _order_count() == order_count_before
    assert await _order_state("ORD-2026-9001") is None
    assert "2 unrepairable payload(s)" in response.sql_summary
    _assert_token_binding(response, fixed_now=fixed_now)


@_retry_test_on_transient_db_error
async def test_inc03_dry_run_fails_when_no_payload_is_repairable() -> None:
    """An unknown SKU without an override cannot silently replay."""
    incident_id = await _trigger("INC-03")
    await _seed_run(
        incident_id,
        action_type="PATCH_AND_REPLAY_DLQ",
        target_ids=["chaos-inc03-unknown-sku"],
        parameters={"replay_mode": "patched_payload"},
    )

    with pytest.raises(ValidationError) as exc_info:
        await dry_run_remediation(incident_id)

    assert exc_info.value.status_code == 422
    unrepairable = exc_info.value.details["unrepairable_entries"]
    assert isinstance(unrepairable, list) and len(unrepairable) == 1
    assert unrepairable[0]["idempotency_key"] == "chaos-inc03-unknown-sku"
    assert unrepairable[0]["details"]["required_parameter"] == "sku_code"


@_retry_test_on_transient_db_error
async def test_inc04_dry_run_does_not_persist_the_batch_clear_log() -> None:
    """INC-04 returns advisory DDL text but only inserts a rolled-back audit row."""
    incident_id = await _trigger("INC-04")
    cleared_before = await _cleared_batch_log_count()
    fixed_now = datetime.now(UTC).replace(microsecond=0)
    await _seed_run(
        incident_id,
        action_type="CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
        target_ids=["inventory_ledger", "incident_logs"],
        parameters={"batch_job": "batch-dispatch-monitor"},
    )

    first = await dry_run_remediation(incident_id, now=fixed_now)
    second = await dry_run_remediation(incident_id, now=fixed_now + timedelta(seconds=1))

    assert first.rows_affected == 1
    assert second.rows_affected == 1
    assert first.after_snapshot["job_name"] == "batch-dispatch-monitor"
    assert first.after_snapshot["already_cleared"] is False
    assert second.after_snapshot["already_cleared"] is False
    assert "CREATE INDEX CONCURRENTLY" in str(first.after_snapshot["index_recommendation"])
    assert "no schema DDL was executed" in first.sql_summary
    assert await _cleared_batch_log_count() == cleared_before
    _assert_token_binding(first, fixed_now=fixed_now)


@_retry_test_on_transient_db_error
async def test_inc05_dry_run_previews_reroute_and_restores_every_row() -> None:
    """INC-05 allocates at the alternate hub only inside the rolled-back preview."""
    incident_id = await _trigger("INC-05")
    order_before = await _order_state("ORD-2026-9005")
    assert order_before is not None
    assert order_before[0] == "BACKORDERED"
    assert order_before[1] == "WH-CHN-01"
    inventory_before = {
        code: await _inventory_state(code, ("SKU-1008",))
        for code in ("WH-CHN-01", "WH-BLR-01", "WH-MUM-01")
    }
    ledger_before = await _ledger_count("PATCH_REROUTE")
    fixed_now = datetime.now(UTC).replace(microsecond=0)
    await _seed_run(
        incident_id,
        action_type="REROUTE_ORDER_WAREHOUSE",
        target_ids=["ORD-2026-9005", "WH-CHN-01", "SKU-1008"],
        parameters={"source_warehouse_code": "WH-CHN-01"},
    )

    response = await dry_run_remediation(incident_id, now=fixed_now)

    assert response.rows_affected == 2
    after_orders = response.after_snapshot["orders"]
    assert isinstance(after_orders, list) and len(after_orders) == 1
    after_order = after_orders[0]
    assert after_order["warehouse_code"] == "WH-BLR-01"
    assert after_order["status"] == "ALLOCATED"
    assert after_order["items"][0]["allocated_qty"] == 6

    assert await _order_state("ORD-2026-9005") == order_before
    for code, state in inventory_before.items():
        assert await _inventory_state(code, ("SKU-1008",)) == state
    assert await _ledger_count("PATCH_REROUTE") == ledger_before
    _assert_token_binding(response, fixed_now=fixed_now)


@_retry_test_on_transient_db_error
async def test_handler_exception_after_writes_still_rolls_everything_back() -> None:
    """A mid-handler conflict after releasing stock must restore the rows too."""
    incident_id = await _trigger("INC-05")
    order_before = await _order_state("ORD-2026-1002")
    assert order_before is not None
    assert order_before[0] == "ALLOCATED"
    assert order_before[2]["SKU-1002"] == (1, 1)
    assert order_before[2]["SKU-1003"] == (4, 4)
    inventory_before = await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003"))
    ledger_before = await _ledger_count("PATCH_REROUTE_RELEASE")
    await _seed_run(
        incident_id,
        action_type="REROUTE_ORDER_WAREHOUSE",
        target_ids=["ORD-2026-1002"],
        parameters={"target_warehouse_code": "WH-DOES-NOT-EXIST"},
    )

    with pytest.raises(ConflictError) as exc_info:
        await dry_run_remediation(incident_id)

    assert "No active alternative warehouse" in exc_info.value.message
    assert await _order_state("ORD-2026-1002") == order_before
    assert await _inventory_state("WH-CHN-01", ("SKU-1002", "SKU-1003")) == inventory_before
    assert await _ledger_count("PATCH_REROUTE_RELEASE") == ledger_before
