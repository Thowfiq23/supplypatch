"""Pure unit tests for order state transitions and ATP helpers."""

from __future__ import annotations

from itertools import product

import pytest
from pydantic import ValidationError

from app.core.errors import ConflictError
from app.schemas.common import OrderStatus
from app.schemas.wms import OrderStatusUpdate
from app.services.order_state import (
    ALLOWED_TRANSITIONS,
    TERMINAL_ORDER_STATUSES,
    InvalidStateTransitionError,
    assert_transition_allowed,
    available_to_promise,
    is_low_stock,
)

pytestmark = pytest.mark.unit

_ALL_STATUSES: tuple[OrderStatus, ...] = (
    "CREATED",
    "ALLOCATING",
    "ALLOCATED",
    "BACKORDERED",
    "SHIPPED",
    "FAILED",
    "CANCELLED",
)
_ALLOWED_PAIRS = {
    (current, target)
    for current, target in product(_ALL_STATUSES, repeat=2)
    if target in ALLOWED_TRANSITIONS[current]
}


@pytest.mark.parametrize(("current", "target"), sorted(_ALLOWED_PAIRS))
def test_allowed_transitions_do_not_raise(current: OrderStatus, target: OrderStatus) -> None:
    assert_transition_allowed(current, target)


def test_transition_table_matches_the_documented_state_machine() -> None:
    assert {
        "CREATED": frozenset({"ALLOCATING", "CANCELLED"}),
        "ALLOCATING": frozenset({"ALLOCATED", "BACKORDERED", "FAILED", "CANCELLED"}),
        "BACKORDERED": frozenset({"ALLOCATING", "CANCELLED"}),
        "ALLOCATED": frozenset({"SHIPPED", "CANCELLED"}),
        "FAILED": frozenset({"ALLOCATING", "CANCELLED"}),
        "SHIPPED": frozenset(),
        "CANCELLED": frozenset(),
    } == ALLOWED_TRANSITIONS
    assert set(ALLOWED_TRANSITIONS) == set(_ALL_STATUSES)


@pytest.mark.parametrize(
    ("current", "target"),
    sorted(
        (current, target)
        for current, target in product(_ALL_STATUSES, repeat=2)
        if target not in ALLOWED_TRANSITIONS[current]
    ),
)
def test_forbidden_transitions_raise_conflict(current: OrderStatus, target: OrderStatus) -> None:
    with pytest.raises(InvalidStateTransitionError) as exc_info:
        assert_transition_allowed(current, target)

    error = exc_info.value
    assert isinstance(error, ConflictError)
    assert error.status_code == 409
    assert error.error_code == "CONFLICT"
    assert error.details == {"current_status": current, "target_status": target}
    assert current in error.message
    assert target in error.message


def test_terminal_states_have_no_outgoing_transitions() -> None:
    assert frozenset({"SHIPPED", "CANCELLED"}) == TERMINAL_ORDER_STATUSES
    for status in TERMINAL_ORDER_STATUSES:
        assert ALLOWED_TRANSITIONS[status] == frozenset()


@pytest.mark.parametrize(
    ("on_hand", "allocated", "expected"),
    [
        (100, 20, 80),
        (10, 10, 0),
        (0, 0, 0),
        (5, 0, 5),
    ],
)
def test_available_to_promise(on_hand: int, allocated: int, expected: int) -> None:
    assert available_to_promise(on_hand, allocated) == expected


def test_low_stock_uses_a_strict_reorder_point_boundary() -> None:
    assert is_low_stock(29, 30) is True
    assert is_low_stock(30, 30) is False
    assert is_low_stock(31, 30) is False


def test_order_status_update_contract_is_strict() -> None:
    update = OrderStatusUpdate(status="SHIPPED")
    assert update.status == "SHIPPED"

    with pytest.raises(ValidationError) as invalid_error:
        OrderStatusUpdate.model_validate({"status": "TELEPORTED"})
    assert invalid_error.value.errors()[0]["type"] == "literal_error"

    with pytest.raises(ValidationError) as extra_error:
        OrderStatusUpdate.model_validate({"status": "ALLOCATED", "force": True})
    assert extra_error.value.errors()[0]["type"] == "extra_forbidden"
