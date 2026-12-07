"""Incident lifecycle helpers and the dual-sink structured log emitter."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Incident, IncidentLog
from app.safety.redactor import redact_payload, redact_text
from app.schemas.common import LogLevel, Severity

__all__ = ["emit_incident_log", "open_scenario_incident"]

logger = get_logger(__name__)


async def open_scenario_incident(
    session: AsyncSession,
    *,
    scenario_code: str,
    title: str,
    description: str,
    severity: Severity,
    error_code: str,
    correlation_id: str,
    now: datetime,
    sla_minutes: int,
) -> Incident:
    """Lock and reopen a scenario incident, creating one when the seed is absent."""
    incident = (
        await session.execute(
            select(Incident)
            .where(Incident.scenario_code == scenario_code)
            .order_by(Incident.incident_key)
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()

    if incident is None:
        incident = Incident(
            incident_key=f"SP-{scenario_code.replace('-', '')}-{uuid4().hex[:6].upper()}",
            scenario_code=scenario_code,
            title=title,
            description=description,
            severity=severity,
            status="OPEN",
            correlation_id=correlation_id,
            error_code=error_code,
            sla_due_at=now + timedelta(minutes=sla_minutes),
            created_at=now,
        )
        session.add(incident)
    else:
        incident.status = "OPEN"
        incident.resolved_at = None
        incident.sla_due_at = now + timedelta(minutes=sla_minutes)

    await session.flush()
    return incident


async def emit_incident_log(
    session: AsyncSession,
    *,
    incident: Incident,
    correlation_id: str,
    service: str,
    level: LogLevel,
    event: str,
    message: str,
    context: Mapping[str, Any] | None = None,
    dedupe: bool = False,
) -> IncidentLog | None:
    """Redact, persist, and print one correlated incident log row.

    ``dedupe`` keeps deterministic injectors idempotent by skipping an existing
    ``(incident_id, correlation_id, event)`` tuple.
    """
    if dedupe:
        existing = (
            await session.execute(
                select(IncidentLog.id).where(
                    IncidentLog.incident_id == incident.id,
                    IncidentLog.correlation_id == correlation_id,
                    IncidentLog.event == event,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return None

    safe_message = redact_text(message)
    safe_context = cast(dict[str, Any], redact_payload(dict(context or {})))
    log = IncidentLog(
        incident_id=incident.id,
        correlation_id=correlation_id,
        service=service,
        level=level,
        event=event,
        message=safe_message,
        context_json=safe_context,
        created_at=datetime.now(UTC),
    )
    session.add(log)
    await session.flush()

    log_kwargs: dict[str, Any] = {
        "message": safe_message,
        "correlation_id": correlation_id,
        "service": service,
        "incident_id": str(incident.id),
        "context": safe_context,
    }
    if level == "DEBUG":
        logger.debug(event, **log_kwargs)
    elif level == "WARNING":
        logger.warning(event, **log_kwargs)
    elif level == "ERROR":
        logger.error(event, **log_kwargs)
    elif level == "CRITICAL":
        logger.critical(event, **log_kwargs)
    else:
        logger.info(event, **log_kwargs)
    return log
