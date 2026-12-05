"""Pydantic contracts for guarded read-only diagnostic query execution."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import JsonScalar, JsonValue

__all__ = [
    "ReadOnlyQueryRequest",
    "ReadOnlyQueryResult",
]


class ReadOnlyQueryRequest(BaseModel):
    """A diagnostic SQL request that must pass the AST guard before execution."""

    model_config = ConfigDict(extra="forbid")

    sql: str = Field(min_length=1, max_length=20_000)
    parameters: dict[str, JsonScalar] = Field(default_factory=dict)
    max_rows: int = Field(default=100, ge=1, le=100)


class ReadOnlyQueryResult(BaseModel):
    """JSON-serializable result of a read-only diagnostic query."""

    model_config = ConfigDict(extra="forbid")

    columns: list[str]
    rows: list[dict[str, JsonValue]]
    row_count: int = Field(ge=0)
    duration_ms: float = Field(ge=0)
    truncated: bool = False
