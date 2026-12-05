"""API contracts for persisted five-node triage runs.

The database stores ``triage_runs`` as JSONB columns. These models validate
those payloads when a run is returned to the Control Tower, including the
ephemeral per-node execution trace produced by the LangGraph workflow.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import JsonValue
from app.schemas.runbook import RunbookSearchResult
from app.schemas.triage import BlastRadius, TriagePlanOutput

__all__ = [
    "CriticStatus",
    "TriageNodeTrace",
    "TriageRunRead",
]

type CriticStatus = Literal["APPROVED_FOR_DRYRUN", "BLOCKED_UNSAFE"]


class TriageNodeTrace(BaseModel):
    """One completed node in the five-node triage execution trace."""

    model_config = ConfigDict(extra="forbid")

    node: str = Field(min_length=1)
    status: Literal["completed", "failed"] = "completed"
    duration_ms: int = Field(ge=0)


class TriageRunRead(BaseModel):
    """Persisted triage run returned by ``POST /incidents/{id}/triage``."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    incident_id: UUID
    llm_provider: Literal["groq", "mock"]
    llm_model: str = Field(min_length=1)
    diagnostic_results: dict[str, JsonValue]
    blast_radius: BlastRadius
    retrieved_runbooks: list[RunbookSearchResult] = Field(default_factory=list)
    triage_plan: TriagePlanOutput
    critic_status: CriticStatus
    critic_notes: str
    duration_ms: int = Field(ge=0)
    created_at: datetime
    trace: list[TriageNodeTrace] = Field(default_factory=list)
