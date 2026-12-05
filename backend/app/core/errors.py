from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger

logger = get_logger(__name__)

_HTTP_ERROR_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    500: "INTERNAL_SERVER_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
}


class AppError(Exception):
    """Base application error producing a standardized JSON error envelope."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "APP_ERROR",
        details: dict[str, Any] | None = None,
        status_code: int = 500,
    ) -> None:
        self.message = message
        self.error_code = error_code
        self.details = details or {}
        self.status_code = status_code
        super().__init__(message)


class DatabaseError(AppError):
    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="DATABASE_ERROR",
            details=details,
            status_code=500,
        )


class ValidationError(AppError):
    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="VALIDATION_ERROR",
            details=details,
            status_code=422,
        )


class NotFoundError(AppError):
    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="NOT_FOUND",
            details=details,
            status_code=404,
        )


class ConflictError(AppError):
    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="CONFLICT",
            details=details,
            status_code=409,
        )


class UnauthorizedError(AppError):
    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="UNAUTHORIZED",
            details=details,
            status_code=401,
        )


class ForbiddenError(AppError):
    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="FORBIDDEN",
            details=details,
            status_code=403,
        )


class SqlGuardViolationError(AppError):
    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="SQL_GUARD_VIOLATION",
            details=details,
            status_code=400,
        )


class LLMError(AppError):
    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="LLM_ERROR",
            details=details,
            status_code=502,
        )


class ChaosLabDisabledError(AppError):
    def __init__(self) -> None:
        super().__init__(
            "Chaos Lab is not enabled. Set ENABLE_CHAOS_LAB=true to mount /api/v1/chaos/* routes.",
            error_code="CHAOS_LAB_DISABLED",
            status_code=404,
        )


def _correlation_id(request: Request) -> str | None:
    """Read the request correlation ID, preferring the middleware-bound value."""
    state_value = getattr(request.state, "correlation_id", None)
    if isinstance(state_value, str) and state_value:
        return state_value
    header_value = request.headers.get("x-correlation-id")
    return header_value or None


def _error_envelope(
    *,
    error_code: str,
    message: str,
    details: dict[str, Any] | None = None,
    correlation_id: str | None = None,
    status_code: int = 500,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        headers=headers,
        content={
            "error_code": error_code,
            "message": message,
            "details": details or {},
            "correlation_id": correlation_id,
        },
    )


def _log_exception(
    event: str,
    request: Request,
    exc: Exception,
    **fields: Any,
) -> None:
    """Log an exception without leaking credentials or request bodies."""
    logger.error(
        event,
        path=request.url.path,
        method=request.method,
        exc_info=(type(exc), exc, exc.__traceback__),
        **fields,
    )


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle AppError subclasses with the standardized JSON envelope."""
    if not isinstance(exc, AppError):
        _log_exception("unexpected_error", request, exc)
        return _error_envelope(
            error_code="INTERNAL_SERVER_ERROR",
            message="An unexpected error occurred.",
            details={},
            correlation_id=_correlation_id(request),
            status_code=500,
        )

    if exc.status_code >= 500:
        _log_exception(
            "app_error",
            request,
            exc,
            error_code=exc.error_code,
            status_code=exc.status_code,
        )

    return _error_envelope(
        error_code=exc.error_code,
        message=exc.message,
        details=exc.details,
        correlation_id=_correlation_id(request),
        status_code=exc.status_code,
    )


async def request_validation_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Convert FastAPI/Pydantic request validation errors to the JSON envelope."""
    if not isinstance(exc, RequestValidationError):
        return await unhandled_exception_handler(request, exc)

    details = {
        "errors": [
            {
                "loc": list(error.get("loc", ())),
                "msg": error.get("msg", "Invalid value."),
                "type": error.get("type", "value_error"),
            }
            for error in exc.errors()
        ]
    }
    return _error_envelope(
        error_code="VALIDATION_ERROR",
        message="Request validation failed.",
        details=details,
        correlation_id=_correlation_id(request),
        status_code=422,
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Convert Starlette HTTP exceptions (404, 405, ...) to the JSON envelope."""
    if not isinstance(exc, StarletteHTTPException):
        return await unhandled_exception_handler(request, exc)

    status_code = exc.status_code
    if status_code >= 500:
        _log_exception("http_error", request, exc, status_code=status_code)

    return _error_envelope(
        error_code=_HTTP_ERROR_CODES.get(status_code, f"HTTP_{status_code}"),
        message=exc.detail if isinstance(exc.detail, str) else "HTTP error.",
        details={},
        correlation_id=_correlation_id(request),
        status_code=status_code,
        headers=exc.headers,
    )


async def unhandled_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Global fallback handler for any unhandled exception."""
    _log_exception("unhandled_exception", request, exc)
    return _error_envelope(
        error_code="INTERNAL_SERVER_ERROR",
        message="An unexpected error occurred.",
        details={},
        correlation_id=_correlation_id(request),
        status_code=500,
    )
