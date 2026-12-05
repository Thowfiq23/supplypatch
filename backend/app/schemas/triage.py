"""Canonical schema-locked triage contracts from ``docs/ARCHITECTURE.md``."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.common import ActionType, JsonValue

__all__ = [
    "FALLBACK_RUNBOOK_CODE",
    "FALLBACK_TARGET_ID",
    "MAX_PROMPT_RUNBOOKS",
    "BlastRadius",
    "LLMFallbackReason",
    "LLMPlanResult",
    "ProposedRemediation",
    "TriagePlanOutput",
    "TriagePlanRequest",
    "TriageRunbookContext",
]

FALLBACK_RUNBOOK_CODE = "SOP-MANUAL-ESCALATION"
FALLBACK_TARGET_ID = "MANUAL-ESCALATION"
MAX_PROMPT_RUNBOOKS = 3

type LLMFallbackReason = Literal[
    "validation_error",
    "provider_error",
    "configuration_error",
    "unsupported_scenario",
]


class BlastRadius(BaseModel):
    """Typed blast-radius estimate produced by deterministic diagnostics."""

    model_config = ConfigDict(extra="forbid")

    affected_order_ids: list[str] = Field(default_factory=list)
    affected_warehouses: list[str] = Field(default_factory=list)
    affected_skus: list[str] = Field(default_factory=list)
    impacted_units: int = Field(default=0, ge=0)
    sla_breach_imminent: bool = False


class ProposedRemediation(BaseModel):
    """A typed remediation action; never raw write SQL."""

    model_config = ConfigDict(extra="forbid")

    action_type: ActionType
    target_ids: list[str] = Field(min_length=1)
    parameters: dict[str, str | int | float | bool] = Field(default_factory=dict)
    explanation: str = Field(min_length=10)
    rollback_strategy: str = Field(min_length=10)


class TriagePlanOutput(BaseModel):
    """Strict JSON contract returned by the triage LLM and validated before use."""

    model_config = ConfigDict(extra="forbid")

    root_cause: str = Field(min_length=15)
    contributing_factors: list[str] = Field(default_factory=list)
    cited_runbook_codes: list[str] = Field(min_length=1)
    confidence_score: float = Field(ge=0.0, le=1.0)
    remediation: ProposedRemediation
    customer_rca_markdown: str = Field(min_length=30)

    @classmethod
    def manual_escalation(
        cls,
        *,
        incident_key: str,
        reason: str = "Automated triage could not produce a schema-valid plan.",
        cited_runbook_codes: Sequence[str] = (),
    ) -> Self:
        """Build the safe ``MANUAL_ESCALATION_ONLY`` plan used on LLM failure."""
        normalized_reason = reason.strip() or (
            "Automated triage could not produce a schema-valid plan."
        )
        normalized_codes: list[str] = []
        for code in cited_runbook_codes:
            normalized = code.strip()
            if normalized and normalized not in normalized_codes:
                normalized_codes.append(normalized)
        if not normalized_codes:
            normalized_codes = [FALLBACK_RUNBOOK_CODE]

        normalized_incident = incident_key.strip() or FALLBACK_TARGET_ID
        return cls(
            root_cause=f"Manual escalation required: {normalized_reason}",
            contributing_factors=[normalized_reason],
            cited_runbook_codes=normalized_codes,
            confidence_score=0.0,
            remediation=ProposedRemediation(
                action_type="MANUAL_ESCALATION_ONLY",
                target_ids=[normalized_incident],
                parameters={"manual_escalation": True},
                explanation=(
                    "Automated triage could not produce a validated remediation plan; "
                    "a human operator must review the incident."
                ),
                rollback_strategy=(
                    "No automated changes were applied, so no rollback is required."
                ),
            ),
            customer_rca_markdown=(
                "# Manual Escalation Required\n\n"
                f"{normalized_reason}\n\n"
                f"No automated remediation was applied to incident {normalized_incident}. "
                "A human operator must review the evidence and confirm the recovery steps."
            ),
        )


class TriageRunbookContext(BaseModel):
    """The bounded SOP excerpt supplied to the schema-locked LLM prompt."""

    model_config = ConfigDict(extra="forbid")

    runbook_code: str = Field(min_length=1)
    title: str = Field(min_length=1)
    content_markdown: str = Field(min_length=1)


class TriagePlanRequest(BaseModel):
    """Deterministic incident context assembled before the LLM call."""

    model_config = ConfigDict(extra="forbid")

    incident_key: str = Field(min_length=1, max_length=64)
    scenario_code: str | None = Field(default=None, pattern=r"^INC-\d{2}$")
    error_code: str | None = Field(default=None, min_length=1, max_length=128)
    target_ids: list[str] = Field(default_factory=list)
    evidence: dict[str, JsonValue] = Field(default_factory=dict)
    runbooks: list[TriageRunbookContext] = Field(
        default_factory=list,
        max_length=MAX_PROMPT_RUNBOOKS,
    )


class LLMPlanResult(BaseModel):
    """Validated plan plus deterministic retry/fallback metadata."""

    model_config = ConfigDict(extra="forbid")

    plan: TriagePlanOutput
    provider: Literal["groq", "mock"]
    model: str = Field(min_length=1)
    attempts: int = Field(ge=0)
    used_fallback_plan: bool = False
    used_fallback_account: bool = False
    fallback_reason: LLMFallbackReason | None = None

    @model_validator(mode="after")
    def _validate_fallback_consistency(self) -> Self:
        if self.used_fallback_plan:
            if self.fallback_reason is None:
                raise ValueError("fallback_reason is required for a fallback plan")
            if self.plan.remediation.action_type != "MANUAL_ESCALATION_ONLY":
                raise ValueError("fallback plans must use MANUAL_ESCALATION_ONLY")
            if self.plan.confidence_score != 0.0:
                raise ValueError("fallback plans must have confidence_score 0.0")
        elif self.fallback_reason is not None:
            raise ValueError("fallback_reason is only valid for a fallback plan")
        return self
