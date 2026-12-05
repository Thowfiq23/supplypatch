"""Deterministic hybrid FTS + pgvector retrieval over SOP runbooks.

The retriever combines PostgreSQL full-text rank, cosine similarity from the
configured embedding provider, and an exact error-code boost. Full-text ranks
are normalized across the candidate set and return ``0.0`` when every rank is
zero, so a query with no keyword hits can never divide by zero.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, literal_column, select

from app.copilot.embeddings import EmbeddingProvider, build_embedding_provider
from app.core.config import settings
from app.core.database import readonly_session_factory
from app.core.errors import ValidationError
from app.models import SopRunbook
from app.schemas.runbook import RunbookRead, RunbookSearchResult

__all__ = [
    "DEFAULT_SEARCH_LIMIT",
    "EXACT_ERROR_CODE_BOOST",
    "FTS_WEIGHT",
    "MAX_SEARCH_LIMIT",
    "SEMANTIC_WEIGHT",
    "get_embedding_provider",
    "list_runbooks",
    "retrieve_runbooks",
]

FTS_WEIGHT = 0.45
SEMANTIC_WEIGHT = 0.45
EXACT_ERROR_CODE_BOOST = 0.20
DEFAULT_SEARCH_LIMIT = 3
MAX_SEARCH_LIMIT = 10
_MAX_CANDIDATES = 100
_MAX_QUERY_LENGTH = 500
_MAX_LIST_LIMIT = 100

_PROVIDER_CACHE: dict[tuple[str, str, int], EmbeddingProvider] = {}
_PROVIDER_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class _Candidate:
    """One runbook row plus its raw hybrid components before normalization."""

    runbook_code: str
    title: str
    content_markdown: str
    error_codes: tuple[str, ...]
    fts_raw: float
    semantic_raw: float | None


def get_embedding_provider() -> EmbeddingProvider:
    """Return a process-wide provider cached by the active embedding settings."""
    key = (
        settings.embedding_provider,
        settings.embedding_model,
        settings.embedding_dimensions,
    )
    with _PROVIDER_LOCK:
        provider = _PROVIDER_CACHE.get(key)
        if provider is None:
            provider = build_embedding_provider()
            _PROVIDER_CACHE[key] = provider
        return provider


async def list_runbooks(*, limit: int = 50) -> list[RunbookRead]:
    """Return SOP runbooks ordered by runbook code for the explorer view."""
    safe_limit = _validate_limit(limit, maximum=_MAX_LIST_LIMIT)
    async with readonly_session_factory() as session:
        rows = (
            (
                await session.execute(
                    select(SopRunbook).order_by(SopRunbook.runbook_code).limit(safe_limit)
                )
            )
            .scalars()
            .all()
        )
    return [RunbookRead.model_validate(row) for row in rows]


async def retrieve_runbooks(
    query: str,
    *,
    error_code: str | None = None,
    limit: int = DEFAULT_SEARCH_LIMIT,
    provider: EmbeddingProvider | None = None,
) -> list[RunbookSearchResult]:
    """Rank runbooks with ``0.45 * FTS + 0.45 * cosine + exact boost``.

    ``error_code`` is optional; when it exactly matches one of a runbook's
    ``error_codes``, that runbook receives a ``+0.20`` score boost.
    """
    normalized_query = _validate_query(query)
    safe_limit = _validate_limit(limit, maximum=MAX_SEARCH_LIMIT)
    normalized_error_code = _normalize_error_code(error_code)
    embedding_provider = provider if provider is not None else get_embedding_provider()
    query_vector = await embedding_provider.embed_query(normalized_query)

    fts_expression = func.ts_rank_cd(
        SopRunbook.search_vector,
        func.plainto_tsquery(literal_column("'english'"), normalized_query),
    )
    semantic_expression = 1 - SopRunbook.embedding.cosine_distance(query_vector)
    statement = (
        select(
            SopRunbook.runbook_code,
            SopRunbook.title,
            SopRunbook.content_markdown,
            SopRunbook.error_codes,
            fts_expression.label("fts_raw"),
            semantic_expression.label("semantic_raw"),
        )
        .order_by(SopRunbook.runbook_code)
        .limit(_MAX_CANDIDATES)
    )

    async with readonly_session_factory() as session:
        rows = (await session.execute(statement)).all()

    candidates = [
        _Candidate(
            runbook_code=str(row.runbook_code),
            title=str(row.title),
            content_markdown=str(row.content_markdown),
            error_codes=tuple(str(code) for code in row.error_codes),
            fts_raw=max(float(row.fts_raw or 0.0), 0.0),
            semantic_raw=(float(row.semantic_raw) if row.semantic_raw is not None else None),
        )
        for row in rows
    ]
    normalized_fts = _normalize_fts_scores([candidate.fts_raw for candidate in candidates])

    ranked: list[tuple[_Candidate, float]] = []
    for candidate, fts_normalized in zip(candidates, normalized_fts, strict=True):
        score = _combined_score(
            fts_normalized=fts_normalized,
            semantic_similarity=candidate.semantic_raw,
            exact_boost=_exact_error_code_boost(
                candidate.error_codes,
                normalized_error_code,
            ),
        )
        ranked.append((candidate, score))
    ranked.sort(key=lambda item: (-item[1], item[0].runbook_code))

    return [
        RunbookSearchResult(
            runbook_code=candidate.runbook_code,
            title=candidate.title,
            score=round(score, 6),
            content_markdown=candidate.content_markdown,
        )
        for candidate, score in ranked[:safe_limit]
    ]


def _normalize_fts_scores(values: Sequence[float]) -> list[float]:
    """Scale ranks to ``0..1``; all-zero input returns all-zero output."""
    maximum = max(values, default=0.0)
    if maximum <= 0.0:
        return [0.0 for _ in values]
    return [max(0.0, value) / maximum for value in values]


def _exact_error_code_boost(
    error_codes: Sequence[str],
    error_code: str | None,
) -> float:
    """Return the fixed boost when ``error_code`` is an exact match."""
    if error_code is None:
        return 0.0
    normalized = error_code.strip().upper()
    if not normalized:
        return 0.0
    if any(code.strip().upper() == normalized for code in error_codes):
        return EXACT_ERROR_CODE_BOOST
    return 0.0


def _combined_score(
    *,
    fts_normalized: float,
    semantic_similarity: float | None,
    exact_boost: float,
) -> float:
    """Combine normalized FTS, cosine similarity, and exact-match boost."""
    semantic = 0.0 if semantic_similarity is None else semantic_similarity
    return FTS_WEIGHT * fts_normalized + SEMANTIC_WEIGHT * semantic + exact_boost


def _normalize_error_code(error_code: str | None) -> str | None:
    if error_code is None:
        return None
    normalized = error_code.strip()
    return normalized.upper() if normalized else None


def _validate_query(query: str) -> str:
    normalized = query.strip()
    if not normalized:
        raise ValidationError(
            "Runbook search query must not be empty.",
            details={"field": "q"},
        )
    if len(normalized) > _MAX_QUERY_LENGTH:
        raise ValidationError(
            f"Runbook search query must be {_MAX_QUERY_LENGTH} characters or fewer.",
            details={"field": "q", "max_length": _MAX_QUERY_LENGTH},
        )
    return normalized


def _validate_limit(limit: int, *, maximum: int) -> int:
    if not 1 <= limit <= maximum:
        raise ValidationError(
            f"limit must be between 1 and {maximum}.",
            details={"field": "limit", "min": 1, "max": maximum},
        )
    return limit
