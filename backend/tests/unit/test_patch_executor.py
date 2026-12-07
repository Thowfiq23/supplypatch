"""Offline unit coverage for the dry-run engine's pure boundary logic."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.core.errors import ConflictError
from app.models import TriageRun
from app.services.patch_executor import _parse_plan, _utc_now, dry_run_remediation

pytestmark = pytest.mark.unit


def test_utc_now_rejects_naive_datetimes() -> None:
    """Naive clocks are rejected before any transaction is opened."""
    naive = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC).replace(tzinfo=None)

    with pytest.raises(ValueError, match="timezone-aware"):
        _utc_now(naive)


def test_utc_now_normalizes_offsets_to_utc() -> None:
    """An aware caller clock is canonicalized to UTC."""
    ist = timezone(timedelta(hours=5, minutes=30))
    reference = datetime(2026, 1, 1, 17, 30, tzinfo=ist)

    assert _utc_now(reference) == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


async def test_dry_run_rejects_naive_now_before_database_access() -> None:
    """The public entry point validates ``now`` before touching the engine."""
    naive = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC).replace(tzinfo=None)

    with pytest.raises(ValueError, match="timezone-aware"):
        await dry_run_remediation(uuid4(), now=naive)


def test_parse_plan_maps_corrupted_json_to_conflict() -> None:
    """A corrupted persisted plan degrades to a typed 409, never execution."""
    run_id = uuid4()
    run = TriageRun(id=run_id, triage_plan={"not": "a triage plan"})

    with pytest.raises(ConflictError) as exc_info:
        _parse_plan(run)

    assert exc_info.value.status_code == 409
    assert exc_info.value.details["triage_run_id"] == str(run_id)
