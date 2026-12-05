from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings

# Supabase's transaction-mode pooler (Supavisor) multiplexes server connections
# between transactions. Named prepared statements therefore cannot be reused
# safely; disable asyncpg's prepared-statement cache for port 6543.
_TRANSACTION_POOLER_PORT = 6543

# Prisma / node-postgres parameters that asyncpg does not understand.
_UNSUPPORTED_QUERY_PARAMS = (
    "pgbouncer",
    "connection_limit",
    "pool_timeout",
    "connect_timeout",
)


def _is_transaction_pooler(url: URL) -> bool:
    """Return True when the URL targets Supabase's transaction-mode pooler."""
    return url.port == _TRANSACTION_POOLER_PORT


def _normalize_asyncpg_url(raw_url: str) -> URL:
    """Normalize a PostgreSQL URL for SQLAlchemy's asyncpg dialect.

    - Accepts ``postgres://`` and ``postgresql://`` URLs.
    - Removes Prisma/node-postgres-only query parameters.
    - Translates libpq ``sslmode`` to asyncpg's ``ssl`` parameter.
    - Disables prepared-statement caching for transaction-mode pooling.
    """
    url = make_url(raw_url)
    if url.drivername in ("postgres", "postgresql"):
        url = url.set(drivername="postgresql+asyncpg")

    query = dict(url.query)
    for key in _UNSUPPORTED_QUERY_PARAMS:
        query.pop(key, None)

    sslmode = query.pop("sslmode", None)
    if sslmode is not None and "ssl" not in query:
        # asyncpg accepts "require"; "allow"/"prefer" are treated as require
        # because Supabase requires TLS on every public pooler connection.
        query["ssl"] = "require" if sslmode in ("allow", "prefer", "require") else sslmode

    if _is_transaction_pooler(url) and "prepared_statement_cache_size" not in query:
        query["prepared_statement_cache_size"] = "0"

    return url.set(query=query)


def _build_engine(
    database_url: str,
    *,
    pool_size: int,
    max_overflow: int,
    statement_timeout_ms: int | None = None,
    echo: bool = False,
) -> AsyncEngine:
    """Create an async SQLAlchemy engine with Supabase-compatible settings."""
    url = _normalize_asyncpg_url(database_url)
    host = (url.host or "").lower()
    is_supabase = host.endswith("supabase.com") or host.endswith("supabase.co")
    is_transaction_pooler = _is_transaction_pooler(url)

    connect_args: dict[str, object] = {}
    if "ssl" not in url.query and (settings.db_ssl_require or is_supabase):
        connect_args["ssl"] = "require"

    # Supavisor transaction mode cannot preserve asyncpg's own prepared
    # statement cache. SQLAlchemy's cache is disabled via the URL parameter
    # ``prepared_statement_cache_size=0``; asyncpg's separate cache must also
    # be disabled explicitly or replayed connections raise
    # DuplicatePreparedStatementError.
    if is_transaction_pooler:
        connect_args["statement_cache_size"] = 0

    # Supavisor transaction mode does not reliably preserve session-level
    # startup parameters. For Supabase, statement_timeout is configured on the
    # database role itself (see docs/SCHEMA.md); local Docker still uses the
    # server_settings startup parameter.
    if statement_timeout_ms is not None and not is_transaction_pooler:
        connect_args["server_settings"] = {
            "statement_timeout": f"{statement_timeout_ms}ms",
        }

    return create_async_engine(
        url,
        echo=echo,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        pool_recycle=settings.db_pool_recycle_seconds,
        connect_args=connect_args,
    )


# --- Operational read/write engine (WMS/OMS APIs, Chaos Lab, Patch Executor) ---
app_engine: AsyncEngine = _build_engine(
    settings.database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    statement_timeout_ms=settings.db_app_statement_timeout_ms,
)

# --- Strictly read-only diagnostic engine (Triage Copilot SQL Runner ONLY) ---
# Uses half the pool size of the app engine. The supplypatch_readonly role has
# default_transaction_read_only = on and statement_timeout = 3000ms at the
# database level, which is defense-in-depth for Layer 1 of the SQL safety model.
readonly_engine: AsyncEngine = _build_engine(
    settings.database_readonly_url,
    pool_size=max(1, settings.db_pool_size // 2),
    max_overflow=max(0, settings.db_max_overflow // 2),
    statement_timeout_ms=settings.db_diagnostic_statement_timeout_ms,
)


app_session_factory = async_sessionmaker(
    app_engine,
    expire_on_commit=False,
    class_=AsyncSession,
)

readonly_session_factory = async_sessionmaker(
    readonly_engine,
    expire_on_commit=False,
    class_=AsyncSession,
)


async def get_app_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async session bound to the read/write engine."""
    async with app_session_factory() as session:
        yield session


async def get_readonly_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async session bound to the read-only engine."""
    async with readonly_session_factory() as session:
        yield session


async def dispose_engines() -> None:
    """Dispose both connection pools during application shutdown."""
    await app_engine.dispose()
    await readonly_engine.dispose()
