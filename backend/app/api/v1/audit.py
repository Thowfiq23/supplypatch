"""Immutable applied-patch audit log route."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.schemas.patch import PatchAuditRead
from app.services import audit_service

router = APIRouter(prefix="/audit-logs", tags=["audit"])


@router.get("", response_model=list[PatchAuditRead])
async def list_audit_logs(
    incident_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[PatchAuditRead]:
    """Return applied patches newest-first, optionally scoped to one incident."""
    return await audit_service.list_audit_logs(
        incident_id=incident_id,
        limit=limit,
    )
