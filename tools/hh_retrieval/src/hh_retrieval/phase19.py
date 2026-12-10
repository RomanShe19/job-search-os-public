from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Mapping, Sequence

from .phase5 import SQLiteRetrievalStore
from .phase18 import (
    IncrementalPartitionExpectation,
    IncrementalRunState,
    Phase18IncrementalStore,
    Phase18InputError,
    Phase18IntegrityError,
    unique_run_cards,
    verify_retrieval_run,
)

PHASE19_SCHEMA_VERSION = 2


class Phase19InputError(ValueError):
    """Raised when reconciliation inputs are incomplete or unsafe."""


class ReconciliationState(str, Enum):
    PASS = "PHASE19_RECONCILIATION_PASS"
    FAILED = "PHASE19_RECONCILIATION_FAILED"


class MissingReason(str, Enum):
    OUTSIDE_INCREMENTAL_WINDOW = "OUTSIDE_INCREMENTAL_WINDOW"
    AFTER_INCREMENTAL_PAGE0_CUTOFF = "AFTER_INCREMENTAL_PAGE0_CUTOFF"
    KNOWN_EXPECTED_LIMITATION = "KNOWN_EXPECTED_LIMITATION"
    MISSING_PUBLICATION_TIMESTAMP = "MISSING_PUBLICATION_TIMESTAMP"
    UNEXPLAINED_WITHIN_WINDOW = "UNEXPLAINED_WITHIN_WINDOW"


@dataclass(frozen=True, slots=True)
class MissingRecord:
    vacancy_id: str
    reason: MissingReason
    published_at: datetime | None
    detail: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "vacancy_id": self.vacancy_id,
            "reason": self.reason.value,
            "published_at": (
                self.published_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
                if self.published_at is not None
                else None
            ),
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class Phase19Result:
    state: ReconciliationState
    incremental_run_id: str
    full_reference_run_id: str
    incremental_completed_at: datetime
    full_reference_started_at: datetime
    incremental_unique_id_count: int
    full_reference_unique_id_count: int
    overlap_id_count: int
    missing_from_incremental_count: int
    outside_window_count: int
    known_expected_limitation_count: int
    unexplained_material_miss_count: int
    extra_incremental_count: int
    newly_published_reference_count: int
    newly_published_missing_count: int
    missing_records: tuple[MissingRecord, ...]
    output_digest: str
    after_incremental_page0_cutoff_count: int = 0

    @property
    def passed(self) -> bool:
        return self.state is ReconciliationState.PASS

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "schema_version": PHASE19_SCHEMA_VERSION,
            "incremental_run_id": self.incremental_run_id,
            "full_reference_run_id": self.full_reference_run_id,
            "incremental_completed_at": _datetime_text(self.incremental_completed_at),
            "full_reference_started_at": _datetime_text(self.full_reference_started_at),
            "incremental_unique_id_count": self.incremental_unique_id_count,
            "full_reference_unique_id_count": self.full_reference_unique_id_count,
            "overlap_id_count": self.overlap_id_count,
            "missing_from_incremental_count": self.missing_from_incremental_count,
            "outside_window_count": self.outside_window_count,
            "after_incremental_page0_cutoff_count": self.after_incremental_page0_cutoff_count,
            "known_expected_limitation_count": self.known_expected_limitation_count,
            "unexplained_material_miss_count": self.unexplained_material_miss_count,
            "extra_incremental_count": self.extra_incremental_count,
            "newly_published_reference_count": self.newly_published_reference_count,
            "newly_published_missing_count": self.newly_published_missing_count,
            "missing_records": [record.as_dict() for record in self.missing_records],
            "output_digest": self.output_digest,
        }


def reconcile_runs(
    retrieval_store: SQLiteRetrievalStore,
    *,
    incremental_run_id: str,
    full_reference_run_id: str,
    full_reference_scope_revision: str,
    full_reference_expected_partitions: Sequence[IncrementalPartitionExpectation],
    known_expected_limitations: Mapping[str, str] | None = None,
) -> Phase19Result:
    phase18 = Phase18IncrementalStore(retrieval_store)
    try:
        window = phase18.load_window(incremental_run_id)
    except (Phase18InputError, Phase18IntegrityError) as exc:
        raise Phase19InputError("Incremental run state is not trustworthy.") from exc
    if window.state is not IncrementalRunState.COMPLETE:
        raise Phase19InputError("Incremental run must be COMPLETE before reconciliation.")
    if incremental_run_id == full_reference_run_id:
        raise Phase19InputError("Incremental and FULL reference run IDs must differ.")

    try:
        verify_retrieval_run(
            retrieval_store,
            run_id=full_reference_run_id,
            scope_revision=full_reference_scope_revision,
            expected_partitions=full_reference_expected_partitions,
        )
    except (Phase18InputError, Phase18IntegrityError) as exc:
        raise Phase19InputError("FULL reference run is not complete and trustworthy.") from exc

    incremental_completed_at, incremental_expected_ref = _load_incremental_acceptance(
        retrieval_store,
        incremental_run_id=incremental_run_id,
    )
    full_expected_ref = _expectations_ref(full_reference_expected_partitions)
    if full_expected_ref != incremental_expected_ref:
        raise Phase19InputError(
            "FULL reference partition contract differs from the incremental contract."
        )
    try:
        verify_retrieval_run(
            retrieval_store,
            run_id=incremental_run_id,
            scope_revision=window.scope_revision,
            expected_partitions=full_reference_expected_partitions,
        )
    except (Phase18InputError, Phase18IntegrityError) as exc:
        raise Phase19InputError("Incremental retrieval run is not complete and trustworthy.") from exc

    full_reference_started_at = _full_reference_started_at(
        retrieval_store,
        full_reference_run_id=full_reference_run_id,
    )
    if full_reference_started_at < incremental_completed_at:
        raise Phase19InputError(
            "FULL reference is stale: it must start after the incremental run completed."
        )

    incremental_cards = {
        card.vacancy_id: card
        for card in unique_run_cards(
            retrieval_store,
            run_id=incremental_run_id,
            scope_revision=window.scope_revision,
        )
    }
    reference_cards = {
        card.vacancy_id: card
        for card in unique_run_cards(
            retrieval_store,
            run_id=full_reference_run_id,
            scope_revision=full_reference_scope_revision,
        )
    }
    if not incremental_cards:
        raise Phase19InputError("Incremental corpus is empty; fail closed.")
    if not reference_cards:
        raise Phase19InputError("FULL reference subset is empty; fail closed.")

    known = _validate_known_limitations(known_expected_limitations or {})
    incremental_ids = set(incremental_cards)
    reference_ids = set(reference_cards)
    overlap_ids = incremental_ids & reference_ids
    missing_ids = _sort_ids(reference_ids - incremental_ids)
    extra_ids = incremental_ids - reference_ids

    page0_cutoffs = _incremental_page0_cutoffs(
        retrieval_store,
        incremental_run_id=incremental_run_id,
        expected_partitions=full_reference_expected_partitions,
    )
    reference_partitions = _reference_partitions_by_vacancy_id(
        retrieval_store,
        full_reference_run_id=full_reference_run_id,
        full_reference_scope_revision=full_reference_scope_revision,
    )

    missing_records: list[MissingRecord] = []
    outside_count = 0
    post_page0_count = 0
    known_count = 0
    unexplained_count = 0
    newly_published_reference_ids: set[str] = set()
    newly_published_missing_ids: set[str] = set()

    new_boundary = window.previous_completed_at or window.window_start
    for vacancy_id, card in reference_cards.items():
        if card.published_at is not None and card.published_at >= new_boundary:
            newly_published_reference_ids.add(vacancy_id)

    for vacancy_id in missing_ids:
        card = reference_cards[vacancy_id]
        detail: str | None = None
        if vacancy_id in known:
            reason = MissingReason.KNOWN_EXPECTED_LIMITATION
            detail = known[vacancy_id]
            known_count += 1
        elif card.published_at is None:
            reason = MissingReason.MISSING_PUBLICATION_TIMESTAMP
            unexplained_count += 1
        elif card.published_at < window.window_start:
            reason = MissingReason.OUTSIDE_INCREMENTAL_WINDOW
            outside_count += 1
        elif _published_after_all_incremental_page0_cutoffs(
            vacancy_id=vacancy_id,
            published_at=card.published_at,
            reference_partitions=reference_partitions,
            page0_cutoffs=page0_cutoffs,
        ):
            reason = MissingReason.AFTER_INCREMENTAL_PAGE0_CUTOFF
            post_page0_count += 1
        else:
            reason = MissingReason.UNEXPLAINED_WITHIN_WINDOW
            unexplained_count += 1
        if vacancy_id in newly_published_reference_ids:
            newly_published_missing_ids.add(vacancy_id)
        missing_records.append(
            MissingRecord(
                vacancy_id=vacancy_id,
                reason=reason,
                published_at=card.published_at,
                detail=detail,
            )
        )

    state = ReconciliationState.PASS if unexplained_count == 0 else ReconciliationState.FAILED
    payload = {
        "schema_version": PHASE19_SCHEMA_VERSION,
        "state": state.value,
        "incremental_run_id": incremental_run_id,
        "full_reference_run_id": full_reference_run_id,
        "incremental_completed_at": _datetime_text(incremental_completed_at),
        "full_reference_started_at": _datetime_text(full_reference_started_at),
        "partition_contract_ref": incremental_expected_ref,
        "incremental_ids_ref": _ids_ref(_sort_ids(incremental_ids)),
        "full_reference_ids_ref": _ids_ref(_sort_ids(reference_ids)),
        "overlap_ids_ref": _ids_ref(_sort_ids(overlap_ids)),
        "missing": [
            (record.vacancy_id, record.reason.value, record.detail)
            for record in missing_records
        ],
        "extra_ids_ref": _ids_ref(_sort_ids(extra_ids)),
        "newly_published_reference_ids_ref": _ids_ref(
            _sort_ids(newly_published_reference_ids)
        ),
        "newly_published_missing_ids_ref": _ids_ref(
            _sort_ids(newly_published_missing_ids)
        ),
    }
    output_digest = _digest_json(payload)

    return Phase19Result(
        state=state,
        incremental_run_id=incremental_run_id,
        full_reference_run_id=full_reference_run_id,
        incremental_completed_at=incremental_completed_at,
        full_reference_started_at=full_reference_started_at,
        incremental_unique_id_count=len(incremental_ids),
        full_reference_unique_id_count=len(reference_ids),
        overlap_id_count=len(overlap_ids),
        missing_from_incremental_count=len(missing_ids),
        outside_window_count=outside_count,
        after_incremental_page0_cutoff_count=post_page0_count,
        known_expected_limitation_count=known_count,
        unexplained_material_miss_count=unexplained_count,
        extra_incremental_count=len(extra_ids),
        newly_published_reference_count=len(newly_published_reference_ids),
        newly_published_missing_count=len(newly_published_missing_ids),
        missing_records=tuple(missing_records),
        output_digest=output_digest,
    )


def _load_incremental_acceptance(
    retrieval_store: SQLiteRetrievalStore,
    *,
    incremental_run_id: str,
) -> tuple[datetime, str]:
    with sqlite3.connect(retrieval_store.path) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            """
            SELECT completed_at, expected_partitions_ref
            FROM phase18_runs
            WHERE run_id = ? AND state = ?
            """,
            (incremental_run_id, IncrementalRunState.COMPLETE.value),
        ).fetchone()
    if row is None or not row["completed_at"] or not row["expected_partitions_ref"]:
        raise Phase19InputError("Incremental acceptance metadata is incomplete.")
    return _stored_datetime(row["completed_at"]), str(row["expected_partitions_ref"])


def _full_reference_started_at(
    retrieval_store: SQLiteRetrievalStore,
    *,
    full_reference_run_id: str,
) -> datetime:
    with sqlite3.connect(retrieval_store.path) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT created_at
            FROM snapshots
            WHERE run_id = ?
            ORDER BY created_at, query_id, partition_id
            """,
            (full_reference_run_id,),
        ).fetchall()
    if not rows:
        raise Phase19InputError("FULL reference has no persisted snapshot metadata.")
    return min(_stored_datetime(row["created_at"]) for row in rows)


def _incremental_page0_cutoffs(
    retrieval_store: SQLiteRetrievalStore,
    *,
    incremental_run_id: str,
    expected_partitions: Sequence[IncrementalPartitionExpectation],
) -> dict[tuple[str, str], datetime]:
    expected = {(item.query_id, item.partition_id) for item in expected_partitions}
    with sqlite3.connect(retrieval_store.path) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT query_id, partition_id, committed_at
            FROM page_commits
            WHERE run_id = ? AND page_index = 0
            ORDER BY query_id, partition_id
            """,
            (incremental_run_id,),
        ).fetchall()
    actual = {(str(row["query_id"]), str(row["partition_id"])) for row in rows}
    if actual != expected:
        raise Phase19InputError(
            "Incremental page-0 cutoff evidence disagrees with the partition contract."
        )
    return {
        (str(row["query_id"]), str(row["partition_id"])): _stored_datetime(
            str(row["committed_at"])
        )
        for row in rows
    }


def _reference_partitions_by_vacancy_id(
    retrieval_store: SQLiteRetrievalStore,
    *,
    full_reference_run_id: str,
    full_reference_scope_revision: str,
) -> dict[str, set[tuple[str, str]]]:
    with sqlite3.connect(retrieval_store.path) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT o.vacancy_id, o.query_id, o.partition_id
            FROM observations AS o
            JOIN snapshots AS s
              ON s.run_id = o.run_id
             AND s.query_id = o.query_id
             AND s.partition_id = o.partition_id
            WHERE o.run_id = ? AND s.scope_revision = ?
            ORDER BY o.observation_id
            """,
            (full_reference_run_id, full_reference_scope_revision),
        ).fetchall()
    result: dict[str, set[tuple[str, str]]] = {}
    for row in rows:
        result.setdefault(str(row["vacancy_id"]), set()).add(
            (str(row["query_id"]), str(row["partition_id"]))
        )
    return result


def _published_after_all_incremental_page0_cutoffs(
    *,
    vacancy_id: str,
    published_at: datetime,
    reference_partitions: Mapping[str, set[tuple[str, str]]],
    page0_cutoffs: Mapping[tuple[str, str], datetime],
) -> bool:
    partitions = reference_partitions.get(vacancy_id)
    if not partitions:
        raise Phase19InputError(
            "FULL reference vacancy has no persisted partition provenance."
        )
    cutoffs: list[datetime] = []
    for identity in partitions:
        cutoff = page0_cutoffs.get(identity)
        if cutoff is None:
            raise Phase19InputError(
                "FULL reference vacancy points to a partition without incremental page-0 evidence."
            )
        cutoffs.append(cutoff)
    return all(published_at > cutoff for cutoff in cutoffs)


def _expectations_ref(values: Sequence[IncrementalPartitionExpectation]) -> str:
    normalized: list[tuple[str, str, int]] = []
    seen: set[tuple[str, str]] = set()
    for item in values:
        if not isinstance(item, IncrementalPartitionExpectation):
            raise Phase19InputError("FULL reference partition contract is malformed.")
        identity = (item.query_id, item.partition_id)
        if identity in seen:
            raise Phase19InputError("FULL reference partition contract contains duplicates.")
        seen.add(identity)
        normalized.append((item.query_id, item.partition_id, item.max_page))
    if not normalized:
        raise Phase19InputError("FULL reference partition contract is empty.")
    payload = [
        {"query_id": query_id, "partition_id": partition_id, "max_page": max_page}
        for query_id, partition_id, max_page in sorted(normalized)
    ]
    return _digest_json(payload)


def _validate_known_limitations(values: Mapping[str, str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for vacancy_id, reason in values.items():
        if not isinstance(vacancy_id, str) or not vacancy_id.isdigit():
            raise Phase19InputError("Known-limitation vacancy IDs must be numeric.")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
            raise Phase19InputError("Known-limitation reason must be short non-empty text.")
        result[vacancy_id] = reason.strip()
    return result


def _sort_ids(values: Sequence[str] | set[str]) -> list[str]:
    result = list(values)
    if not all(isinstance(value, str) and value.isdigit() for value in result):
        raise Phase19InputError("Vacancy IDs must remain numeric.")
    return sorted(result, key=int)


def _ids_ref(ids: Sequence[str]) -> str:
    payload = "\n".join(ids).encode("ascii", errors="strict")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _digest_json(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _stored_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise Phase19InputError("Persisted reconciliation timestamp is malformed.") from exc
    if parsed.tzinfo is None:
        raise Phase19InputError("Persisted reconciliation timestamp has no timezone.")
    return parsed.astimezone(UTC)


def _datetime_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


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


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Phase19 limited incremental-vs-FULL reconciliation."
    )
    parser.add_argument("--db", required=True)
    parser.add_argument("--incremental-run-id", required=True)
    parser.add_argument("--full-reference-run-id", required=True)
    parser.add_argument("--full-reference-scope-revision", required=True)
    parser.add_argument(
        "--full-partition",
        action="append",
        required=True,
        type=_parse_expectation,
        help="QUERY_ID:PARTITION_ID:MAX_PAGE",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    retrieval_store = SQLiteRetrievalStore(Path(args.db))
    try:
        result = reconcile_runs(
            retrieval_store,
            incremental_run_id=args.incremental_run_id,
            full_reference_run_id=args.full_reference_run_id,
            full_reference_scope_revision=args.full_reference_scope_revision,
            full_reference_expected_partitions=args.full_partition,
        )
    except Phase19InputError as exc:
        parser.exit(2, f"Phase19 failed closed: {exc}\n")
    print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if result.passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
