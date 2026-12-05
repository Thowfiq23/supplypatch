"""Pluggable embedding providers for SOP runbook retrieval.

The production path is local, zero-cost ``fastembed`` using
``BAAI/bge-small-en-v1.5`` (384 dimensions). Tests use the deterministic
``mock`` provider so the suite never downloads a model or calls an API.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from typing import Any, Literal, Protocol, cast

from app.core.config import settings

__all__ = [
    "DEFAULT_EMBEDDING_DIMENSIONS",
    "DEFAULT_EMBEDDING_MODEL",
    "EmbeddingDimensionError",
    "EmbeddingProvider",
    "LocalFastEmbedProvider",
    "MockEmbeddingProvider",
    "build_embedding_provider",
]

DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_EMBEDDING_DIMENSIONS = 384
_DEFAULT_BATCH_SIZE = 32


class EmbeddingDimensionError(ValueError):
    """Raised when a provider returns a vector with the wrong dimension."""


class _TextEmbeddingModel(Protocol):
    """Minimal protocol for the fastembed ``TextEmbedding`` surface we use."""

    def embed(
        self,
        documents: Iterable[str],
        batch_size: int = 256,
    ) -> Iterable[Sequence[float]]: ...

    def query_embed(
        self,
        query: Iterable[str],
        batch_size: int = 256,
    ) -> Iterable[Sequence[float]]: ...


class EmbeddingProvider(ABC):
    """Async interface shared by the local and mock embedding providers."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Stable provider identifier (``local_fastembed`` or ``mock``)."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Model identifier recorded alongside indexed content."""

    @property
    @abstractmethod
    def dimensions(self) -> int:
        """Number of floats in every returned vector."""

    @abstractmethod
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed documents for indexing (order is preserved)."""

    @abstractmethod
    async def embed_query(self, text: str) -> list[float]:
        """Embed a single search query."""


class LocalFastEmbedProvider(EmbeddingProvider):
    """Local CPU embeddings via ``fastembed`` (no API calls, no cost)."""

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
        cache_dir: str | None = None,
        batch_size: int = _DEFAULT_BATCH_SIZE,
    ) -> None:
        if dimensions != DEFAULT_EMBEDDING_DIMENSIONS:
            raise EmbeddingDimensionError(
                "sop_runbooks.embedding is vector(384); "
                f"local_fastembed requires 384 dimensions, got {dimensions}"
            )
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self._model_name = model_name
        self._dimensions = dimensions
        self._cache_dir = cache_dir
        self._batch_size = batch_size
        self._model: _TextEmbeddingModel | None = None
        self._model_lock = threading.Lock()

    @property
    def provider_name(self) -> str:
        return "local_fastembed"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _build_model(self) -> _TextEmbeddingModel:
        from fastembed import TextEmbedding

        kwargs: dict[str, Any] = {"model_name": self._model_name}
        if self._cache_dir is not None:
            kwargs["cache_dir"] = self._cache_dir
        return cast(_TextEmbeddingModel, TextEmbedding(**kwargs))

    def _get_model(self) -> _TextEmbeddingModel:
        with self._model_lock:
            if self._model is None:
                self._model = self._build_model()
            return self._model

    def _embed_sync(self, texts: list[str], *, query: bool) -> list[list[float]]:
        model = self._get_model()
        raw_vectors = (
            model.query_embed(texts, batch_size=self._batch_size)
            if query
            else model.embed(texts, batch_size=self._batch_size)
        )
        vectors = [[float(value) for value in vector] for vector in raw_vectors]
        for vector in vectors:
            if len(vector) != self._dimensions:
                raise EmbeddingDimensionError(
                    f"Provider {self.provider_name} returned {len(vector)} "
                    f"dimensions; expected {self._dimensions}"
                )
        return vectors

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return await asyncio.to_thread(self._embed_sync, list(texts), query=False)

    async def embed_query(self, text: str) -> list[float]:
        if not text.strip():
            raise ValueError("Query text must not be empty")
        vectors = await asyncio.to_thread(self._embed_sync, [text], query=True)
        return vectors[0]


class MockEmbeddingProvider(EmbeddingProvider):
    """Deterministic offline embeddings for unit and integration tests."""

    def __init__(self, *, dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS) -> None:
        if dimensions < 1:
            raise ValueError("dimensions must be positive")
        self._dimensions = dimensions

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return "mock-hash-embedding"

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _vector(self, text: str) -> list[float]:
        raw = hashlib.shake_256(text.encode("utf-8")).digest(self._dimensions * 4)
        values = [
            int.from_bytes(raw[offset : offset + 4], "big") / 2**31 - 1.0
            for offset in range(0, len(raw), 4)
        ]
        norm = math.sqrt(sum(value * value for value in values)) or 1.0
        return [value / norm for value in values]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        if not text.strip():
            raise ValueError("Query text must not be empty")
        return self._vector(text)


def build_embedding_provider(
    provider_name: Literal["local_fastembed", "mock"] | None = None,
    *,
    model_name: str | None = None,
    dimensions: int | None = None,
) -> EmbeddingProvider:
    """Build the configured provider, allowing tests to inject ``mock``."""
    name = provider_name if provider_name is not None else settings.embedding_provider
    model = model_name if model_name is not None else settings.embedding_model
    dims = dimensions if dimensions is not None else settings.embedding_dimensions

    if name == "local_fastembed":
        return LocalFastEmbedProvider(model_name=model, dimensions=dims)
    if name == "mock":
        return MockEmbeddingProvider(dimensions=dims)
    raise ValueError(f"Unsupported embedding provider: {name}")
