from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import settings
from app.core.database import app_engine, readonly_engine
from app.core.logging import get_logger

logger = get_logger(__name__)
router = APIRouter(tags=["health"])


async def _check_database(
    engine: AsyncEngine,
    *,
    expected_user: str,
    require_read_only: bool,
) -> dict[str, Any]:
    """Verify connectivity, database role, and transaction read-only mode."""
    started = time.perf_counter()
    try:
        async with engine.connect() as connection:
            row = (
                (
                    await connection.execute(
                        text(
                            "select current_user as user, "
                            "current_setting('default_transaction_read_only') as read_only"
                        )
                    )
                )
                .mappings()
                .one()
            )
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        user = str(row["user"])
        read_only = str(row["read_only"]) == "on"
        role_ok = user == expected_user
        mode_ok = read_only if require_read_only else not read_only
        status = "ok" if role_ok and mode_ok else "error"

        result: dict[str, Any] = {
            "status": status,
            "user": user,
            "read_only": read_only,
            "latency_ms": latency_ms,
        }
        if not role_ok:
            result["message"] = f"Expected database role {expected_user!r}."
        elif not mode_ok:
            result["message"] = (
                "Expected a read-only transaction session."
                if require_read_only
                else "Expected a read/write transaction session."
            )
        return result
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.warning(
            "health_database_check_failed",
            database=engine.url.host,
            error=type(exc).__name__,
            latency_ms=latency_ms,
        )
        return {
            "status": "error",
            "message": "Database connection failed.",
            "error": type(exc).__name__,
            "latency_ms": latency_ms,
        }


@router.get("/health")
async def health() -> JSONResponse:
    """Verify the API, both database engines, and LLM/embedding configuration."""
    database_app, database_readonly = await asyncio.gather(
        _check_database(
            app_engine,
            expected_user=settings.db_app_user,
            require_read_only=False,
        ),
        _check_database(
            readonly_engine,
            expected_user=settings.db_readonly_user,
            require_read_only=True,
        ),
    )

    primary_key_present = bool(settings.groq_api_key.strip())
    llm_ok = settings.llm_provider == "mock" or primary_key_present
    llm_check: dict[str, Any] = {
        "status": "ok" if llm_ok else "error",
        "provider": settings.llm_provider,
        "model": settings.groq_model if settings.llm_provider == "groq" else None,
        "has_primary_key": primary_key_present,
        "has_fallback_key": bool(settings.groq_fallback_api_key.strip()),
    }
    if not llm_ok:
        llm_check["message"] = "GROQ_API_KEY is required when LLM_PROVIDER=groq."

    embedding_ok = bool(settings.embedding_model.strip())
    embedding_check: dict[str, Any] = {
        "status": "ok" if embedding_ok else "error",
        "provider": settings.embedding_provider,
        "model": settings.embedding_model,
        "dimensions": settings.embedding_dimensions,
    }
    if not embedding_ok:
        embedding_check["message"] = "EMBEDDING_MODEL must not be empty."

    chaos_check: dict[str, Any] = {
        "status": "enabled" if settings.enable_chaos_lab else "disabled",
        "mounted": settings.enable_chaos_lab,
    }

    checks: dict[str, Any] = {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
        "timestamp": datetime.now(UTC).isoformat(),
        "checks": {
            "database_app": database_app,
            "database_readonly": database_readonly,
            "llm_provider": llm_check,
            "embedding_provider": embedding_check,
            "chaos_lab": chaos_check,
        },
    }

    required = (database_app, database_readonly, llm_check, embedding_check)
    overall = "ok" if all(check["status"] == "ok" for check in required) else "degraded"
    checks["status"] = overall

    if overall != "ok":
        logger.warning(
            "health_degraded",
            check_statuses={name: check["status"] for name, check in checks["checks"].items()},
        )

    return JSONResponse(
        status_code=200 if overall == "ok" else 503,
        content=checks,
    )
