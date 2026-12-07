"""HTTP contract coverage for the transactional dry-run endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response

from app.api.v1 import dry_run
from app.core.errors import ConflictError, NotFoundError
from app.main import app
from app.schemas.patch import DryRunResponse

pytestmark = pytest.mark.unit


def _dry_run_response(incident_id: UUID, triage_run_id: UUID) -> DryRunResponse:
    """Build one schema-valid dry-run response for route wiring tests."""
    return DryRunResponse(
        incident_id=incident_id,
        triage_run_id=triage_run_id,
        action_type="RECONCILE_ALLOCATED_INVENTORY",
        target_ids=["WH-CHN-01"],
        parameters={"reconcile_source": "active_order_items"},
        before_snapshot={
            "inventory": [{"sku_code": "SKU-1002", "recorded_allocated": 93}],
        },
        after_snapshot={
            "inventory": [{"sku_code": "SKU-1002", "recorded_allocated": 0}],
        },
        rows_affected=4,
        sql_summary="RECONCILE_ALLOCATED_INVENTORY: recomputed 2 inventory row(s).",
        approval_token="v1.payload.signature",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )


def _error_body(response: Response) -> dict[str, object]:
    """Return the standardized error envelope body."""
    body = response.json()
    assert isinstance(body, dict)
    return body


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Yield an in-process HTTP client bound to the FastAPI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


async def test_dry_run_route_returns_service_contract(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route returns the engine's preview and token unchanged."""
    incident_id = uuid4()
    triage_run_id = uuid4()
    expected = _dry_run_response(incident_id, triage_run_id)
    calls: list[UUID] = []

    async def fake_dry_run(
        requested_incident_id: UUID,
        *,
        now: datetime | None = None,
    ) -> DryRunResponse:
        calls.append(requested_incident_id)
        return expected

    monkeypatch.setattr(dry_run.patch_executor, "dry_run_remediation", fake_dry_run)

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 200
    assert calls == [incident_id]
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["x-correlation-id"].startswith("req_")
    assert response.json() == expected.model_dump(mode="json")


async def test_dry_run_route_maps_not_found_to_404_envelope(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unknown incident produces the standardized 404 envelope."""
    incident_id = uuid4()

    async def fake_dry_run(
        requested_incident_id: UUID,
        *,
        now: datetime | None = None,
    ) -> DryRunResponse:
        raise NotFoundError(
            "Incident was not found.",
            details={"incident_id": str(requested_incident_id)},
        )

    monkeypatch.setattr(dry_run.patch_executor, "dry_run_remediation", fake_dry_run)

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 404
    body = _error_body(response)
    assert body["error_code"] == "NOT_FOUND"
    assert body["details"] == {"incident_id": str(incident_id)}
    assert body["correlation_id"] is not None


async def test_dry_run_route_maps_conflict_to_409_envelope(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resolved or unapproved incident produces the standardized 409 envelope."""
    incident_id = uuid4()

    async def fake_dry_run(
        requested_incident_id: UUID,
        *,
        now: datetime | None = None,
    ) -> DryRunResponse:
        raise ConflictError(
            "Resolved incidents cannot be dry-run again.",
            details={"incident_id": str(requested_incident_id), "status": "RESOLVED"},
        )

    monkeypatch.setattr(dry_run.patch_executor, "dry_run_remediation", fake_dry_run)

    response = await client.post(f"/api/v1/incidents/{incident_id}/dry-run")

    assert response.status_code == 409
    body = _error_body(response)
    assert body["error_code"] == "CONFLICT"
    assert body["details"] == {
        "incident_id": str(incident_id),
        "status": "RESOLVED",
    }


async def test_dry_run_route_rejects_malformed_incident_id_without_calling_service(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Path validation rejects a non-UUID id before any service call."""
    called = False

    async def fake_dry_run(
        requested_incident_id: UUID,
        *,
        now: datetime | None = None,
    ) -> DryRunResponse:
        nonlocal called
        called = True
        return _dry_run_response(requested_incident_id, uuid4())

    monkeypatch.setattr(dry_run.patch_executor, "dry_run_remediation", fake_dry_run)

    response = await client.post("/api/v1/incidents/not-a-uuid/dry-run")

    assert response.status_code == 422
    assert called is False
    body = _error_body(response)
    assert body["error_code"] == "VALIDATION_ERROR"
    details = body["details"]
    assert isinstance(details, dict)
    errors = details["errors"]
    assert isinstance(errors, list)
    assert errors[0]["loc"] == ["path", "incident_id"]
