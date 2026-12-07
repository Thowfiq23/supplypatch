"""HTTP contract coverage for the idempotent DLQ replay endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response

from app.api.v1 import dlq
from app.core.errors import ConflictError, NotFoundError
from app.main import app
from app.schemas.dlq import DlqRead, DlqStatus, PartnerOrderPayload

pytestmark = pytest.mark.unit

PATCHED_PAYLOAD: dict[str, Any] = {
    "order_number": "ORD-2026-2001",
    "external_order_ref": "ERP-EXT-9001",
    "customer_name": "Nisha Rao",
    "ship_to_city": "Chennai",
    "items": [{"sku_code": "SKU-1001", "quantity": 5}],
}


def _dlq_entry(dlq_id: UUID, status: DlqStatus = "FAILED") -> DlqRead:
    """Build one schema-valid DLQ entry for route wiring tests."""
    replayed_order_id = uuid4() if status == "REPLAYED" else None
    return DlqRead(
        id=dlq_id,
        source_system="PARTNER_ERP",
        idempotency_key="dlq-inc03-qty-string",
        raw_payload={
            **PATCHED_PAYLOAD,
            "items": [{"sku_code": "SKU-1001", "quantity": "five"}],
        },
        patched_payload=PATCHED_PAYLOAD if status == "REPLAYED" else None,
        error_code="EDI_SCHEMA_VALIDATION_FAILED",
        validation_errors=[
            {
                "loc": ["items", 0, "quantity"],
                "msg": "Input should be a valid integer",
                "type": "int_parsing",
            }
        ],
        status=status,
        replayed_order_id=replayed_order_id,
        created_at=datetime.now(UTC),
        replayed_at=datetime.now(UTC) if status == "REPLAYED" else None,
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


async def test_replay_route_returns_replayed_entry(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route validates the payload and returns the committed DLQ row."""
    dlq_id = uuid4()
    expected = _dlq_entry(dlq_id, status="REPLAYED")
    calls: list[tuple[UUID, PartnerOrderPayload]] = []

    async def fake_replay(
        requested_id: UUID,
        patched_payload: PartnerOrderPayload,
    ) -> DlqRead:
        calls.append((requested_id, patched_payload))
        return expected

    monkeypatch.setattr(dlq.dlq_service, "replay_dlq_entry", fake_replay)

    response = await client.post(
        f"/api/v1/dlq/{dlq_id}/replay",
        json={"patched_payload": PATCHED_PAYLOAD},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["x-correlation-id"].startswith("req_")
    assert response.json() == expected.model_dump(mode="json")
    assert len(calls) == 1
    assert calls[0][0] == dlq_id
    assert calls[0][1].external_order_ref == "ERP-EXT-9001"
    assert calls[0][1].items[0].quantity == 5


async def test_replay_route_rejects_invalid_patched_payload(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """String quantities are rejected before the replay service is called."""
    dlq_id = uuid4()
    calls: list[UUID] = []

    async def fake_replay(
        requested_id: UUID,
        patched_payload: PartnerOrderPayload,
    ) -> DlqRead:
        calls.append(requested_id)
        return _dlq_entry(requested_id, status="REPLAYED")

    monkeypatch.setattr(dlq.dlq_service, "replay_dlq_entry", fake_replay)

    response = await client.post(
        f"/api/v1/dlq/{dlq_id}/replay",
        json={
            "patched_payload": {
                **PATCHED_PAYLOAD,
                "items": [{"sku_code": "SKU-1001", "quantity": "five"}],
            }
        },
    )

    assert response.status_code == 422
    body = _error_body(response)
    assert body["error_code"] == "VALIDATION_ERROR"
    assert calls == []
    details = body["details"]
    assert isinstance(details, dict)
    errors = details["errors"]
    assert isinstance(errors, list)
    assert any(
        error.get("loc", [])[-1:] == ["quantity"] for error in errors if isinstance(error, dict)
    )


async def test_replay_route_maps_conflict_to_409(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second replay returns the standardized conflict envelope."""
    dlq_id = uuid4()

    async def fake_replay(
        requested_id: UUID,
        patched_payload: PartnerOrderPayload,
    ) -> DlqRead:
        raise ConflictError(
            "Only FAILED DLQ entries can be replayed.",
            details={"dlq_id": str(requested_id), "status": "REPLAYED"},
        )

    monkeypatch.setattr(dlq.dlq_service, "replay_dlq_entry", fake_replay)

    response = await client.post(
        f"/api/v1/dlq/{dlq_id}/replay",
        json={"patched_payload": PATCHED_PAYLOAD},
    )

    assert response.status_code == 409
    body = _error_body(response)
    assert body["error_code"] == "CONFLICT"
    assert body["details"] == {"dlq_id": str(dlq_id), "status": "REPLAYED"}


async def test_replay_route_maps_missing_entry_to_404(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unknown DLQ identifier returns the standardized not-found envelope."""
    dlq_id = uuid4()

    async def fake_replay(
        requested_id: UUID,
        patched_payload: PartnerOrderPayload,
    ) -> DlqRead:
        raise NotFoundError(
            "DLQ entry was not found.",
            details={"dlq_id": str(requested_id)},
        )

    monkeypatch.setattr(dlq.dlq_service, "replay_dlq_entry", fake_replay)

    response = await client.post(
        f"/api/v1/dlq/{dlq_id}/replay",
        json={"patched_payload": PATCHED_PAYLOAD},
    )

    assert response.status_code == 404
    body = _error_body(response)
    assert body["error_code"] == "NOT_FOUND"
    assert body["details"] == {"dlq_id": str(dlq_id)}
