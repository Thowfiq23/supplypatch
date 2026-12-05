from __future__ import annotations

import contextvars
import logging
from typing import Any, cast

import structlog

# Context vars bound per-request for structured JSON logging.
correlation_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "correlation_id", default=None
)
incident_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "incident_id", default=None
)


def add_request_context(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """structlog processor injecting correlation_id / incident_id from contextvars."""
    correlation_id = correlation_id_var.get()
    if correlation_id is not None:
        event_dict.setdefault("correlation_id", correlation_id)
    incident_id = incident_id_var.get()
    if incident_id is not None:
        event_dict.setdefault("incident_id", incident_id)
    return event_dict


def _add_service_name(service_name: str) -> Any:
    """Build a processor that stamps every event with the service name."""

    def processor(
        logger: Any,
        method_name: str,
        event_dict: dict[str, Any],
    ) -> dict[str, Any]:
        event_dict.setdefault("service", service_name)
        return event_dict

    return processor


def configure_logging(
    log_level: str = "INFO",
    log_format: str = "json",
    service_name: str = "SupplyPatch",
) -> None:
    """Configure structlog with JSON output and request context binding."""
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        _add_service_name(service_name),
        add_request_context,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.add_log_level,
        structlog.processors.CallsiteParameterAdder(
            parameters=[
                structlog.processors.CallsiteParameter.FILENAME,
                structlog.processors.CallsiteParameter.LINENO,
            ]
        ),
    ]

    if log_format == "json":
        renderer: Any = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=True)

    level = getattr(logging, log_level.upper(), logging.INFO)

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structlog bound logger for the given name."""
    return cast(structlog.stdlib.BoundLogger, structlog.get_logger(name))


def bind_correlation(
    correlation_id: str,
    incident_id: str | None = None,
) -> None:
    """Bind correlation_id (and optionally incident_id) to the current async context."""
    correlation_id_var.set(correlation_id)
    if incident_id is not None:
        incident_id_var.set(incident_id)


def bind_incident(incident_id: str) -> None:
    """Bind an incident_id to the current async context."""
    incident_id_var.set(incident_id)


def clear_correlation() -> None:
    """Clear correlation context vars (call after a request completes)."""
    correlation_id_var.set(None)
    incident_id_var.set(None)
