"""Atomic, idempotent replay of failed partner payloads into the OMS."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import app_session_factory
from app.core.errors import ConflictError, NotFoundError
from app.core.errors import ValidationError as AppValidationError
from app.core.logging import get_logger
from app.models import IntegrationDlq, Order
from app.schemas.dlq import DlqRead, PartnerOrderPayload
from app.schemas.wms import OrderCreate, OrderItemCreate, OrderRead
from app.services import incident_service, wms_service

__all__ = ["ingest_partner_order", "replay_dlq_entry"]

logger = get_logger(__name__)

# Partner payloads do not carry an SLA. Replayed orders default to a 24-hour
# standard SLA unless the operator supplies an explicit timezone-aware value.
_DEFAULT_SLA_HOURS = 24
_INGEST_ERROR_CODE = "EDI_SCHEMA_VALIDATION_FAILED"
_INC03_SCENARIO_CODE = "INC-03"
_INC03_SLA_MINUTES = 120
_INC03_TITLE = "Malformed partner EDI payloads routed to dead-letter queue"
_INC03_DESCRIPTION = (
    "The partner ERP gateway submitted an order payload that failed schema "
    "validation. The raw payload is parked in integration_dlq for inspection "
    "and idempotent replay."
)


async def ingest_partner_order(
    raw_payload: Mapping[str, Any],
    *,
    idempotency_key: str,
    source_system: str,
    correlation_id: str,
) -> OrderRead:
    """Validate and ingest one partner order, routing invalid payloads to the DLQ.

    Invalid payloads are persisted with their Pydantic error array, linked to an
    open ``INC-03`` incident, and returned as a standardized ``422`` envelope
    containing the DLQ ticket ID. Valid payloads are created and allocated in
    one transaction.
    """
    now = datetime.now(UTC)
    try:
        payload = PartnerOrderPayload.model_validate(dict(raw_payload))
    except PydanticValidationError as exc:
        validation_errors = _serialize_validation_errors(exc)
        async with app_session_factory() as session, session.begin():
            existing_dlq_id = (
                await session.execute(
                    select(IntegrationDlq.id).where(
                        IntegrationDlq.idempotency_key == idempotency_key
                    )
                )
            ).scalar_one_or_none()
            if existing_dlq_id is not None:
                raise ConflictError(
                    "A DLQ entry already exists for this idempotency key.",
                    details={
                        "idempotency_key": idempotency_key,
                        "dlq_entry_id": str(existing_dlq_id),
                    },
                ) from exc

            incident = await incident_service.open_scenario_incident(
                session,
                scenario_code=_INC03_SCENARIO_CODE,
                title=_INC03_TITLE,
                description=_INC03_DESCRIPTION,
                severity="P2",
                error_code=_INGEST_ERROR_CODE,
                correlation_id=correlation_id,
                now=now,
                sla_minutes=_INC03_SLA_MINUTES,
            )
            entry = IntegrationDlq(
                source_system=source_system,
                idempotency_key=idempotency_key,
                raw_payload=dict(raw_payload),
                patched_payload=None,
                error_code=_INGEST_ERROR_CODE,
                validation_errors=validation_errors,
                status="FAILED",
                created_at=now,
            )
            session.add(entry)
            await session.flush()
            await incident_service.emit_incident_log(
                session,
                incident=incident,
                correlation_id=correlation_id,
                service="integration-gateway",
                level="ERROR",
                event="edi.schema.validation_failed",
                message=("Partner order payload failed validation and was routed to the DLQ."),
                context={
                    "dlq_entry_id": str(entry.id),
                    "idempotency_key": idempotency_key,
                    "error_code": _INGEST_ERROR_CODE,
                    "validation_error_count": len(validation_errors),
                },
            )
            dlq_id = entry.id
            incident_id = incident.id
            incident_key = incident.incident_key

        raise AppValidationError(
            "Partner order payload failed validation.",
            details={
                "dlq_entry_id": str(dlq_id),
                "incident_id": str(incident_id),
                "incident_key": incident_key,
                "validation_errors": validation_errors,
            },
        ) from exc

    order_payload = _to_order_create(payload, now=now)
    try:
        async with app_session_factory() as session, session.begin():
            existing_dlq_id = (
                await session.execute(
                    select(IntegrationDlq.id).where(
                        IntegrationDlq.idempotency_key == idempotency_key
                    )
                )
            ).scalar_one_or_none()
            if existing_dlq_id is not None:
                raise ConflictError(
                    "A DLQ entry already exists for this idempotency key.",
                    details={
                        "idempotency_key": idempotency_key,
                        "dlq_entry_id": str(existing_dlq_id),
                    },
                )
            existing_order_id = (
                await session.execute(
                    select(Order.id).where(Order.external_order_ref == payload.external_order_ref)
                )
            ).scalar_one_or_none()
            if existing_order_id is not None:
                raise ConflictError(
                    "An order already exists for this external reference.",
                    details={
                        "external_order_ref": payload.external_order_ref,
                        "order_id": str(existing_order_id),
                    },
                )
            order = await wms_service.create_order_in_session(
                session,
                order_payload,
                external_order_ref=payload.external_order_ref,
                now=now,
            )
    except IntegrityError as exc:
        raise ConflictError(
            "Partner order ingestion conflicted with an existing order.",
            details={"external_order_ref": payload.external_order_ref},
        ) from exc

    logger.info(
        "partner_order_ingested",
        order_id=str(order.id),
        external_order_ref=payload.external_order_ref,
        status=order.status,
    )
    return order


def _serialize_validation_errors(exc: PydanticValidationError) -> list[dict[str, Any]]:
    """Return JSON-safe Pydantic errors for the DLQ inspector."""
    return [
        {
            "loc": list(error["loc"]),
            "msg": error["msg"],
            "type": error["type"],
        }
        for error in exc.errors()
    ]


def _to_order_create(payload: PartnerOrderPayload, *, now: datetime) -> OrderCreate:
    """Map a validated partner payload to the internal order contract."""
    return OrderCreate(
        customer_name=payload.customer_name,
        ship_to_city=payload.ship_to_city,
        priority=payload.priority,
        sla_due_at=payload.sla_due_at or now + timedelta(hours=_DEFAULT_SLA_HOURS),
        items=[
            OrderItemCreate(sku_code=item.sku_code, ordered_qty=item.quantity)
            for item in payload.items
        ],
    )


async def replay_dlq_entry(
    dlq_id: UUID,
    patched_payload: PartnerOrderPayload,
) -> DlqRead:
    """Validate one patched payload and replay it exactly once.

    The DLQ row is locked, the order and its allocation are created through the
    shared WMS transaction helper, and the row moves to ``REPLAYED`` in the same
    commit. A second replay of the same row returns ``409 Conflict``.
    """
    now = datetime.now(UTC)
    sla_due_at = patched_payload.sla_due_at or now + timedelta(hours=_DEFAULT_SLA_HOURS)
    order_payload = OrderCreate(
        customer_name=patched_payload.customer_name,
        ship_to_city=patched_payload.ship_to_city,
        priority=patched_payload.priority,
        sla_due_at=sla_due_at,
        items=[
            OrderItemCreate(
                sku_code=item.sku_code,
                ordered_qty=item.quantity,
            )
            for item in patched_payload.items
        ],
    )

    try:
        async with app_session_factory() as session, session.begin():
            entry = (
                await session.execute(
                    select(IntegrationDlq).where(IntegrationDlq.id == dlq_id).with_for_update()
                )
            ).scalar_one_or_none()
            if entry is None:
                raise NotFoundError(
                    "DLQ entry was not found.",
                    details={"dlq_id": str(dlq_id)},
                )
            if entry.status != "FAILED":
                raise ConflictError(
                    "Only FAILED DLQ entries can be replayed.",
                    details={
                        "dlq_id": str(dlq_id),
                        "status": entry.status,
                    },
                )

            existing_order_id = (
                await session.execute(
                    select(Order.id).where(
                        Order.external_order_ref == patched_payload.external_order_ref
                    )
                )
            ).scalar_one_or_none()
            if existing_order_id is not None:
                raise ConflictError(
                    "An order already exists for this external reference.",
                    details={
                        "external_order_ref": patched_payload.external_order_ref,
                        "order_id": str(existing_order_id),
                    },
                )

            try:
                order = await wms_service.create_order_in_session(
                    session,
                    order_payload,
                    external_order_ref=patched_payload.external_order_ref,
                    now=now,
                )
            except IntegrityError as exc:
                raise ConflictError(
                    "DLQ replay conflicted with an existing order.",
                    details={
                        "external_order_ref": patched_payload.external_order_ref,
                    },
                ) from exc

            entry.patched_payload = patched_payload.model_dump(mode="json")
            entry.status = "REPLAYED"
            entry.replayed_order_id = order.id
            entry.replayed_at = now
            await session.flush()

            logger.info(
                "dlq_entry_replayed",
                dlq_id=str(entry.id),
                order_id=str(order.id),
                external_order_ref=patched_payload.external_order_ref,
            )
            return DlqRead.model_validate(entry)
    except IntegrityError as exc:
        raise ConflictError(
            "DLQ replay conflicted with an existing record.",
            details={"dlq_id": str(dlq_id)},
        ) from exc
