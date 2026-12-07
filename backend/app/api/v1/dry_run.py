"""Transactional dry-run preview route."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from app.schemas.patch import DryRunResponse
from app.services import patch_executor

router = APIRouter(prefix="/incidents", tags=["patches"])


@router.post(
    "/{incident_id}/dry-run",
    response_model=DryRunResponse,
    status_code=status.HTTP_200_OK,
)
async def dry_run_patch(incident_id: UUID) -> DryRunResponse:
    """Preview the latest approved remediation and issue an approval token."""
    return await patch_executor.dry_run_remediation(incident_id)
