"""Pure unit tests for runbook file loading and embedding text assembly."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.scripts.index_runbooks import _embedding_text, _load_runbook_files

pytestmark = pytest.mark.unit


def test_load_runbook_files_returns_sorted_contents(tmp_path: Path) -> None:
    (tmp_path / "SOP-LOCK-001.md").write_text("# Lock\n\nBody.", encoding="utf-8")
    (tmp_path / "SOP-INV-002.md").write_text("# Inventory\n\nBody.", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")

    contents = _load_runbook_files(tmp_path)

    assert list(contents) == ["SOP-INV-002", "SOP-LOCK-001"]
    assert contents["SOP-LOCK-001"] == "# Lock\n\nBody."


def test_load_runbook_files_rejects_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _load_runbook_files(tmp_path / "missing")


def test_load_runbook_files_rejects_empty_runbook(tmp_path: Path) -> None:
    (tmp_path / "SOP-LOCK-001.md").write_text("   \n", encoding="utf-8")

    with pytest.raises(ValueError, match="empty"):
        _load_runbook_files(tmp_path)


def test_embedding_text_includes_search_metadata() -> None:
    runbook = SimpleNamespace(
        runbook_code="SOP-LOCK-001",
        title="Inventory Allocation Lock Contention",
        category="WMS_LOCKING",
        error_codes=["DB_LOCK_TIMEOUT", "LOCK_CONTENTION"],
    )

    text = _embedding_text(runbook, "# SOP-LOCK-001\n\nRelease the stale lock.")

    assert "Runbook: SOP-LOCK-001" in text
    assert "Title: Inventory Allocation Lock Contention" in text
    assert "Category: WMS_LOCKING" in text
    assert "Error codes: DB_LOCK_TIMEOUT, LOCK_CONTENTION" in text
    assert text.endswith("# SOP-LOCK-001\n\nRelease the stale lock.")
