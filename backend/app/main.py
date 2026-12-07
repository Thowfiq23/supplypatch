from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.v1.audit import router as audit_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.dlq import router as dlq_router
from app.api.v1.dry_run import router as dry_run_router
from app.api.v1.health import router as health_router
from app.api.v1.incidents import router as incidents_router
from app.api.v1.integrations import router as integrations_router
from app.api.v1.patches import router as patches_router
from app.api.v1.runbooks import router as runbooks_router
from app.api.v1.triage import router as triage_router
from app.api.v1.wms import router as wms_router
from app.core.config import settings
from app.core.database import dispose_engines
from app.core.errors import (
    AppError,
    app_error_handler,
    http_exception_handler,
    request_validation_exception_handler,
    unhandled_exception_handler,
)
from app.core.logging import (
    bind_correlation,
    clear_correlation,
    configure_logging,
    get_logger,
)

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan: log startup and dispose database pools on shutdown."""
    logger.info(
        "app_startup",
        app_env=settings.app_env,
        chaos_lab_enabled=settings.enable_chaos_lab,
    )
    try:
        yield
    finally:
        await dispose_engines()
        logger.info("app_shutdown")


def create_app() -> FastAPI:
    """FastAPI application factory.

    Wires structured JSON logging, CORS, standardized error envelopes, and
    routers. The /api/v1/chaos router is mounted ONLY when
    settings.enable_chaos_lab is True.
    """
    configure_logging(
        log_level=settings.log_level,
        log_format=settings.log_format,
        service_name=settings.app_name,
    )

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # --- Correlation ID middleware (binds correlation_id to request context) ---
    @app.middleware("http")
    async def correlation_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        correlation_id = request.headers.get("x-correlation-id") or f"req_{uuid.uuid4().hex}"
        request.state.correlation_id = correlation_id
        bind_correlation(correlation_id)
        try:
            response = await call_next(request)
            response.headers["x-correlation-id"] = correlation_id
            return response
        finally:
            clear_correlation()

    # --- CORS ---
    origins = [origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # --- Exception handlers (standardized JSON error envelope) ---
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(
        RequestValidationError,
        request_validation_exception_handler,
    )
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)

    # --- Routers ---
    app.include_router(health_router, prefix="/api/v1")
    app.include_router(incidents_router, prefix="/api/v1")
    app.include_router(dry_run_router, prefix="/api/v1")
    app.include_router(patches_router, prefix="/api/v1")
    app.include_router(triage_router, prefix="/api/v1")
    app.include_router(dashboard_router, prefix="/api/v1")
    app.include_router(wms_router, prefix="/api/v1")
    app.include_router(integrations_router, prefix="/api/v1")
    app.include_router(dlq_router, prefix="/api/v1")
    app.include_router(runbooks_router, prefix="/api/v1")
    app.include_router(audit_router, prefix="/api/v1")

    # --- Chaos Lab: conditionally mounted ONLY when ENABLE_CHAOS_LAB=true ---
    if settings.enable_chaos_lab:
        from app.api.v1.chaos import router as chaos_router

        app.include_router(chaos_router, prefix="/api/v1")
        logger.info("chaos_lab_mounted", chaos_lab_enabled=True)

    @app.get("/", tags=["root"])
    async def root() -> dict[str, str]:
        return {"service": settings.app_name, "status": "running"}

    return app


app = create_app()
