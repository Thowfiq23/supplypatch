"""Human-approved patch execution and RCA Markdown export routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Response, status

from app.schemas.patch import ApplyPatchRequest, PatchApplyResponse
from app.services import patch_applier, rca_exporter

router = APIRouter(prefix="/incidents", tags=["patches"])


@router.post(
    "/{incident_id}/apply-patch",
    response_model=PatchApplyResponse,
    status_code=status.HTTP_200_OK,
)
async def apply_patch(
    incident_id: UUID,
    payload: ApplyPatchRequest,
) -> PatchApplyResponse:
    """Verify the approval token, commit the patch, audit it, and resolve."""
    return await patch_applier.apply_remediation(
        incident_id,
        approval_token=payload.approval_token,
        operator_note=payload.operator_note,
    )


@router.get("/{incident_id}/rca")
async def get_incident_rca(incident_id: UUID) -> Response:
    """Download the audit-ready Markdown RCA report for one incident."""
    report = await rca_exporter.export_rca(incident_id)
    return Response(
        content=report.markdown,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{report.filename}"',
            "X-RCA-Generated-At": report.generated_at.isoformat(),
        },
    )
