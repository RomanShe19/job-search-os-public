from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Sequence
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .contracts import RawVacancyCard
from .phase2 import _is_hh_search_url
from .phase5 import MAX_PHASE5_PAGE_INDEX, SQLiteRetrievalStore

PHASE18_SCHEMA_VERSION = 1
PHASE18_STRATEGY = "BOUNDED_RECENCY_OVERLAP_VACANCY_ID_DEDUP"
PHASE18_SORTING = "publication_time_desc"
PHASE18_ORDER_BY = "publication_time"
DEFAULT_BASELINE_DAYS = 30
DEFAULT_OVERLAP_DAYS = 2
DEFAULT_MAX_RECENCY_DAYS = 30
_MAX_SAFE_DAYS = 30


class Phase18InputError(ValueError):
    """Raised when incremental input cannot be used safely."""


class Phase18IntegrityError(RuntimeError):
    """Raised when persisted retrieval/incremental state disagrees."""


class IncrementalRunState(str, Enum):
    RUNNING = "INCREMENTAL_RUNNING"
    COMPLETE = "INCREMENTAL_COMPLETE"
    FULL_RECOVERY_REQUIRED = "FULL_RECOVERY_REQUIRED"


class IncrementalDisposition(str, Enum):
    NEW = "NEW"
    CHANGED = "CHANGED"
    SEEN_UNCHANGED = "SEEN_UNCHANGED"


@dataclass(frozen=True, slots=True)
class IncrementalWindow:
    run_id: str
    scope_revision: str
    state: IncrementalRunState
    started_at: datetime
    previous_completed_at: datetime | None
    lookback_days: int
    overlap_days: int
    baseline_days: int
    max_recency_days: int

    @property
    def is_baseline(self) -> bool:
        return self.previous_completed_at is None

    @property
    def requires_full_recovery(self) -> bool:
        return self.state is IncrementalRunState.FULL_RECOVERY_REQUIRED

    @property
    def window_start(self) -> datetime:
        return self.started_at - timedelta(days=self.lookback_days)

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "strategy": PHASE18_STRATEGY,
            "run_id": self.run_id,
            "scope_revision": self.scope_revision,
            "started_at": _datetime_to_text(self.started_at),
            "previous_completed_at": (
                _datetime_to_text(self.previous_completed_at)
                if self.previous_completed_at is not None
                else None
            ),
            "lookback_days": self.lookback_days,
            "overlap_days": self.overlap_days,
            "baseline_days": self.baseline_days,
            "max_recency_days": self.max_recency_days,
            "is_baseline": self.is_baseline,
            "requires_full_recovery": self.requires_full_recovery,
        }


@dataclass(frozen=True, slots=True)
class IncrementalPartitionExpectation:
    query_id: str
    partition_id: str
    max_page: int


@dataclass(frozen=True, slots=True)
class IncrementalCandidate:
    vacancy_id: str
    disposition: IncrementalDisposition
    current_fingerprint: str
    previous_fingerprint: str | None


@dataclass(frozen=True, slots=True)
class IncrementalRunResult:
    run_id: str
    scope_revision: str
    completed_at: datetime
    current_unique_id_count: int
    candidate_count: int
    new_count: int
    changed_count: int
    unchanged_count: int
    duplicate_observation_count: int
    candidate_ids_ref: str
    unchanged_ids_ref: str
    expected_partitions_ref: str
    output_digest: str
    candidates: tuple[IncrementalCandidate, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "state": IncrementalRunState.COMPLETE.value,
            "strategy": PHASE18_STRATEGY,
            "run_id": self.run_id,
            "scope_revision": self.scope_revision,
            "completed_at": _datetime_to_text(self.completed_at),
            "current_unique_id_count": self.current_unique_id_count,
            "candidate_count": self.candidate_count,
            "new_count": self.new_count,
            "changed_count": self.changed_count,
            "unchanged_count": self.unchanged_count,
            "duplicate_observation_count": self.duplicate_observation_count,
            "candidate_ids_ref": self.candidate_ids_ref,
            "unchanged_ids_ref": self.unchanged_ids_ref,
            "expected_partitions_ref": self.expected_partitions_ref,
            "output_digest": self.output_digest,
            "candidates": [
                {
                    "vacancy_id": candidate.vacancy_id,
                    "disposition": candidate.disposition.value,
                    "current_fingerprint": candidate.current_fingerprint,
                    "previous_fingerprint": candidate.previous_fingerprint,
                }
                for candidate in self.candidates
            ],
        }


class Phase18IncrementalStore:
    """Phase18 state extension stored inside the existing Phase5 SQLite file."""

    def __init__(self, retrieval_store: SQLiteRetrievalStore) -> None:
        self.retrieval_store = retrieval_store
        self.path = retrieval_store.path
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            phase5 = connection.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            if phase5 is None or phase5["value"] != "1":
                raise Phase18IntegrityError(
                    "Phase18 requires the accepted Phase5 SQLite schema version 1."
                )
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS phase18_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS phase18_runs (
                    run_id TEXT PRIMARY KEY,
                    scope_revision TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    state TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    previous_completed_at TEXT,
                    lookback_days INTEGER NOT NULL CHECK(lookback_days >= 1),
                    overlap_days INTEGER NOT NULL CHECK(overlap_days >= 1),
                    baseline_days INTEGER NOT NULL CHECK(baseline_days >= 1),
                    max_recency_days INTEGER NOT NULL CHECK(max_recency_days >= 1),
                    expected_partitions_ref TEXT,
                    candidate_ids_ref TEXT,
                    unchanged_ids_ref TEXT,
                    current_unique_id_count INTEGER,
                    candidate_count INTEGER,
                    new_count INTEGER,
                    changed_count INTEGER,
                    unchanged_count INTEGER,
                    duplicate_observation_count INTEGER,
                    output_digest TEXT,
                    completed_at TEXT
                );

                CREATE UNIQUE INDEX IF NOT EXISTS phase18_one_running_per_scope
                ON phase18_runs(scope_revision)
                WHERE state = 'INCREMENTAL_RUNNING';

                CREATE TRIGGER IF NOT EXISTS phase18_runs_no_delete
                BEFORE DELETE ON phase18_runs
                BEGIN
                    SELECT RAISE(ABORT, 'phase18 runs are durable');
                END;

                CREATE TRIGGER IF NOT EXISTS phase18_terminal_runs_immutable
                BEFORE UPDATE ON phase18_runs
                WHEN OLD.state != 'INCREMENTAL_RUNNING'
                BEGIN
                    SELECT RAISE(ABORT, 'terminal phase18 runs are immutable');
                END;
                """
            )
            row = connection.execute(
                "SELECT value FROM phase18_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO phase18_meta(key, value) VALUES ('schema_version', ?)",
                    (str(PHASE18_SCHEMA_VERSION),),
                )
            elif row["value"] != str(PHASE18_SCHEMA_VERSION):
                raise Phase18IntegrityError("Unsupported Phase18 state schema version.")

    def begin_run(
        self,
        *,
        run_id: str,
        scope_revision: str,
        started_at: datetime,
        overlap_days: int = DEFAULT_OVERLAP_DAYS,
        baseline_days: int = DEFAULT_BASELINE_DAYS,
        max_recency_days: int = DEFAULT_MAX_RECENCY_DAYS,
        source_specific_search_period_days: int | None = None,
    ) -> IncrementalWindow:
        _validate_id(run_id, "run_id")
        _validate_id(scope_revision, "scope_revision")
        started_at = _ensure_utc(started_at)
        _validate_days(overlap_days, "overlap_days")
        _validate_days(baseline_days, "baseline_days")
        _validate_days(max_recency_days, "max_recency_days")
        if source_specific_search_period_days not in (None, 30):
            raise Phase18InputError("source_specific_search_period_days only accepts 30.")
        if overlap_days > max_recency_days:
            raise Phase18InputError("overlap_days cannot exceed max_recency_days.")
        if baseline_days > max_recency_days:
            raise Phase18InputError("baseline_days cannot exceed max_recency_days.")

        with self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM phase18_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if existing is not None:
                window = _window_from_row(existing)
                _validate_resume_window(
                    window,
                    scope_revision=scope_revision,
                    started_at=started_at,
                    overlap_days=overlap_days,
                    baseline_days=baseline_days,
                    max_recency_days=max_recency_days,
                )
                if (
                    source_specific_search_period_days is not None
                    and window.lookback_days != source_specific_search_period_days
                ):
                    raise Phase18IntegrityError(
                        "Saved Phase18 window is immutable and differs from the requested source period."
                    )
                return window

            other_running = connection.execute(
                """
                SELECT run_id FROM phase18_runs
                WHERE scope_revision = ? AND state = ?
                LIMIT 1
                """,
                (scope_revision, IncrementalRunState.RUNNING.value),
            ).fetchone()
            if other_running is not None:
                raise Phase18IntegrityError(
                    "Another Phase18 run is still RUNNING for this scope; resume it first."
                )

            previous = connection.execute(
                """
                SELECT completed_at FROM phase18_runs
                WHERE scope_revision = ? AND state = ?
                ORDER BY completed_at DESC, run_id DESC
                LIMIT 1
                """,
                (scope_revision, IncrementalRunState.COMPLETE.value),
            ).fetchone()

            previous_completed_at = (
                _datetime_from_text(previous["completed_at"]) if previous is not None else None
            )
            if previous_completed_at is None:
                lookback_days = baseline_days
                state = IncrementalRunState.RUNNING
            else:
                if started_at < previous_completed_at:
                    raise Phase18InputError(
                        "started_at cannot precede the previous completed Phase18 run."
                    )
                elapsed_days = math.ceil(
                    (started_at - previous_completed_at).total_seconds() / 86400
                )
                required_days = max(1, elapsed_days + overlap_days)
                if required_days > max_recency_days:
                    lookback_days = max_recency_days
                    state = IncrementalRunState.FULL_RECOVERY_REQUIRED
                else:
                    lookback_days = (
                        source_specific_search_period_days
                        if source_specific_search_period_days is not None
                        else required_days
                    )
                    state = IncrementalRunState.RUNNING

            try:
                connection.execute(
                    """
                    INSERT INTO phase18_runs(
                        run_id, scope_revision, strategy, state, started_at,
                        previous_completed_at, lookback_days, overlap_days,
                        baseline_days, max_recency_days
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        scope_revision,
                        PHASE18_STRATEGY,
                        state.value,
                        _datetime_to_text(started_at),
                        (
                            _datetime_to_text(previous_completed_at)
                            if previous_completed_at is not None
                            else None
                        ),
                        lookback_days,
                        overlap_days,
                        baseline_days,
                        max_recency_days,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if state is IncrementalRunState.RUNNING:
                    raise Phase18IntegrityError(
                        "Another Phase18 run became RUNNING for this scope; resume it first."
                    ) from exc
                raise Phase18IntegrityError("Could not persist Phase18 run state safely.") from exc

        return IncrementalWindow(
            run_id=run_id,
            scope_revision=scope_revision,
            state=state,
            started_at=started_at,
            previous_completed_at=previous_completed_at,
            lookback_days=lookback_days,
            overlap_days=overlap_days,
            baseline_days=baseline_days,
            max_recency_days=max_recency_days,
        )

    def load_window(self, run_id: str) -> IncrementalWindow:
        _validate_id(run_id, "run_id")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM phase18_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if row is None:
            raise Phase18InputError("Unknown Phase18 run_id.")
        return _window_from_row(row)

    def finalize_run(
        self,
        *,
        run_id: str,
        expected_partitions: Sequence[IncrementalPartitionExpectation],
        completed_at: datetime,
    ) -> IncrementalRunResult:
        _validate_id(run_id, "run_id")
        completed_at = _ensure_utc(completed_at)
        expectations = _normalize_expectations(expected_partitions)

        with self._connect() as connection:
            run_row = connection.execute(
                "SELECT * FROM phase18_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run_row is None:
                raise Phase18InputError("Phase18 run must be started before finalization.")
            window = _window_from_row(run_row)
            if window.state is IncrementalRunState.FULL_RECOVERY_REQUIRED:
                raise Phase18IntegrityError(
                    "This run requires FULL_RECOVERY and cannot be finalized as incremental."
                )
            if completed_at < window.started_at:
                raise Phase18InputError("completed_at cannot precede started_at.")

            _verify_expected_snapshots(
                connection,
                run_id=run_id,
                scope_revision=window.scope_revision,
                expectations=expectations,
            )
            current_rows = connection.execute(
                """
                SELECT o.*
                FROM observations AS o
                JOIN snapshots AS s
                  ON s.run_id = o.run_id
                 AND s.query_id = o.query_id
                 AND s.partition_id = o.partition_id
                WHERE o.run_id = ? AND s.scope_revision = ?
                ORDER BY o.observation_id
                """,
                (run_id, window.scope_revision),
            ).fetchall()

            if window.previous_completed_at is None:
                previous_rows: Sequence[sqlite3.Row] = ()
                previous_contract = None
            else:
                previous_rows = connection.execute(
                    """
                    SELECT o.*
                    FROM observations AS o
                    JOIN snapshots AS s
                      ON s.run_id = o.run_id
                     AND s.query_id = o.query_id
                     AND s.partition_id = o.partition_id
                    JOIN phase18_runs AS r
                      ON r.run_id = o.run_id
                    WHERE r.scope_revision = ?
                      AND r.state = ?
                      AND r.completed_at <= ?
                      AND s.scope_revision = r.scope_revision
                    ORDER BY o.observation_id
                    """,
                    (
                        window.scope_revision,
                        IncrementalRunState.COMPLETE.value,
                        _datetime_to_text(window.previous_completed_at),
                    ),
                ).fetchall()
                previous_contract = connection.execute(
                    """
                    SELECT expected_partitions_ref
                    FROM phase18_runs
                    WHERE scope_revision = ? AND state = ? AND completed_at = ?
                    ORDER BY run_id DESC
                    LIMIT 1
                    """,
                    (
                        window.scope_revision,
                        IncrementalRunState.COMPLETE.value,
                        _datetime_to_text(window.previous_completed_at),
                    ),
                ).fetchone()

            expected_ref = _expectations_ref(expectations)
            if (
                previous_contract is not None
                and previous_contract["expected_partitions_ref"] != expected_ref
            ):
                raise Phase18IntegrityError(
                    "Incremental partition contract changed; use a new scope_revision "
                    "or FULL_RECOVERY."
                )

            result = _build_result(
                window=window,
                current_rows=current_rows,
                previous_rows=previous_rows,
                expectations=expectations,
                completed_at=completed_at,
            )

            if run_row["state"] == IncrementalRunState.COMPLETE.value:
                _assert_completed_row_matches(run_row, result)
                return result
            if run_row["state"] != IncrementalRunState.RUNNING.value:
                raise Phase18IntegrityError("Phase18 run has an unsupported persisted state.")

            connection.execute(
                """
                UPDATE phase18_runs
                SET state = ?,
                    expected_partitions_ref = ?,
                    candidate_ids_ref = ?,
                    unchanged_ids_ref = ?,
                    current_unique_id_count = ?,
                    candidate_count = ?,
                    new_count = ?,
                    changed_count = ?,
                    unchanged_count = ?,
                    duplicate_observation_count = ?,
                    output_digest = ?,
                    completed_at = ?
                WHERE run_id = ?
                """,
                (
                    IncrementalRunState.COMPLETE.value,
                    result.expected_partitions_ref,
                    result.candidate_ids_ref,
                    result.unchanged_ids_ref,
                    result.current_unique_id_count,
                    result.candidate_count,
                    result.new_count,
                    result.changed_count,
                    result.unchanged_count,
                    result.duplicate_observation_count,
                    result.output_digest,
                    _datetime_to_text(completed_at),
                    run_id,
                ),
            )
        return result


def apply_incremental_window(base_url: str, window: IncrementalWindow) -> str:
    if window.requires_full_recovery:
        raise Phase18InputError("FULL_RECOVERY_REQUIRED run has no incremental search URL.")
    if not _is_hh_search_url(base_url):
        raise Phase18InputError("base_url must be an accepted HH search surface.")

    parsed = urlparse(base_url)
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise Phase18InputError("base_url must not contain userinfo or fragments.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise Phase18InputError("base_url contains an invalid port.") from exc
    if port not in {None, 443}:
        raise Phase18InputError("base_url must use the default HTTPS port.")
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    if any(key.lower() == "page" for key, _ in pairs):
        raise Phase18InputError("base_url must not pin a page; Phase5 owns pagination.")

    order_values = [value for key, value in pairs if key == "order_by"]
    if order_values != [PHASE18_ORDER_BY]:
        raise Phase18InputError(
            "Phase18 requires the accepted newest-first order_by=publication_time surface."
        )
    if sum(1 for key, _ in pairs if key == "search_period") > 1:
        raise Phase18InputError("base_url contains duplicate search_period parameters.")

    rewritten: list[tuple[str, str]] = [
        (key, value) for key, value in pairs if key != "search_period"
    ]
    rewritten.append(("search_period", str(window.lookback_days)))
    return urlunparse(
        (
            "https",
            (parsed.hostname or "").lower(),
            parsed.path,
            "",
            urlencode(rewritten, doseq=True),
            "",
        )
    )


def verify_retrieval_run(
    retrieval_store: SQLiteRetrievalStore,
    *,
    run_id: str,
    scope_revision: str,
    expected_partitions: Sequence[IncrementalPartitionExpectation],
) -> None:
    _validate_id(run_id, "run_id")
    _validate_id(scope_revision, "scope_revision")
    expectations = _normalize_expectations(expected_partitions)
    with sqlite3.connect(retrieval_store.path) as connection:
        connection.row_factory = sqlite3.Row
        _verify_expected_snapshots(
            connection,
            run_id=run_id,
            scope_revision=scope_revision,
            expectations=expectations,
        )


def downstream_fingerprint(card: RawVacancyCard) -> str:
    payload = {
        "vacancy_id": card.vacancy_id,
        "title": card.title,
        "company_name": card.company_name,
        "company_id": card.company_id,
        "area": card.area,
        "exact_url": card.exact_url,
        "work_format": card.work_format,
        "salary": card.salary,
        "published_at": (
            _datetime_to_text(card.published_at) if card.published_at is not None else None
        ),
        "updated_at": (
            _datetime_to_text(card.updated_at) if card.updated_at is not None else None
        ),
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def unique_run_cards(
    retrieval_store: SQLiteRetrievalStore,
    *,
    run_id: str,
    scope_revision: str | None = None,
) -> tuple[RawVacancyCard, ...]:
    _validate_id(run_id, "run_id")
    if scope_revision is not None:
        _validate_id(scope_revision, "scope_revision")
    with sqlite3.connect(retrieval_store.path) as connection:
        connection.row_factory = sqlite3.Row
        query = """
            SELECT o.*
            FROM observations AS o
            JOIN snapshots AS s
              ON s.run_id = o.run_id
             AND s.query_id = o.query_id
             AND s.partition_id = o.partition_id
            WHERE o.run_id = ?
        """
        values: list[str] = [run_id]
        if scope_revision is not None:
            query += " AND s.scope_revision = ?"
            values.append(scope_revision)
        query += " ORDER BY o.observation_id"
        rows = connection.execute(query, values).fetchall()
    cards: dict[str, RawVacancyCard] = {}
    for row in rows:
        cards[row["vacancy_id"]] = _card_from_observation_row(row)
    return tuple(cards[key] for key in _sorted_ids(cards))


def _build_result(
    *,
    window: IncrementalWindow,
    current_rows: Sequence[sqlite3.Row],
    previous_rows: Sequence[sqlite3.Row],
    expectations: tuple[IncrementalPartitionExpectation, ...],
    completed_at: datetime,
) -> IncrementalRunResult:
    current_by_id: dict[str, RawVacancyCard] = {}
    for row in current_rows:
        current_by_id[row["vacancy_id"]] = _card_from_observation_row(row)
    previous_by_id: dict[str, RawVacancyCard] = {}
    for row in previous_rows:
        previous_by_id[row["vacancy_id"]] = _card_from_observation_row(row)

    candidates: list[IncrementalCandidate] = []
    unchanged_ids: list[str] = []
    new_count = 0
    changed_count = 0
    for vacancy_id in _sorted_ids(current_by_id):
        current = current_by_id[vacancy_id]
        current_fp = downstream_fingerprint(current)
        previous = previous_by_id.get(vacancy_id)
        if previous is None:
            disposition = IncrementalDisposition.NEW
            previous_fp = None
            new_count += 1
        else:
            previous_fp = downstream_fingerprint(previous)
            if current_fp == previous_fp:
                unchanged_ids.append(vacancy_id)
                continue
            disposition = IncrementalDisposition.CHANGED
            changed_count += 1
        candidates.append(
            IncrementalCandidate(
                vacancy_id=vacancy_id,
                disposition=disposition,
                current_fingerprint=current_fp,
                previous_fingerprint=previous_fp,
            )
        )

    candidate_ids = [candidate.vacancy_id for candidate in candidates]
    candidate_ids_ref = _ids_ref(candidate_ids)
    unchanged_ids_ref = _ids_ref(unchanged_ids)
    expected_ref = _expectations_ref(expectations)
    duplicate_observation_count = len(current_rows) - len(current_by_id)
    output_payload = {
        "run_id": window.run_id,
        "scope_revision": window.scope_revision,
        "strategy": PHASE18_STRATEGY,
        "expected_partitions_ref": expected_ref,
        "candidate_ids_ref": candidate_ids_ref,
        "unchanged_ids_ref": unchanged_ids_ref,
        "current_unique_id_count": len(current_by_id),
        "candidate_count": len(candidates),
        "new_count": new_count,
        "changed_count": changed_count,
        "unchanged_count": len(unchanged_ids),
        "duplicate_observation_count": duplicate_observation_count,
        "candidate_fingerprints": [
            (
                candidate.vacancy_id,
                candidate.disposition.value,
                candidate.current_fingerprint,
                candidate.previous_fingerprint,
            )
            for candidate in candidates
        ],
    }
    output_digest = _digest_json(output_payload)
    return IncrementalRunResult(
        run_id=window.run_id,
        scope_revision=window.scope_revision,
        completed_at=completed_at,
        current_unique_id_count=len(current_by_id),
        candidate_count=len(candidates),
        new_count=new_count,
        changed_count=changed_count,
        unchanged_count=len(unchanged_ids),
        duplicate_observation_count=duplicate_observation_count,
        candidate_ids_ref=candidate_ids_ref,
        unchanged_ids_ref=unchanged_ids_ref,
        expected_partitions_ref=expected_ref,
        output_digest=output_digest,
        candidates=tuple(candidates),
    )


def _verify_expected_snapshots(
    connection: sqlite3.Connection,
    *,
    run_id: str,
    scope_revision: str,
    expectations: tuple[IncrementalPartitionExpectation, ...],
) -> None:
    rows = connection.execute(
        """
        SELECT query_id, partition_id, scope_revision
        FROM snapshots
        WHERE run_id = ?
        ORDER BY query_id, partition_id
        """,
        (run_id,),
    ).fetchall()
    actual = {(row["query_id"], row["partition_id"]) for row in rows}
    expected = {(item.query_id, item.partition_id) for item in expectations}
    if actual != expected:
        raise Phase18IntegrityError(
            "Phase18 expected-partition set disagrees with persisted retrieval snapshots."
        )
    if any(row["scope_revision"] != scope_revision for row in rows):
        raise Phase18IntegrityError("Phase18 snapshot scope_revision drifted.")

    for item in expectations:
        row = connection.execute(
            """
            SELECT last_completed_page
            FROM checkpoints
            WHERE run_id = ? AND query_id = ? AND partition_id = ?
            """,
            (run_id, item.query_id, item.partition_id),
        ).fetchone()
        if row is None or int(row["last_completed_page"]) != item.max_page:
            raise Phase18IntegrityError(
                "Phase18 partition is incomplete; resume the existing Phase5 checkpoint."
            )


def _normalize_expectations(
    values: Sequence[IncrementalPartitionExpectation],
) -> tuple[IncrementalPartitionExpectation, ...]:
    if not values:
        raise Phase18InputError("At least one expected partition is required.")
    normalized: list[IncrementalPartitionExpectation] = []
    seen: set[tuple[str, str]] = set()
    for item in values:
        if not isinstance(item, IncrementalPartitionExpectation):
            raise Phase18InputError("expected_partitions contains an invalid value.")
        _validate_id(item.query_id, "query_id")
        _validate_id(item.partition_id, "partition_id")
        if (
            isinstance(item.max_page, bool)
            or not isinstance(item.max_page, int)
            or item.max_page < 0
            or item.max_page > MAX_PHASE5_PAGE_INDEX
        ):
            raise Phase18InputError("expected partition max_page is outside the bounded cap.")
        identity = (item.query_id, item.partition_id)
        if identity in seen:
            raise Phase18InputError("expected_partitions contains duplicate identities.")
        seen.add(identity)
        normalized.append(item)
    return tuple(sorted(normalized, key=lambda item: (item.query_id, item.partition_id)))


def _window_from_row(row: sqlite3.Row) -> IncrementalWindow:
    try:
        state = IncrementalRunState(row["state"])
    except ValueError as exc:
        raise Phase18IntegrityError("Persisted Phase18 run state is invalid.") from exc
    if row["strategy"] != PHASE18_STRATEGY:
        raise Phase18IntegrityError("Persisted Phase18 strategy is unsupported.")
    return IncrementalWindow(
        run_id=row["run_id"],
        scope_revision=row["scope_revision"],
        state=state,
        started_at=_datetime_from_text(row["started_at"]),
        previous_completed_at=(
            _datetime_from_text(row["previous_completed_at"])
            if row["previous_completed_at"]
            else None
        ),
        lookback_days=int(row["lookback_days"]),
        overlap_days=int(row["overlap_days"]),
        baseline_days=int(row["baseline_days"]),
        max_recency_days=int(row["max_recency_days"]),
    )


def _validate_resume_window(
    window: IncrementalWindow,
    *,
    scope_revision: str,
    started_at: datetime,
    overlap_days: int,
    baseline_days: int,
    max_recency_days: int,
) -> None:
    if (
        window.scope_revision != scope_revision
        or window.started_at != started_at
        or window.overlap_days != overlap_days
        or window.baseline_days != baseline_days
        or window.max_recency_days != max_recency_days
    ):
        raise Phase18IntegrityError(
            "Resume parameters disagree with the durable Phase18 run window."
        )


def _assert_completed_row_matches(
    row: sqlite3.Row, result: IncrementalRunResult
) -> None:
    expected = {
        "expected_partitions_ref": result.expected_partitions_ref,
        "candidate_ids_ref": result.candidate_ids_ref,
        "unchanged_ids_ref": result.unchanged_ids_ref,
        "current_unique_id_count": result.current_unique_id_count,
        "candidate_count": result.candidate_count,
        "new_count": result.new_count,
        "changed_count": result.changed_count,
        "unchanged_count": result.unchanged_count,
        "duplicate_observation_count": result.duplicate_observation_count,
        "output_digest": result.output_digest,
        "completed_at": _datetime_to_text(result.completed_at),
    }
    for key, value in expected.items():
        if row[key] != value:
            raise Phase18IntegrityError(
                f"Completed Phase18 run changed on read-back: {key}."
            )


def _card_from_observation_row(row: sqlite3.Row) -> RawVacancyCard:
    try:
        source_query_ids = json.loads(row["source_query_ids"])
    except (json.JSONDecodeError, TypeError) as exc:
        raise Phase18IntegrityError("Stored source_query_ids are malformed.") from exc
    if not isinstance(source_query_ids, list) or not all(
        isinstance(item, str) for item in source_query_ids
    ):
        raise Phase18IntegrityError("Stored source_query_ids are malformed.")
    return RawVacancyCard(
        vacancy_id=row["vacancy_id"],
        title=row["title"],
        company_name=row["company_name"],
        area=row["area"],
        exact_url=row["exact_url"],
        retrieved_at=_datetime_from_text(row["observed_at"]),
        source_query_ids=tuple(source_query_ids),
        transport=row["transport"],
        company_id=row["company_id"],
        work_format=row["work_format"],
        salary=row["salary"],
        published_at=(
            _datetime_from_text(row["published_at"]) if row["published_at"] else None
        ),
        updated_at=(
            _datetime_from_text(row["updated_at"]) if row["updated_at"] else None
        ),
    )


def _expectations_ref(
    expectations: Sequence[IncrementalPartitionExpectation],
) -> str:
    payload = [
        {
            "query_id": item.query_id,
            "partition_id": item.partition_id,
            "max_page": item.max_page,
        }
        for item in expectations
    ]
    return _digest_json(payload)


def _ids_ref(ids: Sequence[str]) -> str:
    payload = "\n".join(ids).encode("ascii", errors="strict")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _sorted_ids(mapping_or_ids: object) -> list[str]:
    if isinstance(mapping_or_ids, dict):
        values = list(mapping_or_ids.keys())
    else:
        values = list(mapping_or_ids)  # type: ignore[arg-type]
    if all(isinstance(value, str) and value.isdigit() for value in values):
        return sorted(values, key=int)
    raise Phase18IntegrityError("Vacancy IDs must remain numeric.")


def _digest_json(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _validate_id(value: str, label: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise Phase18InputError(f"{label} must be a short safe identifier.")
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
    if any(char not in allowed for char in value):
        raise Phase18InputError(f"{label} must be a short safe identifier.")


def _validate_days(value: int, label: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
        or value > _MAX_SAFE_DAYS
    ):
        raise Phase18InputError(f"{label} must be an integer from 1 to {_MAX_SAFE_DAYS}.")


def _ensure_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise Phase18InputError("Phase18 datetimes must be timezone-aware.")
    return value.astimezone(UTC)


def _datetime_to_text(value: datetime) -> str:
    return _ensure_utc(value).isoformat().replace("+00:00", "Z")


def _datetime_from_text(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise Phase18IntegrityError("Persisted Phase18 datetime is malformed.") from exc
    if parsed.tzinfo is None:
        raise Phase18IntegrityError("Persisted Phase18 datetime is not timezone-aware.")
    return parsed.astimezone(UTC)


def _parse_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Phase18InputError("Timestamp must be ISO-8601.") from exc
    if parsed.tzinfo is None:
        raise Phase18InputError("Timestamp must include a timezone.")
    return parsed.astimezone(UTC)


def _parse_expectation(value: str) -> IncrementalPartitionExpectation:
    parts = value.split(":")
    if len(parts) != 3:
        raise argparse.ArgumentTypeError(
            "partition must be QUERY_ID:PARTITION_ID:MAX_PAGE"
        )
    try:
        max_page = int(parts[2])
    except ValueError as exc:
        raise argparse.ArgumentTypeError("partition MAX_PAGE must be an integer") from exc
    return IncrementalPartitionExpectation(parts[0], parts[1], max_page)


def _store_from_path(path: str) -> Phase18IncrementalStore:
    return Phase18IncrementalStore(SQLiteRetrievalStore(Path(path)))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local-only Phase18 bounded incremental state helper."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan = subparsers.add_parser("plan")
    plan.add_argument("--db", required=True)
    plan.add_argument("--run-id", required=True)
    plan.add_argument("--scope-revision", required=True)
    plan.add_argument("--started-at", required=True)
    plan.add_argument("--overlap-days", type=int, default=DEFAULT_OVERLAP_DAYS)
    plan.add_argument("--baseline-days", type=int, default=DEFAULT_BASELINE_DAYS)
    plan.add_argument("--max-recency-days", type=int, default=DEFAULT_MAX_RECENCY_DAYS)

    window_url = subparsers.add_parser("window-url")
    window_url.add_argument("--db", required=True)
    window_url.add_argument("--run-id", required=True)
    window_url.add_argument("--base-url", required=True)

    finalize = subparsers.add_parser("finalize")
    finalize.add_argument("--db", required=True)
    finalize.add_argument("--run-id", required=True)
    finalize.add_argument("--completed-at", required=True)
    finalize.add_argument(
        "--partition",
        action="append",
        required=True,
        type=_parse_expectation,
        help="QUERY_ID:PARTITION_ID:MAX_PAGE",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    store = _store_from_path(args.db)
    try:
        if args.command == "plan":
            window = store.begin_run(
                run_id=args.run_id,
                scope_revision=args.scope_revision,
                started_at=_parse_datetime(args.started_at),
                overlap_days=args.overlap_days,
                baseline_days=args.baseline_days,
                max_recency_days=args.max_recency_days,
            )
            print(json.dumps(window.as_dict(), ensure_ascii=False, sort_keys=True))
            return 2 if window.requires_full_recovery else 0
        if args.command == "window-url":
            window = store.load_window(args.run_id)
            print(apply_incremental_window(args.base_url, window))
            return 0
        if args.command == "finalize":
            result = store.finalize_run(
                run_id=args.run_id,
                expected_partitions=args.partition,
                completed_at=_parse_datetime(args.completed_at),
            )
            print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
            return 0
    except (Phase18InputError, Phase18IntegrityError) as exc:
        parser.exit(2, f"Phase18 failed closed: {exc}\n")
    raise AssertionError("unreachable")


if __name__ == "__main__":
    raise SystemExit(main())
