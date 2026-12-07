"""Offline tests for the mock LLM client, retry wrapper, and safe fallbacks."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest
from groq.types.chat import ChatCompletionMessageParam
from pydantic import ValidationError

from app.copilot.llm_client import (
    GroqLLMClient,
    MockLLMClient,
    PydanticRetryWrapper,
    build_llm_client,
)
from app.schemas.triage import (
    TriagePlanOutput,
    TriagePlanRequest,
    TriageRunbookContext,
)

pytestmark = pytest.mark.unit

SCENARIOS: tuple[tuple[str, str, str, str], ...] = (
    ("INC-01", "DB_LOCK_TIMEOUT", "SOP-LOCK-001", "RELEASE_STALE_LOCK_AND_REQUEUE"),
    ("INC-02", "ATP_INVARIANT_BREACH", "SOP-INV-002", "RECONCILE_ALLOCATED_INVENTORY"),
    ("INC-03", "EDI_SCHEMA_VALIDATION_FAILED", "SOP-EDI-003", "PATCH_AND_REPLAY_DLQ"),
    ("INC-04", "QUERY_TIMEOUT_EXCEEDED", "SOP-PERF-004", "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE"),
    ("INC-05", "STOCKOUT_ALLOCATION_FAILED", "SOP-SLA-005", "REROUTE_ORDER_WAREHOUSE"),
)


def _runbook(code: str) -> TriageRunbookContext:
    return TriageRunbookContext(
        runbook_code=code,
        title=f"{code} title",
        content_markdown=f"# {code}\n\nOperational recovery steps.",
    )


def _request(
    *,
    scenario_code: str | None = "INC-01",
    error_code: str | None = "DB_LOCK_TIMEOUT",
    runbook_codes: Sequence[str] = ("SOP-LOCK-001",),
    target_ids: Sequence[str] = ("ORD-2026-1001",),
) -> TriagePlanRequest:
    return TriagePlanRequest(
        incident_key="SP-1001",
        scenario_code=scenario_code,
        error_code=error_code,
        target_ids=list(target_ids),
        evidence={
            "blocking_pid": 1234,
            "warehouse_code": "WH-CHN-01",
            "customer_name": "Alice",
        },
        runbooks=[_runbook(code) for code in runbook_codes],
    )


def _valid_plan() -> dict[str, Any]:
    return {
        "root_cause": "Inventory allocation drift caused negative ATP.",
        "contributing_factors": ["Cancellation race"],
        "cited_runbook_codes": ["SOP-INV-002"],
        "confidence_score": 0.91,
        "remediation": {
            "action_type": "RECONCILE_ALLOCATED_INVENTORY",
            "target_ids": ["inv-1"],
            "parameters": {"warehouse_code": "WH-CHN-01"},
            "explanation": "Recompute allocated quantity from active order items.",
            "rollback_strategy": "Restore the previous allocated quantity from the audit snapshot.",
        },
        "customer_rca_markdown": "# RCA\n\nRoot cause and remediation details.",
    }


@pytest.mark.parametrize(("scenario", "error_code", "runbook", "action"), SCENARIOS)
async def test_mock_client_returns_deterministic_plan_for_each_scenario(
    scenario: str,
    error_code: str,
    runbook: str,
    action: str,
) -> None:
    client = MockLLMClient()
    request = _request(
        scenario_code=scenario,
        error_code=error_code,
        runbook_codes=[runbook],
    )

    first = await client.synthesize_triage_plan(request)
    second = await client.synthesize_triage_plan(request)

    assert first.provider == "mock"
    assert first.model == "mock-triage-plan-v1"
    assert first.attempts == 1
    assert first.used_fallback_plan is False
    assert first.plan.remediation.action_type == action
    assert first.plan.cited_runbook_codes == [runbook]
    assert first.plan.remediation.target_ids == ["ORD-2026-1001"]
    assert first.plan.confidence_score == pytest.approx(0.92)
    assert first.model_dump() == second.model_dump()


async def test_mock_client_matches_error_code_when_scenario_is_missing() -> None:
    client = MockLLMClient()
    result = await client.synthesize_triage_plan(
        _request(
            scenario_code=None,
            error_code="atp_invariant_breach",
            runbook_codes=["SOP-INV-002"],
        )
    )

    assert result.plan.remediation.action_type == "RECONCILE_ALLOCATED_INVENTORY"
    assert result.plan.cited_runbook_codes == ["SOP-INV-002"]
    assert result.used_fallback_plan is False


async def test_mock_client_cites_only_a_retrieved_runbook() -> None:
    client = MockLLMClient()
    result = await client.synthesize_triage_plan(
        _request(scenario_code="INC-01", runbook_codes=["SOP-SLA-005"])
    )

    assert result.plan.remediation.action_type == "RELEASE_STALE_LOCK_AND_REQUEUE"
    assert result.plan.cited_runbook_codes == ["SOP-SLA-005"]


async def test_mock_client_uses_incident_key_when_no_target_ids_exist() -> None:
    client = MockLLMClient()
    result = await client.synthesize_triage_plan(_request(target_ids=[]))

    assert result.plan.remediation.target_ids == ["SP-1001"]


async def test_mock_client_unknown_scenario_returns_safe_fallback() -> None:
    client = MockLLMClient()
    result = await client.synthesize_triage_plan(
        _request(scenario_code="INC-99", error_code="UNKNOWN_FAILURE")
    )

    assert result.attempts == 0
    assert result.used_fallback_plan is True
    assert result.fallback_reason == "unsupported_scenario"
    assert result.plan.remediation.action_type == "MANUAL_ESCALATION_ONLY"
    assert result.plan.confidence_score == 0.0
    assert result.plan.cited_runbook_codes == ["SOP-LOCK-001"]


async def test_mock_client_aclose_is_a_noop() -> None:
    await MockLLMClient().aclose()


def test_build_llm_client_selects_mock_provider() -> None:
    client = build_llm_client("mock")
    assert isinstance(client, MockLLMClient)
    assert client.provider_name == "mock"


def test_build_llm_client_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        build_llm_client("unknown-provider")  # type: ignore[arg-type]


async def test_groq_client_without_keys_returns_configuration_fallback() -> None:
    client = GroqLLMClient(primary_api_key="", fallback_api_key="")
    result = await client.synthesize_triage_plan(_request())

    assert result.provider == "groq"
    assert result.attempts == 0
    assert result.used_fallback_plan is True
    assert result.fallback_reason == "configuration_error"
    assert result.plan.remediation.action_type == "MANUAL_ESCALATION_ONLY"
    assert result.plan.confidence_score == 0.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"model": "  "},
        {"temperature": -0.1},
        {"temperature": 2.1},
        {"timeout_seconds": 0},
        {"transport_max_retries": -1},
    ],
)
def test_groq_client_rejects_invalid_construction(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        GroqLLMClient(primary_api_key="gsk_test", **kwargs)  # type: ignore[arg-type]


async def test_pydantic_retry_wrapper_retries_once_with_error_feedback() -> None:
    wrapper = PydanticRetryWrapper()
    responses = iter(
        [
            json.dumps({"root_cause": "too short"}),
            json.dumps(_valid_plan()),
        ]
    )
    captured: list[list[ChatCompletionMessageParam]] = []

    async def request(messages: Sequence[ChatCompletionMessageParam]) -> str:
        captured.append(list(messages))
        return next(responses)

    initial: list[ChatCompletionMessageParam] = [
        {"role": "system", "content": "Return JSON."},
        {"role": "user", "content": "Plan the incident."},
    ]
    outcome = await wrapper.generate(
        request=request,
        messages=initial,
        model_type=TriagePlanOutput,
    )

    assert outcome.attempts == 2
    assert outcome.value is not None
    assert outcome.value.cited_runbook_codes == ["SOP-INV-002"]
    assert len(captured) == 2
    assert captured[1][-2]["role"] == "assistant"
    feedback = captured[1][-1]
    assert feedback["role"] == "user"
    assert isinstance(feedback["content"], str)
    assert "failed schema validation" in feedback["content"]
    assert "root_cause" in feedback["content"]


async def test_pydantic_retry_wrapper_degrades_after_one_failed_retry() -> None:
    wrapper = PydanticRetryWrapper()
    responses = iter(["not-json", "still-not-json"])
    calls = 0

    async def request(messages: Sequence[ChatCompletionMessageParam]) -> str:
        nonlocal calls
        calls += 1
        return next(responses)

    outcome = await wrapper.generate(
        request=request,
        messages=[{"role": "user", "content": "Plan the incident."}],
        model_type=TriagePlanOutput,
    )

    assert calls == 2
    assert outcome.attempts == 2
    assert outcome.value is None
    assert isinstance(outcome.last_error, ValidationError)


async def test_pydantic_retry_wrapper_can_disable_retries() -> None:
    wrapper = PydanticRetryWrapper(max_retries=0)
    calls = 0

    async def request(messages: Sequence[ChatCompletionMessageParam]) -> str:
        nonlocal calls
        calls += 1
        return "not-json"

    outcome = await wrapper.generate(
        request=request,
        messages=[{"role": "user", "content": "Plan the incident."}],
        model_type=TriagePlanOutput,
    )

    assert calls == 1
    assert outcome.attempts == 1
    assert outcome.value is None
