"""Pure unit tests for hybrid runbook scoring and retrieval validation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.copilot.retriever import (
    EXACT_ERROR_CODE_BOOST,
    FTS_WEIGHT,
    SEMANTIC_WEIGHT,
    _combined_score,
    _exact_error_code_boost,
    _normalize_fts_scores,
    retrieve_runbooks,
)
from app.core.errors import ValidationError
from app.schemas.runbook import RunbookSearchResult

pytestmark = pytest.mark.unit


def test_normalize_fts_scores_returns_zero_for_all_zero_ranks() -> None:
    assert _normalize_fts_scores([0.0, 0.0, 0.0]) == [0.0, 0.0, 0.0]


def test_normalize_fts_scores_handles_empty_candidates() -> None:
    assert _normalize_fts_scores([]) == []


def test_normalize_fts_scores_scales_by_maximum_rank() -> None:
    assert _normalize_fts_scores([0.2, 0.1, 0.0]) == [1.0, 0.5, 0.0]


def test_normalize_fts_scores_clamps_negative_ranks() -> None:
    assert _normalize_fts_scores([-1.0, 0.0]) == [0.0, 0.0]


def test_exact_error_code_boost_is_case_insensitive() -> None:
    assert _exact_error_code_boost(
        ["DB_LOCK_TIMEOUT", "LOCK_CONTENTION"],
        " db_lock_timeout ",
    ) == pytest.approx(EXACT_ERROR_CODE_BOOST)


def test_exact_error_code_boost_requires_exact_match() -> None:
    assert _exact_error_code_boost(["DB_LOCK_TIMEOUT"], "DB_LOCK") == 0.0
    assert _exact_error_code_boost(["DB_LOCK_TIMEOUT"], None) == 0.0
    assert _exact_error_code_boost(["DB_LOCK_TIMEOUT"], "   ") == 0.0


def test_combined_score_uses_documented_weights() -> None:
    score = _combined_score(
        fts_normalized=0.8,
        semantic_similarity=0.5,
        exact_boost=EXACT_ERROR_CODE_BOOST,
    )

    assert score == pytest.approx(FTS_WEIGHT * 0.8 + SEMANTIC_WEIGHT * 0.5 + EXACT_ERROR_CODE_BOOST)


def test_combined_score_treats_missing_embedding_as_zero() -> None:
    score = _combined_score(
        fts_normalized=1.0,
        semantic_similarity=None,
        exact_boost=0.0,
    )

    assert score == pytest.approx(FTS_WEIGHT)


async def test_retrieve_runbooks_rejects_blank_query() -> None:
    with pytest.raises(ValidationError) as exc_info:
        await retrieve_runbooks("   ")

    assert exc_info.value.status_code == 422
    assert exc_info.value.details["field"] == "q"


async def test_retrieve_runbooks_rejects_oversized_query() -> None:
    with pytest.raises(ValidationError) as exc_info:
        await retrieve_runbooks("x" * 501)

    assert exc_info.value.status_code == 422
    assert exc_info.value.details["max_length"] == 500


async def test_retrieve_runbooks_rejects_invalid_limit() -> None:
    with pytest.raises(ValidationError) as exc_info:
        await retrieve_runbooks("lock timeout", limit=0)

    assert exc_info.value.status_code == 422
    assert exc_info.value.details["field"] == "limit"


def test_runbook_search_result_rejects_extra_fields() -> None:
    with pytest.raises(PydanticValidationError) as exc_info:
        RunbookSearchResult.model_validate(
            {
                "runbook_code": "SOP-LOCK-001",
                "title": "Inventory Allocation Lock Contention",
                "score": 0.9,
                "content_markdown": "# SOP-LOCK-001",
                "unexpected": True,
            }
        )

    assert exc_info.value.errors()[0]["type"] == "extra_forbidden"
