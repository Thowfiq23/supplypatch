"""Pydantic contracts for the integration dead-letter queue."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.common import OrderPriority

__all__ = [
    "DlqRead",
    "DlqReplayRequest",
    "DlqStatus",
    "PartnerOrderItem",
    "PartnerOrderPayload",
]

type DlqStatus = Literal["FAILED", "REPLAYED", "DISCARDED"]


class PartnerOrderItem(BaseModel):
    """One line item in a partner EDI order payload."""

    model_config = ConfigDict(extra="forbid")

    sku_code: str = Field(min_length=1, max_length=32)
    quantity: int = Field(gt=0)


class PartnerOrderPayload(BaseModel):
    """Validated partner EDI payload accepted by an idempotent DLQ replay."""

    model_config = ConfigDict(extra="forbid")

    order_number: str = Field(min_length=1, max_length=40)
    external_order_ref: str = Field(min_length=1, max_length=80)
    customer_name: str = Field(min_length=1, max_length=120)
    ship_to_city: str = Field(min_length=1, max_length=80)
    priority: OrderPriority = "STANDARD"
    sla_due_at: datetime | None = None
    items: list[PartnerOrderItem] = Field(min_length=1)

    @field_validator("sla_due_at")
    @classmethod
    def _require_aware_sla(cls, value: datetime | None) -> datetime | None:
        """Reject naive datetimes and normalize every SLA to UTC."""
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("sla_due_at must be timezone-aware.")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _require_unique_skus(self) -> Self:
        """Reject duplicate SKU lines before touching the order pipeline."""
        sku_codes = [item.sku_code for item in self.items]
        if len(sku_codes) != len(set(sku_codes)):
            raise ValueError("items must not contain duplicate sku_code entries.")
        return self


class DlqReplayRequest(BaseModel):
    """Patched partner payload submitted to ``POST /dlq/{id}/replay``."""

    model_config = ConfigDict(extra="forbid")

    patched_payload: PartnerOrderPayload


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
