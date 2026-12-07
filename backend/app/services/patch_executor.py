"""Transactional ``SAVEPOINT`` dry-run engine for proposed remediation patches.

The engine loads the latest ``APPROVED_FOR_DRYRUN`` triage run, executes the
typed remediation handler on the write engine inside a nested savepoint, captures
the handler's before/after row snapshots, and then rolls back both the savepoint
and the outer transaction. Nothing a dry-run touches can be committed, even when
a handler raises midway through the patch.

After the rollback the engine signs an HMAC-SHA256 ``approval_token`` bound to
``(incident_id, triage_run_id, action_type, sha256(target_ids + parameters),
exp)`` so ``/apply-patch`` can prove the operator approved exactly this patch.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import app_session_factory
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.models import Incident, TriageRun
from app.safety.approval import sign_approval_token
from app.schemas.patch import DryRunResponse
from app.schemas.triage import TriagePlanOutput
from app.services.remediation_handlers import (
    HandlerContext,
    HandlerResult,
    RemediationHandler,
    get_remediation_handler,
)

__all__ = [
    "dry_run_remediation",
    "load_latest_approved_run",
]

logger = get_logger(__name__)


async def dry_run_remediation(
    incident_id: UUID,
    *,
    now: datetime | None = None,
) -> DryRunResponse:
    """Preview the latest approved remediation inside a rolled-back savepoint.

    Raises:
        NotFoundError: If the incident does not exist.
        ConflictError: If the incident is resolved, has no approved triage run,
            or the approved plan cannot be dry-run safely.
    """
    reference_now = _utc_now(now)

    async with app_session_factory() as session:
        await session.begin()
        try:
            incident = await session.get(Incident, incident_id)
            if incident is None:
                raise NotFoundError(
                    "Incident was not found.",
                    details={"incident_id": str(incident_id)},
                )
            if incident.status == "RESOLVED":
                raise ConflictError(
                    "Resolved incidents cannot be dry-run again.",
                    details={
                        "incident_id": str(incident_id),
                        "status": incident.status,
                    },
                )

            triage_run = await load_latest_approved_run(session, incident_id)
            if triage_run is None:
                raise ConflictError(
                    "No approved triage run exists for this incident.",
                    details={
                        "incident_id": str(incident_id),
                        "required_critic_status": "APPROVED_FOR_DRYRUN",
                    },
                )

            plan = _parse_plan(triage_run)
            remediation = plan.remediation
            if remediation.action_type == "MANUAL_ESCALATION_ONLY":
                raise ConflictError(
                    "The approved plan requires manual escalation and cannot be dry-run.",
                    details={"triage_run_id": str(triage_run.id)},
                )

            handler = get_remediation_handler(remediation.action_type)
            context = HandlerContext(
                incident=incident,
                triage_run_id=triage_run.id,
                remediation=remediation,
                diagnostic_results=triage_run.diagnostic_results,
                blast_radius=triage_run.blast_radius,
                dry_run=True,
                now=reference_now,
            )
            outcome = await _run_inside_savepoint(session, handler, context)

            issued_at = reference_now
            expires_at = datetime.fromtimestamp(
                int(issued_at.timestamp()) + settings.patch_approval_ttl_seconds,
                tz=UTC,
            )
            approval_token = sign_approval_token(
                incident_id=incident_id,
                triage_run_id=outcome.triage_run_id,
                action_type=remediation.action_type,
                target_ids=remediation.target_ids,
                parameters=remediation.parameters,
                ttl_seconds=settings.patch_approval_ttl_seconds,
                now=issued_at,
            )

            logger.info(
                "patch.dry_run.completed",
                incident_id=str(incident_id),
                triage_run_id=str(outcome.triage_run_id),
                action_type=remediation.action_type,
                target_count=len(remediation.target_ids),
                rows_affected=outcome.result.rows_affected,
                expires_at=expires_at.isoformat(),
            )

            return DryRunResponse(
                incident_id=incident_id,
                triage_run_id=outcome.triage_run_id,
                action_type=remediation.action_type,
                target_ids=list(remediation.target_ids),
                parameters=dict(remediation.parameters),
                before_snapshot=outcome.result.before_snapshot,
                after_snapshot=outcome.result.after_snapshot,
                rows_affected=outcome.result.rows_affected,
                sql_summary=outcome.result.sql_summary,
                approval_token=approval_token,
                expires_at=expires_at,
            )
        finally:
            # The outer transaction is never committed: every dry-run leaves zero
            # database changes behind, including when the handler raised.
            await session.rollback()


async def load_latest_approved_run(
    session: AsyncSession,
    incident_id: UUID,
) -> TriageRun | None:
    """Return the newest deterministic-approved triage run for an incident."""
    return (
        await session.execute(
            select(TriageRun)
            .where(
                TriageRun.incident_id == incident_id,
                TriageRun.critic_status == "APPROVED_FOR_DRYRUN",
            )
            .order_by(TriageRun.created_at.desc(), TriageRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


@dataclass(frozen=True, slots=True)
class _DryRunExecution:
    """Handler result plus the triage run id retained after the rollback."""

    triage_run_id: UUID
    result: HandlerResult


async def _run_inside_savepoint(
    session: AsyncSession,
    handler: RemediationHandler,
    context: HandlerContext,
) -> _DryRunExecution:
    """Execute a handler inside a savepoint and always roll the savepoint back."""
    savepoint = await session.begin_nested()
    try:
        result = await handler(session, context)
        return _DryRunExecution(triage_run_id=context.triage_run_id, result=result)
    finally:
        if savepoint.is_active:
            try:
                await savepoint.rollback()
            except Exception:
                # The outer transaction rollback below is the final safety net.
                logger.warning(
                    "patch.dry_run.savepoint_rollback_failed",
                    incident_id=str(context.incident.id),
                    action_type=context.remediation.action_type,
                )


def _parse_plan(triage_run: TriageRun) -> TriagePlanOutput:
    """Parse a persisted plan, converting corruption into a safe 409 response."""
    try:
        return TriagePlanOutput.model_validate(triage_run.triage_plan)
    except PydanticValidationError as exc:
        raise ConflictError(
            "The approved triage run contains an invalid remediation plan.",
            details={"triage_run_id": str(triage_run.id)},
        ) from exc


def _utc_now(now: datetime | None) -> datetime:
    """Return an aware UTC datetime, rejecting naive caller input."""
    reference = datetime.now(UTC) if now is None else now
    if reference.tzinfo is None or reference.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return reference.astimezone(UTC)
