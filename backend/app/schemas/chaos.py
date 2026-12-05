"""Pydantic contracts for the Chaos Lab trigger and reset endpoints."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "ChaosResetResponse",
    "ChaosScenarioId",
    "ChaosTriggerResponse",
    "ImplementedChaosScenarioId",
]

type ChaosScenarioId = Literal["INC-01", "INC-02", "INC-03", "INC-04", "INC-05"]
type ImplementedChaosScenarioId = Literal[
    "INC-01",
    "INC-02",
    "INC-03",
    "INC-04",
    "INC-05",
]


class ChaosTriggerResponse(BaseModel):
    """Result of one deterministic chaos injection."""

    model_config = ConfigDict(extra="forbid")

    scenario_id: ImplementedChaosScenarioId
    incident_id: UUID
    incident_key: str
    status: Literal["INJECTED"] = "INJECTED"
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)


class ChaosResetResponse(BaseModel):
    """Counts describing the sandbox reset."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["RESET"] = "RESET"
    restored_inventory_rows: int = Field(ge=0)
    removed_orders: int = Field(ge=0)
    cleared_dlq_rows: int = Field(ge=0)
    cleared_incident_logs: int = Field(ge=0)
    cleared_triage_runs: int = Field(ge=0)
