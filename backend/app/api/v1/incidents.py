"""Incident queue and detail routes for the Support Control Tower."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.core.errors import NotFoundError
from app.schemas.common import IncidentStatus
from app.schemas.incident import IncidentDetail, IncidentLogRead, IncidentRead
from app.services import query_service

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.get("", response_model=list[IncidentRead])
async def list_incidents(
    status: Annotated[IncidentStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[IncidentRead]:
    """Return incidents ordered by SLA urgency."""
    return await query_service.list_incidents(status=status, limit=limit)


@router.get("/{incident_id}", response_model=IncidentDetail)
async def get_incident(
    incident_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> IncidentDetail:
    """Return one incident with its most recent correlated logs."""
    incident = await query_service.get_incident(incident_id)
    if incident is None:
        raise NotFoundError(
            "Incident was not found.",
            details={"incident_id": str(incident_id)},
        )
    logs = await query_service.list_incident_logs(incident_id, limit=limit)
    return IncidentDetail(**incident.model_dump(), logs=logs)


@router.get("/{incident_id}/logs", response_model=list[IncidentLogRead])
async def list_incident_logs(
    incident_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> list[IncidentLogRead]:
    """Return the most recent structured logs for one incident."""
    incident = await query_service.get_incident(incident_id)
    if incident is None:
        raise NotFoundError(
            "Incident was not found.",
            details={"incident_id": str(incident_id)},
        )
    return await query_service.list_incident_logs(incident_id, limit=limit)
