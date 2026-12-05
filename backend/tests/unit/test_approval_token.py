from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest

from app.safety.approval import (
    ApprovalTokenError,
    compute_payload_hash,
    sign_approval_token,
    verify_approval_token,
)

_SECRET = "unit-test-approval-secret"
_INCIDENT_ID = UUID("11111111-1111-4111-8111-111111111111")
_TRIAGE_RUN_ID = UUID("22222222-2222-4222-8222-222222222222")
_TARGET_IDS = ("order-1", "order-2")
_PARAMETERS = {"warehouse_code": "WH-CHN-01"}
_ACTION = "RECONCILE_ALLOCATED_INVENTORY"


def _sign(**overrides: object) -> str:
    arguments: dict[str, object] = {
        "incident_id": _INCIDENT_ID,
        "triage_run_id": _TRIAGE_RUN_ID,
        "action_type": _ACTION,
        "target_ids": _TARGET_IDS,
        "parameters": _PARAMETERS,
        "secret": _SECRET,
    }
    arguments.update(overrides)
    signer = cast(Callable[..., str], sign_approval_token)
    return signer(**arguments)


@pytest.mark.unit
def test_round_trips_valid_token_and_claims() -> None:
    token = _sign()

    claims = verify_approval_token(
        token,
        secret=_SECRET,
        expected_incident_id=_INCIDENT_ID,
        expected_triage_run_id=_TRIAGE_RUN_ID,
        expected_action_type=_ACTION,
        expected_target_ids=_TARGET_IDS,
        expected_parameters=_PARAMETERS,
    )

    assert token.startswith("v1.")
    assert claims.incident_id == _INCIDENT_ID
    assert claims.triage_run_id == _TRIAGE_RUN_ID
    assert claims.action_type == _ACTION
    assert claims.payload_hash == compute_payload_hash(_TARGET_IDS, _PARAMETERS)
    assert claims.expires_at > datetime.now(UTC)


@pytest.mark.unit
def test_rejects_expired_token() -> None:
    token = _sign(
        ttl_seconds=1,
        now=datetime.now(UTC) - timedelta(seconds=10),
    )

    with pytest.raises(ApprovalTokenError, match="expired"):
        verify_approval_token(token, secret=_SECRET)


@pytest.mark.unit
def test_rejects_modified_incident_id() -> None:
    token = _sign()

    with pytest.raises(ApprovalTokenError, match="incident_id"):
        verify_approval_token(token, secret=_SECRET, expected_incident_id=uuid4())


@pytest.mark.unit
def test_rejects_modified_target_ids() -> None:
    token = _sign()

    with pytest.raises(ApprovalTokenError, match="payload"):
        verify_approval_token(
            token,
            secret=_SECRET,
            expected_target_ids=("order-3",),
            expected_parameters=_PARAMETERS,
        )


@pytest.mark.unit
def test_rejects_modified_parameters() -> None:
    token = _sign()

    with pytest.raises(ApprovalTokenError, match="payload"):
        verify_approval_token(
            token,
            secret=_SECRET,
            expected_target_ids=_TARGET_IDS,
            expected_parameters={"warehouse_code": "WH-BLR-01"},
        )


@pytest.mark.unit
def test_rejects_modified_action_type() -> None:
    token = _sign()

    with pytest.raises(ApprovalTokenError, match="action_type"):
        verify_approval_token(
            token,
            secret=_SECRET,
            expected_action_type="PATCH_AND_REPLAY_DLQ",
        )


@pytest.mark.unit
def test_rejects_wrong_secret() -> None:
    token = _sign()

    with pytest.raises(ApprovalTokenError, match="signature"):
        verify_approval_token(token, secret="wrong-secret")


@pytest.mark.unit
def test_rejects_malformed_base64() -> None:
    with pytest.raises(ApprovalTokenError, match="malformed"):
        verify_approval_token("v1.!!!!.!!!!", secret=_SECRET)


@pytest.mark.unit
def test_rejects_malformed_token_shape() -> None:
    with pytest.raises(ApprovalTokenError, match="malformed"):
        verify_approval_token("not-a-token", secret=_SECRET)


@pytest.mark.unit
def test_rejects_tampered_payload() -> None:
    token = _sign()
    version, payload_b64, signature_b64 = token.split(".")
    padded_payload = payload_b64 + ("=" * (-len(payload_b64) % 4))
    payload = json.loads(base64.urlsafe_b64decode(padded_payload))
    payload["incident_id"] = str(uuid4())
    tampered_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    tampered_payload = base64.urlsafe_b64encode(tampered_bytes).rstrip(b"=").decode("ascii")
    tampered_token = f"{version}.{tampered_payload}.{signature_b64}"

    with pytest.raises(ApprovalTokenError, match="signature"):
        verify_approval_token(tampered_token, secret=_SECRET)


@pytest.mark.unit
def test_requires_both_expected_payload_arguments() -> None:
    token = _sign()

    with pytest.raises(ApprovalTokenError, match="Both expected"):
        verify_approval_token(token, secret=_SECRET, expected_target_ids=_TARGET_IDS)


@pytest.mark.unit
def test_rejects_empty_target_ids_and_invalid_ttl() -> None:
    with pytest.raises(ApprovalTokenError, match="target_ids"):
        _sign(target_ids=())

    with pytest.raises(ApprovalTokenError, match="ttl_seconds"):
        _sign(ttl_seconds=0)

    with pytest.raises(ApprovalTokenError, match="ttl_seconds"):
        _sign(ttl_seconds=601)


@pytest.mark.unit
def test_rejects_naive_now() -> None:
    naive_now = datetime.fromisoformat("2026-01-01T00:00:00")

    with pytest.raises(ApprovalTokenError, match="timezone-aware"):
        _sign(now=naive_now)


@pytest.mark.unit
def test_payload_hash_is_order_independent() -> None:
    assert compute_payload_hash(("b", "a"), {"x": 1, "y": "z"}) == compute_payload_hash(
        ("a", "b"), {"y": "z", "x": 1}
    )
