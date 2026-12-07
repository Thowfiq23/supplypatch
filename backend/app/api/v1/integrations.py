"""Partner EDI ingestion with automatic dead-letter routing."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Header, Request, status

from app.schemas.wms import OrderRead
from app.services import dlq_service

router = APIRouter(prefix="/integrations", tags=["integrations"])


@router.post("/orders", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def ingest_partner_order(
    request: Request,
    payload: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=100),
    ],
    source_system: Annotated[
        str,
        Header(alias="X-Source-System", min_length=1, max_length=60),
    ] = "PARTNER_ERP",
) -> OrderRead:
    """Validate one partner order and route malformed payloads into the DLQ."""
    correlation_id = str(getattr(request.state, "correlation_id", "unknown"))
    return await dlq_service.ingest_partner_order(
        payload,
        idempotency_key=idempotency_key,
        source_system=source_system,
        correlation_id=correlation_id,
    )
