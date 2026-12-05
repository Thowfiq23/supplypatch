"""Defense-in-depth safety primitives: SQL guard, redaction, and approvals."""

from __future__ import annotations

from app.safety.approval import (
    ApprovalTokenClaims,
    ApprovalTokenError,
    compute_payload_hash,
    sign_approval_token,
    verify_approval_token,
)
from app.safety.redactor import redact_payload, redact_text
from app.safety.sql_guard import (
    FORBIDDEN_PG_FUNCTIONS,
    MAX_DIAGNOSTIC_LIMIT,
    SqlGuardViolationError,
    validate_select,
)

__all__ = [
    "FORBIDDEN_PG_FUNCTIONS",
    "MAX_DIAGNOSTIC_LIMIT",
    "ApprovalTokenClaims",
    "ApprovalTokenError",
    "SqlGuardViolationError",
    "compute_payload_hash",
    "redact_payload",
    "redact_text",
    "sign_approval_token",
    "validate_select",
    "verify_approval_token",
]
