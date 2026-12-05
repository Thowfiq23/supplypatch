"""Layer 1 execution helper: run validated diagnostics on ``readonly_engine``.

Every query is validated by :func:`app.safety.sql_guard.validate_select` before
a session is opened. Sessions always come from ``readonly_session_factory``,
which is bound to the ``supplypatch_readonly`` role and its 3000 ms statement
timeout. Results are converted to JSON-serializable values for API responses.
"""

from __future__ import annotations

import base64
import time
from collections.abc import Mapping
from datetime import date, datetime
from datetime import time as datetime_time
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.database import readonly_session_factory
from app.core.logging import get_logger
from app.safety.redactor import redact_text
from app.safety.sql_guard import MAX_DIAGNOSTIC_LIMIT, validate_select
from app.schemas.common import JsonValue
from app.schemas.sql import ReadOnlyQueryRequest, ReadOnlyQueryResult

__all__ = [
    "ReadOnlyQueryError",
    "execute_readonly_query",
    "execute_readonly_request",
]

logger = get_logger(__name__)


class ReadOnlyQueryError(RuntimeError):
    """Raised when a validated read-only query fails during execution."""


async def execute_readonly_query(
    sql: str,
    parameters: Mapping[str, object] | None = None,
    *,
    max_rows: int = MAX_DIAGNOSTIC_LIMIT,
) -> ReadOnlyQueryResult:
    """Validate and execute one diagnostic query on the read-only engine."""
    safe_sql = validate_select(sql, max_limit=max_rows)
    started = time.perf_counter()

    try:
        async with readonly_session_factory() as session:
            result = await session.execute(text(safe_sql), dict(parameters or {}))
            rows = result.mappings().all()
            result_keys = result.keys()
            columns = [str(column) for column in result_keys]
    except SQLAlchemyError as exc:
        logger.warning(
            "readonly_query_failed",
            error=type(exc).__name__,
            sql_preview=redact_text(safe_sql[:200]),
        )
        raise ReadOnlyQueryError("Read-only diagnostic query failed.") from exc

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    serialized_rows = [
        {str(key): _serialize_value(value) for key, value in row.items()} for row in rows
    ]
    return ReadOnlyQueryResult(
        columns=columns,
        rows=serialized_rows,
        row_count=len(serialized_rows),
        duration_ms=duration_ms,
        truncated=len(serialized_rows) > max_rows,
    )


async def execute_readonly_request(request: ReadOnlyQueryRequest) -> ReadOnlyQueryResult:
    """Execute a validated :class:`ReadOnlyQueryRequest`."""
    return await execute_readonly_query(
        request.sql,
        request.parameters,
        max_rows=request.max_rows,
    )


def _serialize_value(value: object) -> JsonValue:
    """Convert database scalar/container values to JSON-compatible values."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date, datetime_time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, Mapping):
        return {str(key): _serialize_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_serialize_value(item) for item in value]
    return str(value)
