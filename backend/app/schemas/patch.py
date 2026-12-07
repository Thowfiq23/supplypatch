"""API-facing contracts for transactional dry-runs and approved patch apply."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import ActionType, JsonValue

__all__ = [
    "ApplyPatchRequest",
    "DryRunResponse",
    "PatchApplyResponse",
    "PatchAuditRead",
]


class ApplyPatchRequest(BaseModel):
    """Human confirmation payload for ``POST /incidents/{id}/apply-patch``."""

    model_config = ConfigDict(extra="forbid")

    approval_token: str = Field(min_length=1, max_length=4096)
    operator_note: str = Field(default="", max_length=2000)


class PatchApplyResponse(BaseModel):
    """Result of a committed, audited remediation patch."""

    model_config = ConfigDict(extra="forbid")

    audit_id: UUID
    status: Literal["RESOLVED"]
    after_snapshot: dict[str, JsonValue]


class PatchAuditRead(BaseModel):
    """Immutable audit row exposed by ``GET /api/v1/audit-logs``."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    incident_id: UUID
    incident_key: str
    triage_run_id: UUID | None
    action_type: ActionType
    executed_sql_summary: str
    before_snapshot: dict[str, JsonValue]
    after_snapshot: dict[str, JsonValue]
    rollback_strategy: str
    operator_note: str
    applied_at: datetime


class DryRunResponse(BaseModel):
    """Result of a rolled-back ``SAVEPOINT`` remediation preview.

    The response exposes the exact before/after row snapshots an operator must
    review before the HMAC ``approval_token`` can be used by ``/apply-patch``.
    """

    model_config = ConfigDict(extra="forbid")

    incident_id: UUID
    triage_run_id: UUID
    action_type: ActionType
    target_ids: list[str] = Field(min_length=1)
    parameters: dict[str, str | int | float | bool] = Field(default_factory=dict)
    before_snapshot: dict[str, JsonValue]
    after_snapshot: dict[str, JsonValue]
    rows_affected: int = Field(ge=0)
    sql_summary: str = Field(min_length=1)
    approval_token: str = Field(min_length=1)
    expires_at: datetime
