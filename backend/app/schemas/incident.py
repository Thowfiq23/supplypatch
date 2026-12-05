"""Pydantic response contracts for support incidents and dashboard queries."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import IncidentStatus, LogLevel, Severity

__all__ = [
    "DashboardSummary",
    "IncidentDetail",
    "IncidentLogRead",
    "IncidentRead",
]


class IncidentRead(BaseModel):
    """Incident row with a computed SLA countdown."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    incident_key: str
    scenario_code: str | None
    title: str
    description: str
    severity: Severity
    status: IncidentStatus
    correlation_id: str
    error_code: str
    sla_due_at: datetime
    created_at: datetime
    resolved_at: datetime | None
    sla_remaining_seconds: int | None = None


class IncidentLogRead(BaseModel):
    """Structured log row correlated to an incident."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: int
    incident_id: UUID | None
    correlation_id: str
    service: str
    level: LogLevel
    event: str
    message: str
    context_json: dict[str, Any]
    created_at: datetime


class IncidentDetail(IncidentRead):
    """Incident detail with its correlated structured logs."""

    logs: list[IncidentLogRead] = Field(default_factory=list)


class DashboardSummary(BaseModel):
    """Control Tower KPI payload derived from indexed support tables."""

    model_config = ConfigDict(extra="forbid")

    generated_at: datetime
    open_p1: int = Field(ge=0)
    open_p2: int = Field(ge=0)
    open_p3: int = Field(ge=0)
    total_open: int = Field(ge=0)
    sla_breaching_soon: int = Field(ge=0)
    low_atp_skus: int = Field(ge=0)
    dlq_failed: int = Field(ge=0)
