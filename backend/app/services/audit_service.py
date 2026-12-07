"""Read-only access to the immutable applied-patch audit trail."""

from __future__ import annotations

from typing import cast
from uuid import UUID

from sqlalchemy import select

from app.core.database import readonly_session_factory
from app.models import Incident, PatchAuditLog
from app.schemas.common import ActionType
from app.schemas.patch import PatchAuditRead

__all__ = [
    "list_audit_logs",
]

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 100


async def list_audit_logs(
    *,
    incident_id: UUID | None = None,
    limit: int = _DEFAULT_LIMIT,
) -> list[PatchAuditRead]:
    """Return applied patches newest-first with their incident key."""
    safe_limit = max(1, min(limit, _MAX_LIMIT))
    statement = (
        select(PatchAuditLog, Incident.incident_key)
        .join(Incident, Incident.id == PatchAuditLog.incident_id)
        .order_by(PatchAuditLog.applied_at.desc(), PatchAuditLog.id.desc())
        .limit(safe_limit)
    )
    if incident_id is not None:
        statement = statement.where(PatchAuditLog.incident_id == incident_id)

    async with readonly_session_factory() as session:
        rows = (await session.execute(statement)).all()

    return [
        PatchAuditRead(
            id=audit_log.id,
            incident_id=audit_log.incident_id,
            incident_key=incident_key,
            triage_run_id=audit_log.triage_run_id,
            action_type=cast(ActionType, audit_log.action_type),
            executed_sql_summary=audit_log.executed_sql_summary,
            before_snapshot=audit_log.before_snapshot,
            after_snapshot=audit_log.after_snapshot,
            rollback_strategy=audit_log.rollback_strategy,
            operator_note=audit_log.operator_note,
            applied_at=audit_log.applied_at,
        )
        for audit_log, incident_key in rows
    ]
