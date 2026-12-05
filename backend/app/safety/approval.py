"""HMAC-SHA256 approval tokens for the human-approved patch workflow.

The token binds ``(incident_id, triage_run_id, action_type, payload_hash, exp)``
where ``payload_hash`` is the SHA-256 of canonical ``target_ids`` + ``parameters``.
Verification is constant-time and rejects expired, tampered, or wrong-secret
tokens before any database mutation is attempted.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.core.config import settings
from app.schemas.common import ActionType

__all__ = [
    "ApprovalTokenClaims",
    "ApprovalTokenError",
    "compute_payload_hash",
    "sign_approval_token",
    "verify_approval_token",
]

_APPROVAL_VERSION: Literal["v1"] = "v1"
_MAX_TTL_SECONDS = 600


class ApprovalTokenError(ValueError):
    """Raised when an approval token cannot be trusted."""


class ApprovalTokenClaims(BaseModel):
    """Signed claims embedded in an approval token."""

    model_config = ConfigDict(extra="forbid")

    version: Literal["v1"] = "v1"
    incident_id: UUID
    triage_run_id: UUID
    action_type: ActionType
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    iat: int = Field(ge=0)
    exp: int = Field(ge=0)

    @model_validator(mode="after")
    def _require_valid_window(self) -> Self:
        """Reject payloads whose expiry does not follow issuance."""
        if self.exp <= self.iat:
            raise ValueError("exp must be greater than iat")
        return self

    @property
    def expires_at(self) -> datetime:
        """Return the expiry as a timezone-aware UTC datetime."""
        return datetime.fromtimestamp(self.exp, tz=UTC)


def compute_payload_hash(
    target_ids: Sequence[str],
    parameters: Mapping[str, str | int | float | bool],
) -> str:
    """Hash canonical remediation targets and parameters for token binding."""
    canonical = json.dumps(
        {
            "target_ids": sorted(str(target_id) for target_id in target_ids),
            "parameters": {str(key): value for key, value in parameters.items()},
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sign_approval_token(
    *,
    incident_id: UUID | str,
    triage_run_id: UUID | str,
    action_type: ActionType,
    target_ids: Sequence[str],
    parameters: Mapping[str, str | int | float | bool] | None = None,
    ttl_seconds: int | None = None,
    secret: str | None = None,
    now: datetime | None = None,
) -> str:
    """Create a signed ``v1.<payload>.<signature>`` approval token."""
    if not target_ids:
        raise ApprovalTokenError("target_ids must not be empty.")
    effective_ttl = settings.patch_approval_ttl_seconds if ttl_seconds is None else ttl_seconds
    if not 1 <= effective_ttl <= _MAX_TTL_SECONDS:
        raise ApprovalTokenError(f"ttl_seconds must be between 1 and {_MAX_TTL_SECONDS} seconds.")

    issued_at = _utc_now(now)
    payload_hash = compute_payload_hash(target_ids, parameters or {})
    try:
        claims = ApprovalTokenClaims(
            incident_id=_coerce_uuid(incident_id, "incident_id"),
            triage_run_id=_coerce_uuid(triage_run_id, "triage_run_id"),
            action_type=action_type,
            payload_hash=payload_hash,
            iat=int(issued_at.timestamp()),
            exp=int((issued_at + timedelta(seconds=effective_ttl)).timestamp()),
        )
    except ValidationError as exc:
        raise ApprovalTokenError("Approval token claims are invalid.") from exc

    payload_bytes = claims.model_dump_json().encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    signature = hmac.new(
        _resolve_secret(secret).encode("utf-8"),
        f"{_APPROVAL_VERSION}.{payload_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{_APPROVAL_VERSION}.{payload_b64}.{_b64url_encode(signature)}"


def verify_approval_token(
    token: str,
    *,
    expected_incident_id: UUID | str | None = None,
    expected_triage_run_id: UUID | str | None = None,
    expected_action_type: ActionType | None = None,
    expected_target_ids: Sequence[str] | None = None,
    expected_parameters: Mapping[str, str | int | float | bool] | None = None,
    secret: str | None = None,
    now: datetime | None = None,
) -> ApprovalTokenClaims:
    """Verify a token's signature, expiry, and optional bound claims.

    Raises:
        ApprovalTokenError: If the token is malformed, tampered with, expired,
            or does not match the expected remediation.
    """
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != _APPROVAL_VERSION:
        raise ApprovalTokenError("Approval token is malformed.")

    version, payload_b64, signature_b64 = parts
    expected_signature = hmac.new(
        _resolve_secret(secret).encode("utf-8"),
        f"{version}.{payload_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    try:
        provided_signature = _b64url_decode(signature_b64)
    except (binascii.Error, ValueError) as exc:
        raise ApprovalTokenError("Approval token signature is malformed.") from exc
    if not hmac.compare_digest(expected_signature, provided_signature):
        raise ApprovalTokenError("Approval token signature is invalid.")

    try:
        payload_bytes = _b64url_decode(payload_b64)
        claims = ApprovalTokenClaims.model_validate_json(payload_bytes)
    except (binascii.Error, ValueError, ValidationError) as exc:
        raise ApprovalTokenError("Approval token payload is invalid.") from exc

    current = _utc_now(now)
    if claims.exp <= int(current.timestamp()):
        raise ApprovalTokenError("Approval token has expired.")

    if expected_incident_id is not None and claims.incident_id != _coerce_uuid(
        expected_incident_id, "expected_incident_id"
    ):
        raise ApprovalTokenError("Approval token incident_id does not match.")
    if expected_triage_run_id is not None and claims.triage_run_id != _coerce_uuid(
        expected_triage_run_id, "expected_triage_run_id"
    ):
        raise ApprovalTokenError("Approval token triage_run_id does not match.")
    if expected_action_type is not None and claims.action_type != expected_action_type:
        raise ApprovalTokenError("Approval token action_type does not match.")

    if expected_target_ids is not None or expected_parameters is not None:
        if expected_target_ids is None or expected_parameters is None:
            raise ApprovalTokenError(
                "Both expected_target_ids and expected_parameters are required "
                "for payload verification."
            )
        expected_hash = compute_payload_hash(expected_target_ids, expected_parameters)
        if not hmac.compare_digest(claims.payload_hash, expected_hash):
            raise ApprovalTokenError(
                "Approval token payload does not match the requested remediation."
            )

    return claims


def _resolve_secret(secret: str | None) -> str:
    """Return the supplied or configured approval secret."""
    value = settings.patch_approval_secret if secret is None else secret
    if not value:
        raise ApprovalTokenError("Approval secret is not configured.")
    return value


def _coerce_uuid(value: UUID | str, field_name: str) -> UUID:
    """Convert a UUID or string to UUID with a stable error message."""
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ApprovalTokenError(f"{field_name} must be a valid UUID.") from exc


def _utc_now(now: datetime | None) -> datetime:
    """Return an aware UTC datetime, rejecting naive caller input."""
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None or current.utcoffset() is None:
        raise ApprovalTokenError("now must be timezone-aware.")
    return current.astimezone(UTC)


def _b64url_encode(value: bytes) -> str:
    """Encode bytes as unpadded URL-safe base64."""
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    """Decode unpadded URL-safe base64 with strict character validation."""
    padding = "=" * (-len(value) % 4)
    return base64.b64decode(value + padding, altchars=b"-_", validate=True)
