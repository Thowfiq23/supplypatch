"""Runbook explorer and hybrid SOP search routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.copilot import retriever
from app.schemas.runbook import RunbookRead, RunbookSearchResult

router = APIRouter(prefix="/runbooks", tags=["runbooks"])


@router.get("", response_model=list[RunbookRead])
async def list_runbooks(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[RunbookRead]:
    """Return all seeded SOP runbooks ordered by runbook code."""
    return await retriever.list_runbooks(limit=limit)


@router.get("/search", response_model=list[RunbookSearchResult])
async def search_runbooks(
    q: Annotated[str, Query(min_length=1, max_length=500)],
    error_code: Annotated[str | None, Query(max_length=80)] = None,
    limit: Annotated[int, Query(ge=1, le=10)] = 3,
) -> list[RunbookSearchResult]:
    """Rank SOPs with hybrid FTS + pgvector search and an exact error-code boost."""
    return await retriever.retrieve_runbooks(q, error_code=error_code, limit=limit)
