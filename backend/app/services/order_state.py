"""Pure order state-machine and ATP helpers shared by WMS services and tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from app.core.errors import ConflictError
from app.schemas.common import OrderStatus

__all__ = [
    "ALLOWED_TRANSITIONS",
    "TERMINAL_ORDER_STATUSES",
    "InvalidStateTransitionError",
    "assert_transition_allowed",
    "available_to_promise",
    "is_low_stock",
]

ALLOWED_TRANSITIONS: Final[Mapping[OrderStatus, frozenset[OrderStatus]]] = {
    "CREATED": frozenset({"ALLOCATING", "CANCELLED"}),
    "ALLOCATING": frozenset({"ALLOCATED", "BACKORDERED", "FAILED", "CANCELLED"}),
    "BACKORDERED": frozenset({"ALLOCATING", "CANCELLED"}),
    "ALLOCATED": frozenset({"SHIPPED", "CANCELLED"}),
    "FAILED": frozenset({"ALLOCATING", "CANCELLED"}),
    "SHIPPED": frozenset(),
    "CANCELLED": frozenset(),
}

TERMINAL_ORDER_STATUSES: Final[frozenset[OrderStatus]] = frozenset({"SHIPPED", "CANCELLED"})


class InvalidStateTransitionError(ConflictError):
    """Raised when an order is asked to enter an illegal state."""

    def __init__(self, current_status: OrderStatus, target_status: OrderStatus) -> None:
        super().__init__(
            f"Invalid order state transition: {current_status} -> {target_status}.",
            details={
                "current_status": current_status,
                "target_status": target_status,
            },
        )


def assert_transition_allowed(current_status: OrderStatus, target_status: OrderStatus) -> None:
    """Raise :class:`InvalidStateTransitionError` unless the transition is legal."""
    if target_status not in ALLOWED_TRANSITIONS[current_status]:
        raise InvalidStateTransitionError(current_status, target_status)


def available_to_promise(on_hand_qty: int, allocated_qty: int) -> int:
    """Return ATP for one inventory position."""
    return on_hand_qty - allocated_qty


def is_low_stock(available: int, reorder_point: int) -> bool:
    """Return True when ATP has fallen below the reorder point."""
    return available < reorder_point
