"""Shared literal types and JSON value aliases used by Pydantic contracts."""

from __future__ import annotations

from typing import Literal

__all__ = [
    "ActionType",
    "IncidentStatus",
    "JsonScalar",
    "JsonValue",
    "LogLevel",
    "OrderPriority",
    "OrderStatus",
    "Severity",
]

type ActionType = Literal[
    "RELEASE_STALE_LOCK_AND_REQUEUE",
    "RECONCILE_ALLOCATED_INVENTORY",
    "PATCH_AND_REPLAY_DLQ",
    "REROUTE_ORDER_WAREHOUSE",
    "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
    "MANUAL_ESCALATION_ONLY",
]
type Severity = Literal["P1", "P2", "P3"]
type IncidentStatus = Literal["OPEN", "TRIAGING", "PATCH_READY", "RESOLVED"]
type OrderPriority = Literal["EXPEDITED", "HIGH", "STANDARD"]
type OrderStatus = Literal[
    "CREATED",
    "ALLOCATING",
    "ALLOCATED",
    "BACKORDERED",
    "SHIPPED",
    "FAILED",
    "CANCELLED",
]
type LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
