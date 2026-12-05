"""Embed the SOP markdown runbooks into ``sop_runbooks.embedding``.

Run from the ``backend`` directory::

    python -m app.scripts.index_runbooks

The script updates the five seeded runbook rows in place, so it is safe to run
repeatedly without creating duplicates. Use ``EMBEDDING_PROVIDER=mock`` for
offline verification; the live/default provider is local fastembed.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select

from app.copilot.embeddings import (
    EmbeddingDimensionError,
    EmbeddingProvider,
    build_embedding_provider,
)
from app.core.config import settings
from app.core.database import app_session_factory, dispose_engines
from app.core.logging import configure_logging, get_logger
from app.models import SopRunbook

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RUNBOOKS_DIR = _REPO_ROOT / "runbooks"


def _load_runbook_files(runbooks_dir: Path) -> dict[str, str]:
    """Read ``SOP-*.md`` files keyed by their runbook code (file stem)."""
    paths = sorted(runbooks_dir.glob("SOP-*.md"))
    if not paths:
        raise FileNotFoundError(f"No SOP-*.md runbooks found in {runbooks_dir}")

    contents: dict[str, str] = {}
    for path in paths:
        content = path.read_text(encoding="utf-8")
        if not content.strip():
            raise ValueError(f"Runbook is empty: {path}")
        contents[path.stem] = content
    return contents


def _embedding_text(runbook: SopRunbook, content_markdown: str) -> str:
    """Build the document text used for semantic indexing."""
    error_codes = ", ".join(runbook.error_codes)
    return (
        f"Runbook: {runbook.runbook_code}\n"
        f"Title: {runbook.title}\n"
        f"Category: {runbook.category}\n"
        f"Error codes: {error_codes}\n\n"
        f"{content_markdown}"
    )


async def index_runbooks(
    *,
    provider: EmbeddingProvider | None = None,
    runbooks_dir: Path | None = None,
) -> dict[str, int]:
    """Embed all markdown runbooks into their existing seeded rows."""
    configure_logging(settings.log_level, settings.log_format, "index_runbooks")
    log = get_logger("index_runbooks")
    started = time.perf_counter()
    embedding_provider = provider or build_embedding_provider()
    indexed = 0

    try:
        contents = _load_runbook_files(runbooks_dir or _RUNBOOKS_DIR)
        codes = tuple(sorted(contents))

        async with app_session_factory() as session, session.begin():
            result = await session.execute(
                select(SopRunbook).where(SopRunbook.runbook_code.in_(codes))
            )
            runbooks = {runbook.runbook_code: runbook for runbook in result.scalars()}
            missing = sorted(set(codes) - set(runbooks))
            if missing:
                raise RuntimeError(
                    "Missing seeded runbooks: "
                    f"{', '.join(missing)}. Run `python -m app.scripts.seed_db` first."
                )

            ordered = [runbooks[code] for code in codes]
            documents = [
                _embedding_text(runbook, contents[runbook.runbook_code]) for runbook in ordered
            ]
            vectors = await embedding_provider.embed_documents(documents)
            if len(vectors) != len(ordered):
                raise RuntimeError(
                    f"Embedding provider returned {len(vectors)} vectors "
                    f"for {len(ordered)} runbooks"
                )

            now = datetime.now(UTC)
            for runbook, content, vector in zip(
                ordered,
                (contents[runbook.runbook_code] for runbook in ordered),
                vectors,
                strict=True,
            ):
                if len(vector) != embedding_provider.dimensions:
                    raise EmbeddingDimensionError(
                        f"{runbook.runbook_code} received {len(vector)} dimensions; "
                        f"expected {embedding_provider.dimensions}"
                    )
                runbook.content_markdown = content
                runbook.embedding = vector
                runbook.updated_at = now

            await session.flush()

            embedded_count = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(SopRunbook)
                        .where(
                            SopRunbook.runbook_code.in_(codes),
                            SopRunbook.embedding.is_not(None),
                        )
                    )
                ).scalar_one()
            )
            if embedded_count != len(ordered):
                raise RuntimeError(
                    f"Only {embedded_count} of {len(ordered)} runbooks have embeddings"
                )

            db_dimensions = int(
                (
                    await session.execute(
                        select(func.min(func.vector_dims(SopRunbook.embedding))).where(
                            SopRunbook.runbook_code.in_(codes)
                        )
                    )
                ).scalar_one()
            )
            if db_dimensions != embedding_provider.dimensions:
                raise RuntimeError(
                    f"Database reports {db_dimensions}-dim embeddings; "
                    f"expected {embedding_provider.dimensions}"
                )

            indexed = len(ordered)
    finally:
        await dispose_engines()

    duration_ms = round((time.perf_counter() - started) * 1000)
    log.info(
        "runbooks.indexed",
        duration_ms=duration_ms,
        runbooks=indexed,
        dimensions=embedding_provider.dimensions,
        provider=embedding_provider.provider_name,
        model=embedding_provider.model_name,
    )
    return {"runbooks": indexed, "dimensions": embedding_provider.dimensions}


def main() -> None:
    asyncio.run(index_runbooks())


if __name__ == "__main__":
    main()
