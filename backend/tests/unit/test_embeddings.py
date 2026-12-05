from __future__ import annotations

import math

import pytest

from app.copilot.embeddings import MockEmbeddingProvider, build_embedding_provider


@pytest.mark.unit
async def test_mock_embeddings_are_deterministic_and_normalized() -> None:
    provider = MockEmbeddingProvider()

    documents = await provider.embed_documents(["lock timeout", "inventory drift"])
    query = await provider.embed_query("lock timeout")

    assert provider.provider_name == "mock"
    assert len(documents) == 2
    assert len(documents[0]) == 384
    assert documents[0] == query
    assert documents[0] != documents[1]
    assert math.isclose(sum(value * value for value in documents[0]), 1.0, rel_tol=1e-9)


@pytest.mark.unit
async def test_build_mock_provider_respects_dimensions() -> None:
    provider = build_embedding_provider("mock", dimensions=8)

    vector = await provider.embed_query("abc")

    assert provider.provider_name == "mock"
    assert provider.dimensions == 8
    assert len(vector) == 8


@pytest.mark.unit
async def test_empty_query_is_rejected() -> None:
    provider = MockEmbeddingProvider()

    with pytest.raises(ValueError, match="must not be empty"):
        await provider.embed_query("   ")
