"""Integration-test fixtures for async database engine isolation."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from app.core.database import dispose_engines


@pytest.fixture(autouse=True)
async def _dispose_database_pools() -> AsyncIterator[None]:
    """Dispose pooled asyncpg connections before the test's event loop closes.

    pytest-asyncio creates a fresh event loop per test. A module-level engine
    would otherwise hand a connection created in a previous loop to the next
    test, producing ``RuntimeError: Event loop is closed`` during pool ping.
    """
    yield
    await dispose_engines()
