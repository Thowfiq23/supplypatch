"""Atomic human-approved patch application with an immutable audit trail.

The apply path is deliberately separate from the dry-run engine: a dry-run
always rolls back, while this module commits exactly one typed remediation
handler, writes one ``patch_audit_log`` row, and resolves the incident in the
same transaction. The HMAC approval token issued by ``/dry-run`` is verified
before any handler executes and is bound to the incident, the triage run, the
action type, and the SHA-256 of the remediation targets and parameters.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import app_session_factory
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.models import Incident, PatchAuditLog, TriageRun
from app.safety.approval import ApprovalTokenError, verify_approval_token
from app.schemas.patch import PatchApplyResponse
from app.schemas.triage import TriagePlanOutput
from app.services.remediation_handlers import (
    HandlerContext,
    get_remediation_handler,
)

__all__ = [
    "apply_remediation",
]

logger = get_logger(__name__)

_MAX_OPERATOR_NOTE_LENGTH = 2000


async def apply_remediation(
    incident_id: UUID,
    *,
    approval_token: str,
    operator_note: str = "",
    now: datetime | None = None,
) -> PatchApplyResponse:
    """Commit one approved remediation and resolve its incident atomically.

    Raises:
        NotFoundError: If the incident does not exist.
        ForbiddenError: If the approval token is tampered with, expired, or
            bound to a different incident, triage run, action, or payload.
        ConflictError: If the incident is already resolved, the referenced
            triage run is missing or not approved, or the plan is manual-only.
    """
    reference_now = _utc_now(now)
    note = _normalize_operator_note(operator_note)

    # Verify the signature, expiry, and incident binding before taking any row
    # lock. The payload hash can only be checked after loading the plan below.
    try:
        claims = verify_approval_token(
            approval_token,
            expected_incident_id=incident_id,
            now=reference_now,
        )
    except ApprovalTokenError as exc:
        raise _forbidden_token(exc) from exc

    async with app_session_factory() as session, session.begin():
        incident = (
            await session.execute(
                select(Incident).where(Incident.id == incident_id).with_for_update()
            )
        ).scalar_one_or_none()
        if incident is None:
            raise NotFoundError(
                "Incident was not found.",
                details={"incident_id": str(incident_id)},
            )
        if incident.status == "RESOLVED":
            raise ConflictError(
                "Resolved incidents cannot be patched again.",
                details={
                    "incident_id": str(incident_id),
                    "status": incident.status,
                },
            )

        triage_run = await _load_token_triage_run(session, incident_id, claims.triage_run_id)
        plan = _parse_plan(triage_run)
        remediation = plan.remediation
        if remediation.action_type == "MANUAL_ESCALATION_ONLY":
            raise ConflictError(
                "The approved plan requires manual escalation and cannot be applied.",
                details={"triage_run_id": str(triage_run.id)},
            )

        # Re-verify the full binding now that the persisted plan is known. This
        # catches a token minted for different target ids or parameters.
        try:
            verify_approval_token(
                approval_token,
                expected_incident_id=incident_id,
                expected_triage_run_id=triage_run.id,
                expected_action_type=remediation.action_type,
                expected_target_ids=remediation.target_ids,
                expected_parameters=remediation.parameters,
                now=reference_now,
            )
        except ApprovalTokenError as exc:
            raise _forbidden_token(exc) from exc

        handler = get_remediation_handler(remediation.action_type)
        context = HandlerContext(
            incident=incident,
            triage_run_id=triage_run.id,
            remediation=remediation,
            diagnostic_results=triage_run.diagnostic_results,
            blast_radius=triage_run.blast_radius,
            dry_run=False,
            now=reference_now,
        )
        result = await handler(session, context)

        audit_log = PatchAuditLog(
            incident_id=incident.id,
            triage_run_id=triage_run.id,
            action_type=remediation.action_type,
            executed_sql_summary=result.sql_summary,
            before_snapshot=result.before_snapshot,
            after_snapshot=result.after_snapshot,
            rollback_strategy=remediation.rollback_strategy,
            operator_note=note,
            applied_at=reference_now,
        )
        session.add(audit_log)
        await session.flush()

        incident.status = "RESOLVED"
        incident.resolved_at = reference_now
        await session.flush()

        logger.info(
            "patch.apply.committed",
            incident_id=str(incident.id),
            triage_run_id=str(triage_run.id),
            audit_id=str(audit_log.id),
            action_type=remediation.action_type,
            rows_affected=result.rows_affected,
            operator_note_present=bool(note),
        )

        return PatchApplyResponse(
            audit_id=audit_log.id,
            status="RESOLVED",
            after_snapshot=result.after_snapshot,
        )


async def _load_token_triage_run(
    session: AsyncSession,
    incident_id: UUID,
    triage_run_id: UUID,
) -> TriageRun:
    """Load the exact triage run named by a verified token."""
    triage_run = await session.get(TriageRun, triage_run_id)
    if triage_run is None or triage_run.incident_id != incident_id:
        raise ConflictError(
            "The approved triage run referenced by the token is no longer available.",
            details={
                "incident_id": str(incident_id),
                "triage_run_id": str(triage_run_id),
            },
        )
    if triage_run.critic_status != "APPROVED_FOR_DRYRUN":
        raise ConflictError(
            "The triage run referenced by the token was not approved for dry-run.",
            details={
                "triage_run_id": str(triage_run_id),
                "critic_status": triage_run.critic_status,
            },
        )
    return triage_run


def _parse_plan(triage_run: TriageRun) -> TriagePlanOutput:
    """Parse a persisted plan, converting corruption into a safe 409 response."""
    try:
        return TriagePlanOutput.model_validate(triage_run.triage_plan)
    except PydanticValidationError as exc:
        raise ConflictError(
            "The approved triage run contains an invalid remediation plan.",
            details={"triage_run_id": str(triage_run.id)},
        ) from exc


def _normalize_operator_note(operator_note: str) -> str:
    """Trim the operator note and enforce the API contract length."""
    note = operator_note.strip()
    if len(note) > _MAX_OPERATOR_NOTE_LENGTH:
        raise ValidationError(
            "operator_note exceeds the maximum length.",
            details={
                "field": "operator_note",
                "max_length": _MAX_OPERATOR_NOTE_LENGTH,
            },
        )
    return note


def _forbidden_token(exc: ApprovalTokenError) -> ForbiddenError:
    """Map every token verification failure to a 403 without leaking secrets."""
    return ForbiddenError(
        "Approval token verification failed.",
        details={"reason": str(exc)},
    )


def _utc_now(now: datetime | None) -> datetime:
    """Return an aware UTC datetime, rejecting naive caller input."""
    reference = datetime.now(UTC) if now is None else now
    if reference.tzinfo is None or reference.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return reference.astimezone(UTC)
