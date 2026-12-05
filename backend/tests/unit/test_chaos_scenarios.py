"""Pure unit tests for Chaos Lab scenario validation and response contracts."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.errors import NotFoundError
from app.schemas.chaos import ChaosResetResponse, ChaosTriggerResponse
from app.services.chaos_service import normalize_scenario_id

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("INC-01", "INC-01"),
        ("INC-02", "INC-02"),
        ("inc-03", "INC-03"),
        ("Inc-04", "INC-04"),
        ("  Inc-05  ", "INC-05"),
    ],
)
def test_normalize_scenario_id_accepts_supported_scenarios(raw: str, expected: str) -> None:
    assert normalize_scenario_id(raw) == expected


@pytest.mark.parametrize("raw", ["INC-99", "", "DROP TABLE orders"])
def test_normalize_scenario_id_rejects_unknown_scenarios(raw: str) -> None:
    with pytest.raises(NotFoundError) as exc_info:
        normalize_scenario_id(raw)

    error = exc_info.value
    assert error.status_code == 404
    assert error.error_code == "NOT_FOUND"
    assert error.details["supported_scenarios"] == [
        "INC-01",
        "INC-02",
        "INC-03",
        "INC-04",
        "INC-05",
    ]


def test_chaos_trigger_response_forbids_extra_fields() -> None:
    response = ChaosTriggerResponse(
        scenario_id="INC-02",
        incident_id=uuid4(),
        incident_key="SP-1002",
        summary="Negative ATP injected.",
        details={"available_to_promise": -3},
    )
    assert response.status == "INJECTED"

    with pytest.raises(ValidationError) as exc_info:
        ChaosTriggerResponse.model_validate(
            {
                **response.model_dump(),
                "unexpected": True,
            }
        )
    assert exc_info.value.errors()[0]["type"] == "extra_forbidden"


def test_chaos_reset_response_rejects_negative_counts_and_extra_fields() -> None:
    response = ChaosResetResponse(
        restored_inventory_rows=3,
        removed_orders=1,
        cleared_dlq_rows=3,
        cleared_incident_logs=3,
        cleared_triage_runs=0,
    )
    assert response.status == "RESET"

    with pytest.raises(ValidationError) as negative_error:
        ChaosResetResponse(
            restored_inventory_rows=-1,
            removed_orders=0,
            cleared_dlq_rows=0,
            cleared_incident_logs=0,
            cleared_triage_runs=0,
        )
    assert negative_error.value.errors()[0]["type"] == "greater_than_equal"

    with pytest.raises(ValidationError) as extra_error:
        ChaosResetResponse(
            restored_inventory_rows=0,
            removed_orders=0,
            cleared_dlq_rows=0,
            cleared_incident_logs=0,
            cleared_triage_runs=0,
            unexpected=True,
        )
    assert extra_error.value.errors()[0]["type"] == "extra_forbidden"
