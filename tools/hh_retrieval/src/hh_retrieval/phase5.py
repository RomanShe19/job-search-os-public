from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .contracts import (
    Checkpoint,
    FailureKind,
    PageCompletion,
    ParsedSearchPage,
    QueryCompletion,
    RawVacancyCard,
    SearchRequest,
)
from .phase2 import _is_hh_search_url
from .phase3 import (
    DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    Phase3InputError,
    TransportAFetchOutcome,
    _validate_delay,
    build_page_url,
)
from .runtime import is_allowed_hh_host

_SCHEMA_VERSION = 1
_SAFE_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_MAX_ID_CHARS = 128
_ALLOWED_TRANSPORTS = frozenset({"transport_a", "transport_b", "manual_browser_html"})
MAX_PHASE5_PAGE_INDEX = 9


class Phase5Error(RuntimeError):
    """Base error for local Phase 5 state/runner failures."""


class Phase5InputError(ValueError):
    """Raised when Phase 5 receives unsafe or inconsistent input."""


class FingerprintMismatch(Phase5Error):
    """Raised when a resume attempt does not match the original snapshot fingerprint."""


class StoreIntegrityError(Phase5Error):
    """Raised when immutable observations/checkpoint state disagree."""


class ObservationConflictError(StoreIntegrityError):
    """Raised when one snapshot contains conflicting content for the same vacancy ID."""


class PageFetcher(Protocol):
    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome: ...


@dataclass(frozen=True, slots=True)
class Phase5RunResult:
    completion: QueryCompletion
    failure: FailureKind | None
    run_id: str
    query_id: str
    partition_id: str
    query_fingerprint: str
    resumed_from_page: int
    last_completed_page: int | None
    pages_fetched: tuple[int, ...]
    seen_id_count: int
    checkpoint: Checkpoint | None


class SQLiteRetrievalStore:
    """Local immutable observations plus derived current/checkpoint state."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        _validate_store_path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS snapshots (
                    run_id TEXT NOT NULL,
                    query_id TEXT NOT NULL,
                    partition_id TEXT NOT NULL,
                    scope_revision TEXT NOT NULL,
                    query_fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, query_id, partition_id)
                );

                CREATE TABLE IF NOT EXISTS observations (
                    observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    query_id TEXT NOT NULL,
                    partition_id TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    vacancy_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    company_name TEXT NOT NULL,
                    company_id TEXT,
                    area TEXT NOT NULL,
                    exact_url TEXT NOT NULL,
                    work_format TEXT,
                    salary TEXT,
                    published_at TEXT,
                    updated_at TEXT,
                    source_query_ids TEXT NOT NULL,
                    transport TEXT NOT NULL,
                    UNIQUE (run_id, query_id, partition_id, vacancy_id),
                    FOREIGN KEY (run_id, query_id, partition_id)
                        REFERENCES snapshots(run_id, query_id, partition_id)
                );

                CREATE TABLE IF NOT EXISTS current_vacancies (
                    vacancy_id TEXT PRIMARY KEY,
                    source_run_id TEXT NOT NULL,
                    source_query_id TEXT NOT NULL,
                    source_partition_id TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    title TEXT NOT NULL,
                    company_name TEXT NOT NULL,
                    company_id TEXT,
                    area TEXT NOT NULL,
                    exact_url TEXT NOT NULL,
                    work_format TEXT,
                    salary TEXT,
                    published_at TEXT,
                    updated_at TEXT,
                    source_query_ids TEXT NOT NULL,
                    transport TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS page_commits (
                    run_id TEXT NOT NULL,
                    query_id TEXT NOT NULL,
                    partition_id TEXT NOT NULL,
                    page_index INTEGER NOT NULL CHECK(page_index >= 0),
                    card_count INTEGER NOT NULL CHECK(card_count >= 0),
                    seen_ids_ref TEXT NOT NULL,
                    committed_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, query_id, partition_id, page_index),
                    FOREIGN KEY (run_id, query_id, partition_id)
                        REFERENCES snapshots(run_id, query_id, partition_id)
                );

                CREATE TABLE IF NOT EXISTS checkpoints (
                    run_id TEXT NOT NULL,
                    query_id TEXT NOT NULL,
                    partition_id TEXT NOT NULL,
                    scope_revision TEXT NOT NULL,
                    query_fingerprint TEXT NOT NULL,
                    last_completed_page INTEGER NOT NULL CHECK(last_completed_page >= 0),
                    seen_ids_ref TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, query_id, partition_id),
                    FOREIGN KEY (run_id, query_id, partition_id)
                        REFERENCES snapshots(run_id, query_id, partition_id)
                );

                CREATE TRIGGER IF NOT EXISTS observations_immutable_update
                BEFORE UPDATE ON observations
                BEGIN
                    SELECT RAISE(ABORT, 'observations are immutable');
                END;

                CREATE TRIGGER IF NOT EXISTS observations_immutable_delete
                BEFORE DELETE ON observations
                BEGIN
                    SELECT RAISE(ABORT, 'observations are immutable');
                END;

                CREATE TRIGGER IF NOT EXISTS page_commits_immutable_update
                BEFORE UPDATE ON page_commits
                BEGIN
                    SELECT RAISE(ABORT, 'page commits are immutable');
                END;

                CREATE TRIGGER IF NOT EXISTS page_commits_immutable_delete
                BEFORE DELETE ON page_commits
                BEGIN
                    SELECT RAISE(ABORT, 'page commits are immutable');
                END;
                """
            )
            row = connection.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?)",
                    (str(_SCHEMA_VERSION),),
                )
            elif row["value"] != str(_SCHEMA_VERSION):
                raise StoreIntegrityError("Unsupported Phase 5 store schema version.")

    def register_snapshot(
        self,
        *,
        run_id: str,
        query_id: str,
        partition_id: str,
        scope_revision: str,
        query_fingerprint: str,
        created_at: datetime,
    ) -> None:
        _validate_identity(run_id, "run_id")
        _validate_identity(query_id, "query_id")
        _validate_identity(partition_id, "partition_id")
        _validate_identity(scope_revision, "scope_revision")
        _validate_digest(query_fingerprint, "query_fingerprint")
        created_text = _datetime_to_text(created_at)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT scope_revision, query_fingerprint
                FROM snapshots
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                """,
                (run_id, query_id, partition_id),
            ).fetchone()
            if row is None:
                connection.execute(
                    """
                    INSERT INTO snapshots(
                        run_id, query_id, partition_id, scope_revision,
                        query_fingerprint, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        query_id,
                        partition_id,
                        scope_revision,
                        query_fingerprint,
                        created_text,
                    ),
                )
                return
            if (
                row["scope_revision"] != scope_revision
                or row["query_fingerprint"] != query_fingerprint
            ):
                raise FingerprintMismatch(
                    "Existing snapshot identity does not match scope/query/sorting fingerprint."
                )

    def load_checkpoint(
        self, *, run_id: str, query_id: str, partition_id: str
    ) -> Checkpoint | None:
        with self._connect() as connection:
            snapshot_row = connection.execute(
                """
                SELECT scope_revision, query_fingerprint
                FROM snapshots
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                """,
                (run_id, query_id, partition_id),
            ).fetchone()
            checkpoint_row = connection.execute(
                """
                SELECT run_id, scope_revision, query_id, partition_id,
                       query_fingerprint, last_completed_page, seen_ids_ref, updated_at
                FROM checkpoints
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                """,
                (run_id, query_id, partition_id),
            ).fetchone()
            page_rows = connection.execute(
                """
                SELECT page_index, seen_ids_ref
                FROM page_commits
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                ORDER BY page_index
                """,
                (run_id, query_id, partition_id),
            ).fetchall()
            expected_seen_ref = _seen_ids_ref_from_connection(
                connection,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
            )

        if checkpoint_row is None:
            if page_rows:
                raise StoreIntegrityError("Immutable page-commit ledger exists without checkpoint.")
            return None
        if snapshot_row is None:
            raise StoreIntegrityError("Checkpoint exists without its snapshot identity.")
        if (
            checkpoint_row["scope_revision"] != snapshot_row["scope_revision"]
            or checkpoint_row["query_fingerprint"] != snapshot_row["query_fingerprint"]
        ):
            raise StoreIntegrityError("Checkpoint fingerprint disagrees with snapshot identity.")

        page_indices = [int(row["page_index"]) for row in page_rows]
        expected_indices = list(range(len(page_indices)))
        if page_indices != expected_indices:
            raise StoreIntegrityError("Immutable page-commit ledger is non-contiguous.")
        last_page = int(checkpoint_row["last_completed_page"])
        if not page_rows or page_indices[-1] != last_page:
            raise StoreIntegrityError("Checkpoint last page disagrees with immutable page-commit ledger.")
        if page_rows[-1]["seen_ids_ref"] != checkpoint_row["seen_ids_ref"]:
            raise StoreIntegrityError("Checkpoint seen-ID reference disagrees with page-commit ledger.")
        if checkpoint_row["seen_ids_ref"] != expected_seen_ref:
            raise StoreIntegrityError(
                "Checkpoint seen-ID reference does not match immutable observations."
            )

        return Checkpoint(
            run_id=checkpoint_row["run_id"],
            scope_revision=checkpoint_row["scope_revision"],
            query_id=checkpoint_row["query_id"],
            partition_id=checkpoint_row["partition_id"],
            query_fingerprint=checkpoint_row["query_fingerprint"],
            last_completed_page=last_page,
            seen_ids_ref=checkpoint_row["seen_ids_ref"],
            updated_at=_datetime_from_text(checkpoint_row["updated_at"]),
        )

    def commit_page(
        self,
        *,
        run_id: str,
        scope_revision: str,
        query_fingerprint: str,
        page: ParsedSearchPage,
        committed_at: datetime,
    ) -> Checkpoint:
        if page.completion is not PageCompletion.OK or page.failure is not None:
            raise Phase5InputError("Only successful parsed pages may be committed.")
        request = page.request
        for card in page.cards:
            _validate_card_for_request(card, request=request)
        committed_text = _datetime_to_text(committed_at)

        with self._connect() as connection:
            snapshot = connection.execute(
                """
                SELECT scope_revision, query_fingerprint
                FROM snapshots
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                """,
                (run_id, request.query_id, request.partition_id),
            ).fetchone()
            if snapshot is None:
                raise StoreIntegrityError("Snapshot must be registered before page commit.")
            if (
                snapshot["scope_revision"] != scope_revision
                or snapshot["query_fingerprint"] != query_fingerprint
            ):
                raise FingerprintMismatch("Page commit fingerprint does not match snapshot.")

            page_rows = connection.execute(
                """
                SELECT page_index FROM page_commits
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                ORDER BY page_index
                """,
                (run_id, request.query_id, request.partition_id),
            ).fetchall()
            checkpoint_row = connection.execute(
                """
                SELECT last_completed_page FROM checkpoints
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                """,
                (run_id, request.query_id, request.partition_id),
            ).fetchone()
            page_indices = [int(row["page_index"]) for row in page_rows]
            if page_indices != list(range(len(page_indices))):
                raise StoreIntegrityError("Immutable page-commit ledger is non-contiguous.")
            if bool(page_rows) != bool(checkpoint_row):
                raise StoreIntegrityError("Checkpoint/page-commit presence is inconsistent.")
            if checkpoint_row is not None and int(checkpoint_row["last_completed_page"]) != page_indices[-1]:
                raise StoreIntegrityError("Checkpoint last page disagrees with page-commit ledger.")
            expected_page = len(page_indices)
            if request.page_index != expected_page:
                raise StoreIntegrityError(
                    f"Page commit must be contiguous: expected {expected_page}, got {request.page_index}."
                )

            for card in page.cards:
                self._append_observation_in_transaction(
                    connection,
                    run_id=run_id,
                    query_id=request.query_id,
                    partition_id=request.partition_id,
                    card=card,
                )

            seen_ref = _seen_ids_ref_from_connection(
                connection,
                run_id=run_id,
                query_id=request.query_id,
                partition_id=request.partition_id,
            )
            connection.execute(
                """
                INSERT INTO page_commits(
                    run_id, query_id, partition_id, page_index,
                    card_count, seen_ids_ref, committed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    request.query_id,
                    request.partition_id,
                    request.page_index,
                    len(page.cards),
                    seen_ref,
                    committed_text,
                ),
            )
            connection.execute(
                """
                INSERT INTO checkpoints(
                    run_id, query_id, partition_id, scope_revision, query_fingerprint,
                    last_completed_page, seen_ids_ref, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, query_id, partition_id) DO UPDATE SET
                    scope_revision = excluded.scope_revision,
                    query_fingerprint = excluded.query_fingerprint,
                    last_completed_page = excluded.last_completed_page,
                    seen_ids_ref = excluded.seen_ids_ref,
                    updated_at = excluded.updated_at
                """,
                (
                    run_id,
                    request.query_id,
                    request.partition_id,
                    scope_revision,
                    query_fingerprint,
                    request.page_index,
                    seen_ref,
                    committed_text,
                ),
            )

        return Checkpoint(
            run_id=run_id,
            scope_revision=scope_revision,
            query_id=request.query_id,
            partition_id=request.partition_id,
            query_fingerprint=query_fingerprint,
            last_completed_page=request.page_index,
            seen_ids_ref=seen_ref,
            updated_at=_datetime_from_text(committed_text),
        )

    def _append_observation_in_transaction(
        self,
        connection: sqlite3.Connection,
        *,
        run_id: str,
        query_id: str,
        partition_id: str,
        card: RawVacancyCard,
    ) -> None:
        existing = connection.execute(
            """
            SELECT title, company_name, company_id, area, exact_url, work_format,
                   salary, published_at, updated_at, source_query_ids, transport
            FROM observations
            WHERE run_id = ? AND query_id = ? AND partition_id = ? AND vacancy_id = ?
            """,
            (run_id, query_id, partition_id, card.vacancy_id),
        ).fetchone()
        payload = _card_content_payload(card)
        if existing is not None:
            # Retrieval transport is provenance, not vacancy content. A duplicate
            # vacancy may legitimately cross from Transport A to the browser fallback
            # while the immutable first observation remains the canonical row.
            if _row_content_payload(existing)[:-1] != payload[:-1]:
                raise ObservationConflictError(
                    "Conflicting content for one vacancy inside the same snapshot."
                )
            return

        observed_at = _datetime_to_text(card.retrieved_at)
        source_query_ids = json.dumps(
            list(card.source_query_ids), ensure_ascii=False, separators=(",", ":")
        )
        connection.execute(
            """
            INSERT INTO observations(
                run_id, query_id, partition_id, observed_at, vacancy_id, title,
                company_name, company_id, area, exact_url, work_format, salary,
                published_at, updated_at, source_query_ids, transport
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                query_id,
                partition_id,
                observed_at,
                card.vacancy_id,
                card.title,
                card.company_name,
                card.company_id,
                card.area,
                card.exact_url,
                card.work_format,
                card.salary,
                _optional_datetime_to_text(card.published_at),
                _optional_datetime_to_text(card.updated_at),
                source_query_ids,
                card.transport,
            ),
        )
        current = connection.execute(
            "SELECT observed_at FROM current_vacancies WHERE vacancy_id = ?",
            (card.vacancy_id,),
        ).fetchone()
        if current is None or observed_at >= current["observed_at"]:
            connection.execute(
                """
                INSERT INTO current_vacancies(
                    vacancy_id, source_run_id, source_query_id, source_partition_id,
                    observed_at, title, company_name, company_id, area, exact_url,
                    work_format, salary, published_at, updated_at, source_query_ids, transport
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(vacancy_id) DO UPDATE SET
                    source_run_id = excluded.source_run_id,
                    source_query_id = excluded.source_query_id,
                    source_partition_id = excluded.source_partition_id,
                    observed_at = excluded.observed_at,
                    title = excluded.title,
                    company_name = excluded.company_name,
                    company_id = excluded.company_id,
                    area = excluded.area,
                    exact_url = excluded.exact_url,
                    work_format = excluded.work_format,
                    salary = excluded.salary,
                    published_at = excluded.published_at,
                    updated_at = excluded.updated_at,
                    source_query_ids = excluded.source_query_ids,
                    transport = excluded.transport
                """,
                (
                    card.vacancy_id,
                    run_id,
                    query_id,
                    partition_id,
                    observed_at,
                    card.title,
                    card.company_name,
                    card.company_id,
                    card.area,
                    card.exact_url,
                    card.work_format,
                    card.salary,
                    _optional_datetime_to_text(card.published_at),
                    _optional_datetime_to_text(card.updated_at),
                    source_query_ids,
                    card.transport,
                ),
            )

    def current(self, vacancy_id: str) -> RawVacancyCard | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM current_vacancies WHERE vacancy_id = ?", (vacancy_id,)
            ).fetchone()
        return None if row is None else _card_from_current_row(row)

    def observation_count(
        self,
        *,
        run_id: str | None = None,
        query_id: str | None = None,
        partition_id: str | None = None,
    ) -> int:
        clauses: list[str] = []
        values: list[str] = []
        for column, value in (
            ("run_id", run_id),
            ("query_id", query_id),
            ("partition_id", partition_id),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                values.append(value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT COUNT(*) AS count FROM observations{where}", values
            ).fetchone()
        return int(row["count"])

    def seen_ids(self, *, run_id: str, query_id: str, partition_id: str) -> tuple[str, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT vacancy_id FROM observations
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                ORDER BY vacancy_id
                """,
                (run_id, query_id, partition_id),
            ).fetchall()
        return tuple(row["vacancy_id"] for row in rows)

    def seen_ids_ref(self, *, run_id: str, query_id: str, partition_id: str) -> str:
        with self._connect() as connection:
            return _seen_ids_ref_from_connection(
                connection,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
            )


class RetrievalQueryRunner:
    """Checkpointed QueryRunner using the already-reviewed Transport A fetch path."""

    def __init__(
        self,
        *,
        fetcher: PageFetcher,
        store: SQLiteRetrievalStore,
        clock: Callable[[], datetime] | None = None,
        inter_page_delay_seconds: float = DEFAULT_INTER_REQUEST_DELAY_SECONDS,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._fetcher = fetcher
        self._store = store
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        try:
            self._inter_page_delay = _validate_delay(inter_page_delay_seconds)
        except Phase3InputError as exc:
            raise Phase5InputError("Phase 5 runner requires bounded Transport A pacing.") from exc
        self._sleeper = sleeper

    def run(
        self,
        *,
        run_id: str,
        scope_revision: str,
        query_id: str,
        partition_id: str,
        base_url: str,
        sorting: str,
        max_page: int,
    ) -> Phase5RunResult:
        _validate_identity(run_id, "run_id")
        _validate_identity(scope_revision, "scope_revision")
        _validate_identity(query_id, "query_id")
        _validate_identity(partition_id, "partition_id")
        _validate_max_page(max_page)

        fingerprint = compute_query_fingerprint(
            scope_revision=scope_revision,
            query_id=query_id,
            partition_id=partition_id,
            base_url=base_url,
            sorting=sorting,
            max_page=max_page,
        )
        self._store.register_snapshot(
            run_id=run_id,
            query_id=query_id,
            partition_id=partition_id,
            scope_revision=scope_revision,
            query_fingerprint=fingerprint,
            created_at=self._clock(),
        )
        checkpoint = self._store.load_checkpoint(
            run_id=run_id, query_id=query_id, partition_id=partition_id
        )
        if checkpoint is not None and (
            checkpoint.scope_revision != scope_revision
            or checkpoint.query_fingerprint != fingerprint
        ):
            raise FingerprintMismatch("Checkpoint fingerprint does not match resume request.")
        start_page = 0 if checkpoint is None else int(checkpoint.last_completed_page) + 1

        if checkpoint is not None and int(checkpoint.last_completed_page) >= max_page:
            return self._result(
                completion=QueryCompletion.COMPLETE,
                failure=None,
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
                fingerprint=fingerprint,
                resumed_from_page=start_page,
                pages_fetched=(),
                checkpoint=checkpoint,
            )

        pages_fetched: list[int] = []
        latest_checkpoint = checkpoint
        for page_index in range(start_page, max_page + 1):
            if pages_fetched:
                self._sleeper(self._inter_page_delay)
            request = SearchRequest(
                query_id=query_id,
                partition_id=partition_id,
                url=build_page_url(base_url, page_index),
                page_index=page_index,
            )
            outcome = self._fetcher.fetch(request)
            _validate_fetch_outcome(outcome, expected=request)
            if outcome.page.completion is not PageCompletion.OK:
                return self._result(
                    completion=QueryCompletion.INCOMPLETE,
                    failure=outcome.page.failure,
                    run_id=run_id,
                    query_id=query_id,
                    partition_id=partition_id,
                    fingerprint=fingerprint,
                    resumed_from_page=start_page,
                    pages_fetched=tuple(pages_fetched),
                    checkpoint=latest_checkpoint,
                )
            latest_checkpoint = self._store.commit_page(
                run_id=run_id,
                scope_revision=scope_revision,
                query_fingerprint=fingerprint,
                page=outcome.page,
                committed_at=self._clock(),
            )
            pages_fetched.append(page_index)

        return self._result(
            completion=QueryCompletion.COMPLETE,
            failure=None,
            run_id=run_id,
            query_id=query_id,
            partition_id=partition_id,
            fingerprint=fingerprint,
            resumed_from_page=start_page,
            pages_fetched=tuple(pages_fetched),
            checkpoint=latest_checkpoint,
        )

    def _result(
        self,
        *,
        completion: QueryCompletion,
        failure: FailureKind | None,
        run_id: str,
        query_id: str,
        partition_id: str,
        fingerprint: str,
        resumed_from_page: int,
        pages_fetched: tuple[int, ...],
        checkpoint: Checkpoint | None,
    ) -> Phase5RunResult:
        seen_ids = self._store.seen_ids(
            run_id=run_id, query_id=query_id, partition_id=partition_id
        )
        return Phase5RunResult(
            completion=completion,
            failure=failure,
            run_id=run_id,
            query_id=query_id,
            partition_id=partition_id,
            query_fingerprint=fingerprint,
            resumed_from_page=resumed_from_page,
            last_completed_page=(checkpoint.last_completed_page if checkpoint else None),
            pages_fetched=pages_fetched,
            seen_id_count=len(seen_ids),
            checkpoint=checkpoint,
        )


def compute_query_fingerprint(
    *,
    scope_revision: str,
    query_id: str,
    partition_id: str,
    base_url: str,
    sorting: str,
    max_page: int = 0,
) -> str:
    _validate_identity(scope_revision, "scope_revision")
    _validate_identity(query_id, "query_id")
    _validate_identity(partition_id, "partition_id")
    _validate_max_page(max_page)
    if not isinstance(sorting, str) or not sorting.strip() or len(sorting) > 128:
        raise Phase5InputError("sorting must be a short non-empty descriptor.")
    if not _is_hh_search_url(base_url):
        raise Phase5InputError("base_url must be an accepted HH search surface.")

    parsed = urlparse(base_url)
    if parsed.username is not None or parsed.password is not None:
        raise Phase5InputError("base_url must not contain userinfo.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise Phase5InputError("base_url contains an invalid port.") from exc
    if port not in {None, 443}:
        raise Phase5InputError("base_url must use the default HTTPS port.")

    pairs = sorted(
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() != "page"
    )
    hostname = (parsed.hostname or "").lower()
    normalized_url = urlunparse(
        (
            "https",
            hostname,
            parsed.path,
            "",
            urlencode(pairs, doseq=True),
            "",
        )
    )
    payload = {
        "scope_revision": scope_revision,
        "query_id": query_id,
        "partition_id": partition_id,
        "normalized_url": normalized_url,
        "sorting": sorting.strip(),
        "max_page": max_page,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _validate_fetch_outcome(outcome: TransportAFetchOutcome, *, expected: SearchRequest) -> None:
    actual = outcome.page.request
    if (
        actual.query_id != expected.query_id
        or actual.partition_id != expected.partition_id
        or actual.page_index != expected.page_index
        or actual.url != expected.url
    ):
        raise StoreIntegrityError("Fetcher returned a page for a different request identity.")
    if outcome.attempts < 0:
        raise StoreIntegrityError("Fetcher returned an invalid attempt count.")
    if outcome.page.completion is PageCompletion.OK:
        if outcome.page.failure is not None or outcome.attempts == 0:
            raise StoreIntegrityError("Fetcher completion/failure contract is inconsistent.")
    elif outcome.page.failure is None or outcome.page.cards:
        raise StoreIntegrityError("Fetcher completion/failure contract is inconsistent.")


def _validate_card_for_request(card: RawVacancyCard, *, request: SearchRequest) -> None:
    if card.source_query_ids != (request.query_id,):
        raise StoreIntegrityError("Card query lineage does not match the page request.")
    if card.transport not in _ALLOWED_TRANSPORTS:
        raise StoreIntegrityError("Card transport label is not an allowed retrieval transport.")
    if not card.vacancy_id.isdigit():
        raise StoreIntegrityError("Card vacancy ID must be numeric.")
    parsed = urlparse(card.exact_url)
    request_host = (urlparse(request.url).hostname or "").lower()
    if (
        parsed.scheme.lower() != "https"
        or not is_allowed_hh_host(parsed.hostname or "")
        or (parsed.hostname or "").lower() != request_host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path != f"/vacancy/{card.vacancy_id}"
    ):
        raise StoreIntegrityError("Card exact URL does not match canonical vacancy identity.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise StoreIntegrityError("Card exact URL contains an invalid port.") from exc
    if port not in {None, 443}:
        raise StoreIntegrityError("Card exact URL must use the default HTTPS port.")
    _datetime_to_text(card.retrieved_at)


def _validate_store_path(path: Path) -> None:
    if path.is_symlink():
        raise Phase5InputError("Phase 5 SQLite path must not be a symbolic link.")
    if path.exists() and not path.is_file():
        raise Phase5InputError("Phase 5 SQLite path must be a regular file.")


def _validate_identity(value: str, label: str) -> None:
    if not isinstance(value, str) or not value or len(value) > _MAX_ID_CHARS:
        raise Phase5InputError(f"{label} must be a short safe identifier.")
    if any(char not in _SAFE_ID_CHARS for char in value):
        raise Phase5InputError(f"{label} must be a short safe identifier.")


def _validate_digest(value: str, label: str) -> None:
    if not isinstance(value, str) or not value.startswith("sha256:") or len(value) != 71:
        raise Phase5InputError(f"{label} must be a sha256 digest.")
    try:
        int(value.removeprefix("sha256:"), 16)
    except ValueError as exc:
        raise Phase5InputError(f"{label} must be a sha256 digest.") from exc


def _validate_max_page(value: int) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > MAX_PHASE5_PAGE_INDEX
    ):
        raise Phase5InputError(
            f"max_page must be an integer from 0 to {MAX_PHASE5_PAGE_INDEX} in Phase 5."
        )


def _datetime_to_text(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise Phase5InputError("Persisted datetimes must be timezone-aware.")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _datetime_from_text(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise StoreIntegrityError("Stored datetime is malformed.") from exc
    if parsed.tzinfo is None:
        raise StoreIntegrityError("Stored datetime is not timezone-aware.")
    return parsed


def _optional_datetime_to_text(value: datetime | None) -> str | None:
    return None if value is None else _datetime_to_text(value)


def _card_content_payload(card: RawVacancyCard) -> tuple[object, ...]:
    return (
        card.title,
        card.company_name,
        card.company_id,
        card.area,
        card.exact_url,
        card.work_format,
        card.salary,
        _optional_datetime_to_text(card.published_at),
        _optional_datetime_to_text(card.updated_at),
        json.dumps(list(card.source_query_ids), ensure_ascii=False, separators=(",", ":")),
        card.transport,
    )


def _row_content_payload(row: sqlite3.Row) -> tuple[object, ...]:
    return (
        row["title"],
        row["company_name"],
        row["company_id"],
        row["area"],
        row["exact_url"],
        row["work_format"],
        row["salary"],
        row["published_at"],
        row["updated_at"],
        row["source_query_ids"],
        row["transport"],
    )


def _card_from_current_row(row: sqlite3.Row) -> RawVacancyCard:
    try:
        source_query_ids_raw = json.loads(row["source_query_ids"])
    except (json.JSONDecodeError, TypeError) as exc:
        raise StoreIntegrityError("Stored source_query_ids are malformed.") from exc
    if not isinstance(source_query_ids_raw, list) or not all(
        isinstance(item, str) for item in source_query_ids_raw
    ):
        raise StoreIntegrityError("Stored source_query_ids are malformed.")
    return RawVacancyCard(
        vacancy_id=row["vacancy_id"],
        title=row["title"],
        company_name=row["company_name"],
        company_id=row["company_id"],
        area=row["area"],
        exact_url=row["exact_url"],
        work_format=row["work_format"],
        salary=row["salary"],
        published_at=(
            _datetime_from_text(row["published_at"]) if row["published_at"] else None
        ),
        updated_at=_datetime_from_text(row["updated_at"]) if row["updated_at"] else None,
        retrieved_at=_datetime_from_text(row["observed_at"]),
        source_query_ids=tuple(source_query_ids_raw),
        transport=row["transport"],
    )


def _seen_ids_ref_from_connection(
    connection: sqlite3.Connection,
    *,
    run_id: str,
    query_id: str,
    partition_id: str,
) -> str:
    rows = connection.execute(
        """
        SELECT vacancy_id FROM observations
        WHERE run_id = ? AND query_id = ? AND partition_id = ?
        ORDER BY vacancy_id
        """,
        (run_id, query_id, partition_id),
    ).fetchall()
    payload = "\n".join(str(row["vacancy_id"]) for row in rows).encode("ascii", errors="strict")
    return "sha256:" + hashlib.sha256(payload).hexdigest()
