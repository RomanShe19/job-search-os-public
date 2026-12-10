from __future__ import annotations

import sqlite3

import pytest

from hh_retrieval.phase6_migrations import (
    PHASE6_SCHEMA_VERSION,
    Phase6MigrationError,
    ensure_phase6_schema,
)


def test_fresh_phase6_schema_is_additive_and_idempotent() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE phase5_sentinel(value TEXT NOT NULL)")
    connection.execute("INSERT INTO phase5_sentinel(value) VALUES ('preserve-me')")

    ensure_phase6_schema(connection)
    ensure_phase6_schema(connection)

    version = connection.execute(
        "SELECT schema_version FROM phase6_schema_meta WHERE singleton = 1"
    ).fetchone()
    sentinel = connection.execute("SELECT value FROM phase5_sentinel").fetchone()
    assert version == (PHASE6_SCHEMA_VERSION,)
    assert sentinel == ("preserve-me",)
    assert connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='phase6_poisoned_snapshots'"
    ).fetchone() is not None


def test_unknown_phase6_schema_version_fails_before_owned_table_mutation() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute(
        """
        CREATE TABLE phase6_schema_meta (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            schema_version INTEGER NOT NULL
        )
        """
    )
    connection.execute(
        "INSERT INTO phase6_schema_meta(singleton, schema_version) VALUES (1, 999)"
    )

    with pytest.raises(Phase6MigrationError, match="Unsupported Phase 6 schema version"):
        ensure_phase6_schema(connection)

    assert connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='phase6_poisoned_snapshots'"
    ).fetchone() is None
