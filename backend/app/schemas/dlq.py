"""Pydantic contracts for the integration dead-letter queue."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

__all__ = [
    "DlqRead",
    "DlqStatus",
]

type DlqStatus = Literal["FAILED", "REPLAYED", "DISCARDED"]


class DlqRead(BaseModel):
    """One integration DLQ entry exposed to the Control Tower."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    source_system: str
    idempotency_key: str
    raw_payload: dict[str, Any]
    patched_payload: dict[str, Any] | None
    error_code: str
    validation_errors: list[dict[str, Any]]
    status: DlqStatus
    replayed_order_id: UUID | None
    created_at: datetime
    replayed_at: datetime | None
