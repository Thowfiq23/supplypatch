"""Integration dead-letter queue inspection and idempotent replay routes."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.core.errors import NotFoundError
from app.schemas.dlq import DlqRead, DlqReplayRequest, DlqStatus
from app.services import dlq_service, query_service

router = APIRouter(prefix="/dlq", tags=["dlq"])


@router.get("", response_model=list[DlqRead])
async def list_dlq_entries(
    status_filter: Annotated[DlqStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[DlqRead]:
    """Return DLQ entries newest-first, optionally filtered by status."""
    return await query_service.list_dlq_entries(status=status_filter, limit=limit)


@router.get("/{dlq_id}", response_model=DlqRead)
async def get_dlq_entry(dlq_id: UUID) -> DlqRead:
    """Return one DLQ entry by primary key."""
    entry = await query_service.get_dlq_entry(dlq_id)
    if entry is None:
        raise NotFoundError(
            "DLQ entry was not found.",
            details={"dlq_id": str(dlq_id)},
        )
    return entry


@router.post("/{dlq_id}/replay", response_model=DlqRead)
async def replay_dlq_entry(
    dlq_id: UUID,
    payload: DlqReplayRequest,
) -> DlqRead:
    """Validate a patched payload and replay it once into the order pipeline."""
    return await dlq_service.replay_dlq_entry(dlq_id, payload.patched_payload)
