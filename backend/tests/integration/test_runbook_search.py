"""Integration coverage for SOP indexing, browsing, and hybrid search."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.copilot.embeddings import MockEmbeddingProvider
from app.core.config import settings
from app.core.database import app_session_factory
from app.main import app
from app.models import SopRunbook
from app.scripts.index_runbooks import index_runbooks

pytestmark = pytest.mark.integration

SCENARIO_QUERIES: tuple[tuple[str, str, str], ...] = (
    (
        "SOP-LOCK-001",
        "DB_LOCK_TIMEOUT",
        "orders stuck allocating lock timeout FOR UPDATE inventory row blocked pick waves",
    ),
    (
        "SOP-INV-002",
        "ATP_INVARIANT_BREACH",
        "negative available to promise allocated inventory mismatch orphaned allocations",
    ),
    (
        "SOP-EDI-003",
        "EDI_SCHEMA_VALIDATION_FAILED",
        "malformed EDI payload validation failed integration DLQ replay quantity string",
    ),
    (
        "SOP-PERF-004",
        "QUERY_TIMEOUT_EXCEEDED",
        "statement timeout batch dispatch stalled sequential scan inventory ledger wildcard",
    ),
    (
        "SOP-SLA-005",
        "STOCKOUT_ALLOCATION_FAILED",
        "warehouse stockout expedited order backordered SLA breach risk safety stock",
    ),
)


@dataclass(frozen=True)
class _RunbookSnapshot:
    """Embedding and content state captured before an indexing test."""

    runbook_code: str
    embedding: list[float] | None
    content_markdown: str
    updated_at: datetime


async def _snapshot_runbooks() -> list[_RunbookSnapshot]:
    async with app_session_factory() as session:
        rows = (
            (await session.execute(select(SopRunbook).order_by(SopRunbook.runbook_code)))
            .scalars()
            .all()
        )
    return [
        _RunbookSnapshot(
            runbook_code=row.runbook_code,
            embedding=None if row.embedding is None else list(row.embedding),
            content_markdown=row.content_markdown,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


async def _restore_runbooks(snapshot: list[_RunbookSnapshot]) -> None:
    async with app_session_factory() as session, session.begin():
        rows = (await session.execute(select(SopRunbook))).scalars().all()
        by_code = {row.runbook_code: row for row in rows}
        for saved in snapshot:
            row = by_code.get(saved.runbook_code)
            if row is None:
                continue
            row.embedding = saved.embedding
            row.content_markdown = saved.content_markdown
            row.updated_at = saved.updated_at


@pytest.fixture(autouse=True)
async def indexed_runbooks(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[MockEmbeddingProvider]:
    """Index the five SOPs with deterministic mock vectors, then restore state."""
    monkeypatch.setattr(settings, "embedding_provider", "mock")
    snapshot = await _snapshot_runbooks()
    provider = MockEmbeddingProvider()
    await index_runbooks(provider=provider)
    try:
        yield provider
    finally:
        await _restore_runbooks(snapshot)


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


async def test_list_runbooks_returns_all_seeded_sops(client: AsyncClient) -> None:
    response = await client.get("/api/v1/runbooks")
    assert response.status_code == 200, response.text
    body = response.json()

    assert [item["runbook_code"] for item in body] == [
        "SOP-EDI-003",
        "SOP-INV-002",
        "SOP-LOCK-001",
        "SOP-PERF-004",
        "SOP-SLA-005",
    ]
    assert all(item["error_codes"] for item in body)
    assert all(item["content_markdown"].startswith("# SOP-") for item in body)
    assert set(body[0]) == {
        "id",
        "runbook_code",
        "title",
        "category",
        "error_codes",
        "content_markdown",
        "updated_at",
    }


async def test_list_runbooks_respects_limit_and_rejects_invalid_limit(
    client: AsyncClient,
) -> None:
    limited = await client.get("/api/v1/runbooks", params={"limit": 2})
    assert limited.status_code == 200, limited.text
    assert len(limited.json()) == 2

    invalid = await client.get("/api/v1/runbooks", params={"limit": 0})
    assert invalid.status_code == 422
    assert invalid.json()["error_code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(("target", "error_code", "query"), SCENARIO_QUERIES)
async def test_hybrid_search_ranks_target_sop_first(
    client: AsyncClient,
    target: str,
    error_code: str,
    query: str,
) -> None:
    response = await client.get(
        "/api/v1/runbooks/search",
        params={"q": query, "error_code": error_code},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert len(body) == 3
    assert body[0]["runbook_code"] == target
    assert body[0]["content_markdown"].startswith(f"# {target}")
    assert math.isfinite(body[0]["score"])
    scores = [item["score"] for item in body]
    assert scores == sorted(scores, reverse=True)


async def test_hybrid_search_works_without_error_code(client: AsyncClient) -> None:
    response = await client.get(
        "/api/v1/runbooks/search",
        params={"q": SCENARIO_QUERIES[0][2]},
    )
    assert response.status_code == 200, response.text

    assert response.json()[0]["runbook_code"] == "SOP-LOCK-001"


async def test_exact_error_code_boost_adds_twenty_points(client: AsyncClient) -> None:
    query = "zzzznonexistenttoken"
    plain = await client.get(
        "/api/v1/runbooks/search",
        params={"q": query, "limit": 5},
    )
    boosted = await client.get(
        "/api/v1/runbooks/search",
        params={"q": query, "error_code": "db_lock_timeout", "limit": 5},
    )
    assert plain.status_code == 200, plain.text
    assert boosted.status_code == 200, boosted.text

    plain_lock = next(item for item in plain.json() if item["runbook_code"] == "SOP-LOCK-001")
    boosted_lock = next(item for item in boosted.json() if item["runbook_code"] == "SOP-LOCK-001")
    assert boosted_lock["score"] - plain_lock["score"] == pytest.approx(0.20, abs=1e-6)
    assert boosted.json()[0]["runbook_code"] == "SOP-LOCK-001"


async def test_zero_fts_query_is_division_safe(client: AsyncClient) -> None:
    response = await client.get(
        "/api/v1/runbooks/search",
        params={"q": "zzzznonexistenttoken"},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert len(body) == 3
    assert all(math.isfinite(item["score"]) for item in body)


@pytest.mark.parametrize(
    "params",
    [
        {"q": ""},
        {"q": "   "},
        {"q": "lock", "limit": 0},
        {"q": "x" * 501},
    ],
)
async def test_search_rejects_invalid_input(
    client: AsyncClient,
    params: dict[str, str | int],
) -> None:
    response = await client.get("/api/v1/runbooks/search", params=params)
    assert response.status_code == 422
    assert response.json()["error_code"] == "VALIDATION_ERROR"


async def test_indexing_is_idempotent_and_uses_384_dimensions(
    indexed_runbooks: MockEmbeddingProvider,
) -> None:
    result = await index_runbooks(provider=indexed_runbooks)
    assert result == {"runbooks": 5, "dimensions": 384}

    async with app_session_factory() as session:
        count = int(
            (await session.execute(select(func.count()).select_from(SopRunbook))).scalar_one()
        )
        min_dimensions = int(
            (
                await session.execute(select(func.min(func.vector_dims(SopRunbook.embedding))))
            ).scalar_one()
        )
        max_dimensions = int(
            (
                await session.execute(select(func.max(func.vector_dims(SopRunbook.embedding))))
            ).scalar_one()
        )

    assert count == 5
    assert min_dimensions == 384
    assert max_dimensions == 384
