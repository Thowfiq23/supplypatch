"""Pydantic contracts for SOP runbook browsing and hybrid search."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

__all__ = [
    "RunbookRead",
    "RunbookSearchResult",
]


class RunbookRead(BaseModel):
    """One SOP runbook row exposed to the Runbooks explorer."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    runbook_code: str
    title: str
    category: str
    error_codes: list[str]
    content_markdown: str
    updated_at: datetime


class RunbookSearchResult(BaseModel):
    """One ranked hybrid-search hit returned to the Control Tower."""

    model_config = ConfigDict(extra="forbid")

    runbook_code: str
    title: str
    score: float
    content_markdown: str
