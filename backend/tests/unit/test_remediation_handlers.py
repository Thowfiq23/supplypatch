"""Offline unit coverage for typed remediation handler contracts and validation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationError
from app.models import Incident
from app.schemas.common import ActionType
from app.schemas.patch import DryRunResponse
from app.schemas.triage import ProposedRemediation
from app.services.remediation_handlers import (
    MAX_REMEDIATION_TARGETS,
    REMEDIATION_HANDLERS,
    HandlerContext,
    HandlerResult,
    _coerce_quantity,
    _merge_payload,
    _normalized_targets,
    get_remediation_handler,
    run_remediation_handler,
)

pytestmark = pytest.mark.unit

_ALL_TYPED_ACTIONS: frozenset[str] = frozenset(
    {
        "RELEASE_STALE_LOCK_AND_REQUEUE",
        "RECONCILE_ALLOCATED_INVENTORY",
        "PATCH_AND_REPLAY_DLQ",
        "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
        "REROUTE_ORDER_WAREHOUSE",
    }
)


def _context(
    *,
    action_type: ActionType = "RECONCILE_ALLOCATED_INVENTORY",
    target_ids: list[str] | None = None,
    parameters: dict[str, str | int | float | bool] | None = None,
    now: datetime | None = None,
) -> HandlerContext:
    """Build a handler context without touching a database session."""
    incident_id = uuid4()
    incident = Incident(
        id=incident_id,
        incident_key="SP-UNIT-001",
        correlation_id="corr-sp-unit-001",
    )
    return HandlerContext(
        incident=incident,
        triage_run_id=uuid4(),
        remediation=ProposedRemediation(
            action_type=action_type,
            target_ids=target_ids or ["WH-CHN-01"],
            parameters=dict(parameters or {}),
            explanation="Unit fixture remediation explanation.",
            rollback_strategy="Unit fixture rollback strategy.",
        ),
        diagnostic_results={},
        blast_radius={},
        dry_run=True,
        now=now or datetime.now(UTC),
    )


def test_registry_covers_every_typed_action_except_manual_escalation() -> None:
    """Every allowlisted action has exactly one typed handler."""
    assert set(REMEDIATION_HANDLERS) == _ALL_TYPED_ACTIONS
    assert MAX_REMEDIATION_TARGETS == 25
    for action_type in _ALL_TYPED_ACTIONS:
        handler = get_remediation_handler(cast(ActionType, action_type))
        assert callable(handler)


def test_manual_escalation_never_has_an_automated_handler() -> None:
    """Manual escalation must not reach the dry-run engine."""
    with pytest.raises(ValidationError, match="MANUAL_ESCALATION_ONLY"):
        get_remediation_handler("MANUAL_ESCALATION_ONLY")


def test_unknown_action_is_rejected() -> None:
    """A fabricated action name cannot dispatch a handler."""
    with pytest.raises(ValidationError, match="No remediation handler"):
        get_remediation_handler(cast(ActionType, "DROP TABLE orders"))


def test_handler_context_rejects_naive_datetimes() -> None:
    """Timezone-naive clocks are rejected at the typed boundary."""
    with pytest.raises(ValueError, match="timezone-aware"):
        _context(now=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC).replace(tzinfo=None))


def test_handler_result_rejects_invalid_counts_and_blank_summary() -> None:
    """A handler cannot return a negative row count or empty SQL summary."""
    with pytest.raises(ValueError, match="non-negative"):
        HandlerResult(
            before_snapshot={},
            after_snapshot={},
            rows_affected=-1,
            sql_summary="UPDATE inventory",
        )
    with pytest.raises(ValueError, match="must not be blank"):
        HandlerResult(
            before_snapshot={},
            after_snapshot={},
            rows_affected=0,
            sql_summary="   ",
        )


def test_normalized_targets_strips_deduplicates_and_bounds() -> None:
    """Targets are canonicalized before any database work."""
    context = _context(
        target_ids=[" ORD-2026-9101 ", "ORD-2026-9101", "WH-CHN-01"],
    )

    assert _normalized_targets(context) == ("ORD-2026-9101", "WH-CHN-01")

    with pytest.raises(ValidationError, match="blank"):
        _normalized_targets(_context(target_ids=["   "]))

    with pytest.raises(ValidationError, match="invalid identifier"):
        _normalized_targets(_context(target_ids=["ORD-2026-9101; DROP TABLE orders"]))

    oversized = [f"TARGET-{index}" for index in range(MAX_REMEDIATION_TARGETS + 1)]
    with pytest.raises(ValidationError, match="safety limit"):
        _normalized_targets(_context(target_ids=oversized))


async def test_invalid_targets_fail_before_session_access() -> None:
    """Dispatch validates the plan even when no session is available."""
    context = _context(target_ids=["   "])

    with pytest.raises(ValidationError, match="blank"):
        await run_remediation_handler(cast(AsyncSession, None), context)


async def test_inc04_rejects_unsafe_job_identifier_before_session_access() -> None:
    """Batch job names are identifiers, never SQL fragments."""
    context = _context(
        action_type="CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
        target_ids=["inventory_ledger"],
        parameters={"batch_job": "dispatch; DROP TABLE orders"},
    )

    with pytest.raises(ValidationError, match="valid identifier"):
        await run_remediation_handler(cast(AsyncSession, None), context)


def test_coerce_quantity_accepts_integers_words_and_whole_floats() -> None:
    """DLQ repairs may only produce positive integer quantities."""
    assert _coerce_quantity("five") == 5
    assert _coerce_quantity(" 12 ") == 12
    assert _coerce_quantity(3.0) == 3
    assert _coerce_quantity(3.5) is None
    assert _coerce_quantity(True) is None
    assert _coerce_quantity("many") is None
    assert _coerce_quantity(None) is None


def test_merge_payload_merges_nested_objects_recursively() -> None:
    """Operator patches merge into nested payload objects without dropping keys."""
    target: dict[str, object] = {
        "customer_name": "Original",
        "items": [{"sku_code": "SKU-1001", "quantity": "five"}],
        "shipping": {"city": None, "priority": "STANDARD"},
    }

    _merge_payload(
        target,
        {
            "shipping": {"city": "Chennai"},
            "items": [{"sku_code": "SKU-1002", "quantity": 5}],
        },
    )

    assert target["shipping"] == {"city": "Chennai", "priority": "STANDARD"}
    assert target["items"] == [{"sku_code": "SKU-1002", "quantity": 5}]
    assert target["customer_name"] == "Original"


def _dry_run_response(**overrides: object) -> DryRunResponse:
    """Build a minimal valid dry-run response for schema tests."""
    payload: dict[str, object] = {
        "incident_id": uuid4(),
        "triage_run_id": uuid4(),
        "action_type": "RECONCILE_ALLOCATED_INVENTORY",
        "target_ids": ["WH-CHN-01"],
        "parameters": {"reconcile_source": "active_order_items"},
        "before_snapshot": {"inventory": []},
        "after_snapshot": {"inventory": []},
        "rows_affected": 0,
        "sql_summary": "RECONCILE_ALLOCATED_INVENTORY: no drift detected.",
        "approval_token": "v1.payload.signature",
        "expires_at": datetime.now(UTC),
    }
    payload.update(overrides)
    return DryRunResponse.model_validate(payload)


def test_dry_run_response_is_strict_and_rejects_negative_row_counts() -> None:
    """The API contract forbids unknown fields and negative row counts."""
    response = _dry_run_response()
    assert response.rows_affected == 0

    with pytest.raises(PydanticValidationError):
        _dry_run_response(rows_affected=-1)

    with pytest.raises(PydanticValidationError):
        _dry_run_response(unexpected_field="nope")
