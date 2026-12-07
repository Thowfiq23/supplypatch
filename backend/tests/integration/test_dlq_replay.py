"""Live integration coverage for partner EDI ingestion and idempotent replay."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import suppress
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.core.database import app_session_factory, readonly_session_factory
from app.core.errors import ConflictError, NotFoundError
from app.main import app
from app.models import (
    Incident,
    IncidentLog,
    IntegrationDlq,
    InventoryLedger,
    Order,
    OrderItem,
)
from app.services import chaos_service, wms_service

pytestmark = pytest.mark.integration

_CORRELATION_PREFIX = "test-ingest-"
_REF_PREFIX = "TEST-INGEST-"


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Yield an in-process HTTP client bound to the real FastAPI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


@pytest.fixture(autouse=True)
async def _clean_sandbox() -> AsyncIterator[None]:
    """Reset the sandbox before and after each ingestion test."""
    await chaos_service.reset_chaos()
    await _purge_ingestion_artifacts()
    yield
    await _purge_ingestion_artifacts()
    await chaos_service.reset_chaos()


def _valid_payload(external_ref: str) -> dict[str, object]:
    return {
        "order_number": f"ORD-{external_ref}",
        "external_order_ref": external_ref,
        "customer_name": "Nisha Rao",
        "ship_to_city": "Chennai",
        "items": [{"sku_code": "SKU-1001", "quantity": 2}],
    }


async def _purge_ingestion_artifacts() -> None:
    """Cancel and delete test orders, DLQ rows, and correlated logs."""
    async with readonly_session_factory() as session:
        orders = list(
            (
                await session.execute(
                    select(Order).where(Order.external_order_ref.like(f"{_REF_PREFIX}%"))
                )
            )
            .scalars()
            .all()
        )

    for order in orders:
        if order.status not in {"CANCELLED", "SHIPPED"}:
            with suppress(ConflictError, NotFoundError):
                await wms_service.update_order_status(order.id, "CANCELLED")

    async with app_session_factory() as session, session.begin():
        order_ids = [order.id for order in orders]
        order_numbers = [order.order_number for order in orders]
        if order_numbers:
            await session.execute(
                delete(InventoryLedger).where(InventoryLedger.reference_id.in_(order_numbers))
            )
        await session.execute(
            delete(IntegrationDlq).where(IntegrationDlq.idempotency_key.like(f"{_REF_PREFIX}%"))
        )
        await session.execute(
            delete(IncidentLog).where(IncidentLog.correlation_id.like(f"{_CORRELATION_PREFIX}%"))
        )
        if order_ids:
            await session.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
            await session.execute(delete(Order).where(Order.id.in_(order_ids)))


async def _dlq_entry(dlq_id: UUID) -> IntegrationDlq:
    async with readonly_session_factory() as session:
        return (
            await session.execute(select(IntegrationDlq).where(IntegrationDlq.id == dlq_id))
        ).scalar_one()


async def _incident(incident_id: UUID) -> Incident:
    async with readonly_session_factory() as session:
        return (
            await session.execute(select(Incident).where(Incident.id == incident_id))
        ).scalar_one()


async def test_valid_partner_order_is_created_and_allocated(client: AsyncClient) -> None:
    """A valid partner payload creates exactly one allocated or backordered order."""
    external_ref = f"{_REF_PREFIX}{uuid4().hex[:10].upper()}"
    response = await client.post(
        "/api/v1/integrations/orders",
        json=_valid_payload(external_ref),
        headers={
            "Idempotency-Key": external_ref,
            "X-Correlation-ID": f"{_CORRELATION_PREFIX}{external_ref}",
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["external_order_ref"] == external_ref
    assert body["status"] in {"ALLOCATED", "BACKORDERED"}
    assert body["items"][0]["ordered_qty"] == 2


async def test_invalid_payload_routes_to_dlq_and_replays_once(client: AsyncClient) -> None:
    """A malformed payload returns a DLQ ticket, then replays atomically once."""
    external_ref = f"{_REF_PREFIX}{uuid4().hex[:10].upper()}"
    payload = _valid_payload(external_ref)
    payload["items"] = [{"sku_code": "SKU-1001", "quantity": "five"}]
    correlation_id = f"{_CORRELATION_PREFIX}{external_ref}"

    rejected = await client.post(
        "/api/v1/integrations/orders",
        json=payload,
        headers={
            "Idempotency-Key": external_ref,
            "X-Correlation-ID": correlation_id,
        },
    )

    assert rejected.status_code == 422, rejected.text
    rejected_body = rejected.json()
    assert rejected_body["error_code"] == "VALIDATION_ERROR"
    details = rejected_body["details"]
    assert isinstance(details, dict)
    dlq_id = UUID(str(details["dlq_entry_id"]))
    incident_id = UUID(str(details["incident_id"]))
    assert details["incident_key"] == "SP-1003"

    dlq_entry = await _dlq_entry(dlq_id)
    assert dlq_entry.status == "FAILED"
    assert dlq_entry.raw_payload["items"][0]["quantity"] == "five"
    assert dlq_entry.validation_errors[0]["loc"][-1] == "quantity"
    assert (await _incident(incident_id)).status == "OPEN"

    patched_payload = _valid_payload(external_ref)
    replayed = await client.post(
        f"/api/v1/dlq/{dlq_id}/replay",
        json={"patched_payload": patched_payload},
        headers={"X-Correlation-ID": f"{correlation_id}-replay"},
    )

    assert replayed.status_code == 200, replayed.text
    replayed_body = replayed.json()
    assert replayed_body["status"] == "REPLAYED"
    assert replayed_body["replayed_order_id"] is not None
    normalized = replayed_body["patched_payload"]
    assert normalized["external_order_ref"] == external_ref
    assert normalized["items"] == patched_payload["items"]
    assert normalized["priority"] == "STANDARD"
    assert normalized["sla_due_at"] is None

    duplicate = await client.post(
        f"/api/v1/dlq/{dlq_id}/replay",
        json={"patched_payload": patched_payload},
        headers={"X-Correlation-ID": f"{correlation_id}-duplicate"},
    )

    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["error_code"] == "CONFLICT"


async def test_duplicate_external_reference_returns_conflict(client: AsyncClient) -> None:
    """A second valid order with the same external reference is rejected."""
    external_ref = f"{_REF_PREFIX}{uuid4().hex[:10].upper()}"
    payload = _valid_payload(external_ref)

    first = await client.post(
        "/api/v1/integrations/orders",
        json=payload,
        headers={
            "Idempotency-Key": f"{external_ref}-first",
            "X-Correlation-ID": f"{_CORRELATION_PREFIX}{external_ref}-first",
        },
    )
    assert first.status_code == 201, first.text

    second = await client.post(
        "/api/v1/integrations/orders",
        json=payload,
        headers={
            "Idempotency-Key": f"{external_ref}-second",
            "X-Correlation-ID": f"{_CORRELATION_PREFIX}{external_ref}-second",
        },
    )

    assert second.status_code == 409, second.text
    assert second.json()["error_code"] == "CONFLICT"
