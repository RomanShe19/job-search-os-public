from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase10 import Phase10GroundTruthStore, Phase10StoreIntegrityError


def table_names(path: Path) -> set[str]:
    with sqlite3.connect(path) as connection:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            ).fetchall()
        }


def test_phase10_refuses_to_mutate_existing_phase5_store(tmp_path: Path) -> None:
    path = tmp_path / "phase9-existing.sqlite3"
    SQLiteRetrievalStore(path)
    before = table_names(path)
    assert "observations" in before
    assert "phase10_meta" not in before

    with pytest.raises(Phase10StoreIntegrityError, match="dedicated"):
        Phase10GroundTruthStore(path)

    after = table_names(path)
    assert after == before
    assert "phase10_meta" not in after
    assert "full_jd_evidence" not in after
    assert "ground_truth_judgments" not in after


def test_phase10_refuses_arbitrary_nonempty_foreign_sqlite(tmp_path: Path) -> None:
    path = tmp_path / "foreign.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE foreign_app(id INTEGER PRIMARY KEY)")
    before = table_names(path)

    with pytest.raises(Phase10StoreIntegrityError, match="dedicated"):
        Phase10GroundTruthStore(path)

    assert table_names(path) == before


def test_phase10_reopens_its_own_store_idempotently(tmp_path: Path) -> None:
    path = tmp_path / "phase10.sqlite3"
    Phase10GroundTruthStore(path)
    before = table_names(path)

    Phase10GroundTruthStore(path)

    assert table_names(path) == before
    assert {"phase10_meta", "full_jd_evidence", "ground_truth_judgments"}.issubset(before)
