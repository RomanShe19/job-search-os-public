from __future__ import annotations

import sqlite3

PHASE6_SCHEMA_VERSION = 1


class Phase6MigrationError(RuntimeError):
    """Raised when the Phase 6 additive schema cannot be established safely."""


def ensure_phase6_schema(connection: sqlite3.Connection) -> None:
    """Install the additive Phase 6 schema without mutating Phase 5 tables.

    This migration is forward-only and additive. Phase 5 tables/data are untouched.
    Operational rollback is to restore/delete the local SQLite file; no destructive
    down-migration is performed automatically.
    """
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS phase6_schema_meta (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            schema_version INTEGER NOT NULL
        )
        """
    )
    row = connection.execute(
        "SELECT schema_version FROM phase6_schema_meta WHERE singleton = 1"
    ).fetchone()
    if row is not None:
        version = int(row[0])
        if version != PHASE6_SCHEMA_VERSION:
            raise Phase6MigrationError(
                f"Unsupported Phase 6 schema version: {version}."
            )

    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS phase6_poisoned_snapshots (
            run_id TEXT NOT NULL,
            query_id TEXT NOT NULL,
            partition_id TEXT NOT NULL,
            query_fingerprint TEXT NOT NULL,
            convergence_fingerprint TEXT NOT NULL,
            reason TEXT NOT NULL,
            terminal_empty_page INTEGER,
            raw_card_count INTEGER NOT NULL CHECK(raw_card_count >= 0),
            unique_id_count INTEGER NOT NULL CHECK(unique_id_count >= 0),
            duplicate_id_count INTEGER NOT NULL CHECK(duplicate_id_count >= 0),
            verification_digest TEXT,
            detected_at TEXT NOT NULL,
            PRIMARY KEY (run_id, query_id, partition_id)
        );

        CREATE TRIGGER IF NOT EXISTS phase6_poisoned_snapshots_immutable_update
        BEFORE UPDATE ON phase6_poisoned_snapshots
        BEGIN
            SELECT RAISE(ABORT, 'phase6 convergence failures are immutable');
        END;

        CREATE TRIGGER IF NOT EXISTS phase6_poisoned_snapshots_immutable_delete
        BEFORE DELETE ON phase6_poisoned_snapshots
        BEGIN
            SELECT RAISE(ABORT, 'phase6 convergence failures are immutable');
        END;
        """
    )
    if row is None:
        connection.execute(
            "INSERT INTO phase6_schema_meta(singleton, schema_version) VALUES (1, ?)",
            (PHASE6_SCHEMA_VERSION,),
        )
