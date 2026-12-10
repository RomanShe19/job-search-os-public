from __future__ import annotations

import argparse
import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .runtime_paths import default_state_root
from typing import Sequence

from .phase5 import Phase5Error, RetrievalQueryRunner, SQLiteRetrievalStore
from .phase18 import (
    IncrementalPartitionExpectation,
    IncrementalRunResult,
    IncrementalRunState,
    IncrementalWindow,
    Phase18IncrementalStore,
    Phase18InputError,
    Phase18IntegrityError,
)
from .phase19 import Phase19InputError, Phase19Result, reconcile_runs
from .operational_runtime import (
    CanonicalPartition,
    OperationalRuntimeError,
    expected_partitions as runtime_expected_partitions,
    load_canonical_partitions as runtime_load_canonical_partitions,
    partition_resume_delay as runtime_partition_resume_delay,
    run_retrieval as runtime_run_retrieval,
)
from .runtime import LiveNetworkDenied

G2_INCREMENTAL_SCOPE = "phase18-g2-v1"
G2_FULL_SCOPE = "phase19-g2-full-v1"
_BASE_PREFIX = "p18g2-base-"
_INC_PREFIX = "p18g2-inc-"
_FULL_PREFIX = "p19g2-ref-"


class Phase18AcceptanceError(RuntimeError):
    """Raised when the user-local G2 acceptance runner must stop safely."""


@dataclass(frozen=True, slots=True)
class StoredCompleteRun:
    run_id: str
    current_unique_id_count: int
    candidate_count: int
    new_count: int
    changed_count: int
    unchanged_count: int
    duplicate_observation_count: int
    output_digest: str


def default_g2_store_path() -> Path:
    return default_state_root() / "hh_phase18" / "g2_acceptance.sqlite3"


def load_canonical_partitions() -> tuple[CanonicalPartition, ...]:
    try:
        return runtime_load_canonical_partitions()
    except OperationalRuntimeError as exc:
        raise Phase18AcceptanceError(str(exc)) from exc


def expected_partitions(
    partitions: Sequence[CanonicalPartition],
) -> tuple[IncrementalPartitionExpectation, ...]:
    return runtime_expected_partitions(partitions)


def _partition_resume_delay(retry_index: int) -> float:
    return runtime_partition_resume_delay(retry_index)


def _run_retrieval(
    retrieval: SQLiteRetrievalStore,
    partitions: Sequence[CanonicalPartition],
    *,
    run_id: str,
    scope_revision: str,
    window: IncrementalWindow | None,
) -> None:
    try:
        runtime_run_retrieval(
            retrieval,
            partitions,
            run_id=run_id,
            scope_revision=scope_revision,
            window=window,
            runner_factory=RetrievalQueryRunner,
            sleep=time.sleep,
        )
    except OperationalRuntimeError as exc:
        raise Phase18AcceptanceError(str(exc)) from exc


def _now() -> datetime:
    return datetime.now(UTC)


def _new_run_id(prefix: str) -> str:
    return prefix + _now().strftime("%Y%m%dT%H%M%SZ")


def _running_window(phase18: Phase18IncrementalStore) -> IncrementalWindow | None:
    with sqlite3.connect(phase18.path) as connection:
        row = connection.execute(
            """
            SELECT run_id FROM phase18_runs
            WHERE scope_revision = ? AND state = ?
            ORDER BY started_at, run_id LIMIT 1
            """,
            (G2_INCREMENTAL_SCOPE, IncrementalRunState.RUNNING.value),
        ).fetchone()
    return None if row is None else phase18.load_window(str(row[0]))


def _complete_runs(phase18: Phase18IncrementalStore) -> tuple[StoredCompleteRun, ...]:
    with sqlite3.connect(phase18.path) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT run_id, current_unique_id_count, candidate_count, new_count,
                   changed_count, unchanged_count, duplicate_observation_count, output_digest
            FROM phase18_runs
            WHERE scope_revision = ? AND state = ?
            ORDER BY completed_at, run_id
            """,
            (G2_INCREMENTAL_SCOPE, IncrementalRunState.COMPLETE.value),
        ).fetchall()
    return tuple(
        StoredCompleteRun(
            run_id=str(row["run_id"]),
            current_unique_id_count=int(row["current_unique_id_count"]),
            candidate_count=int(row["candidate_count"]),
            new_count=int(row["new_count"]),
            changed_count=int(row["changed_count"]),
            unchanged_count=int(row["unchanged_count"]),
            duplicate_observation_count=int(row["duplicate_observation_count"]),
            output_digest=str(row["output_digest"]),
        )
        for row in rows
    )


def _safe_phase18(
    result: IncrementalRunResult | StoredCompleteRun, *, state: str
) -> dict[str, object]:
    return {
        "state": state,
        "run_id": result.run_id,
        "current_unique_id_count": result.current_unique_id_count,
        "candidate_count": result.candidate_count,
        "new_count": result.new_count,
        "changed_count": result.changed_count,
        "unchanged_count": result.unchanged_count,
        "duplicate_observation_count": result.duplicate_observation_count,
        "output_digest": result.output_digest,
    }


def _safe_phase19(result: Phase19Result) -> dict[str, object]:
    return {
        "state": result.state.value,
        "incremental_run_id": result.incremental_run_id,
        "full_reference_run_id": result.full_reference_run_id,
        "incremental_completed_at": result.incremental_completed_at.isoformat().replace(
            "+00:00", "Z"
        ),
        "full_reference_started_at": result.full_reference_started_at.isoformat().replace(
            "+00:00", "Z"
        ),
        "incremental_unique_id_count": result.incremental_unique_id_count,
        "full_reference_unique_id_count": result.full_reference_unique_id_count,
        "overlap_id_count": result.overlap_id_count,
        "missing_from_incremental_count": result.missing_from_incremental_count,
        "outside_window_count": result.outside_window_count,
        "known_expected_limitation_count": result.known_expected_limitation_count,
        "unexplained_material_miss_count": result.unexplained_material_miss_count,
        "extra_incremental_count": result.extra_incremental_count,
        "newly_published_reference_count": result.newly_published_reference_count,
        "newly_published_missing_count": result.newly_published_missing_count,
        "output_digest": result.output_digest,
    }


def run_baseline(store_path: Path) -> dict[str, object]:
    retrieval = SQLiteRetrievalStore(store_path)
    phase18 = Phase18IncrementalStore(retrieval)
    partitions = load_canonical_partitions()
    expectations = expected_partitions(partitions)
    running = _running_window(phase18)
    if running is not None:
        if not running.run_id.startswith(_BASE_PREFIX):
            raise Phase18AcceptanceError("A validation run is already RUNNING; resume validate mode.")
        window = running
    else:
        completed = [item for item in _complete_runs(phase18) if item.run_id.startswith(_BASE_PREFIX)]
        if completed:
            return _safe_phase18(completed[-1], state="PHASE18_G2_BASELINE_ALREADY_COMPLETE")
        window = phase18.begin_run(
            run_id=_new_run_id(_BASE_PREFIX),
            scope_revision=G2_INCREMENTAL_SCOPE,
            started_at=_now(),
        )
    _run_retrieval(
        retrieval,
        partitions,
        run_id=window.run_id,
        scope_revision=G2_INCREMENTAL_SCOPE,
        window=window,
    )
    result = phase18.finalize_run(
        run_id=window.run_id,
        expected_partitions=expectations,
        completed_at=_now(),
    )
    return _safe_phase18(result, state="PHASE18_G2_BASELINE_PASS")


def run_validate(store_path: Path) -> dict[str, object]:
    retrieval = SQLiteRetrievalStore(store_path)
    phase18 = Phase18IncrementalStore(retrieval)
    partitions = load_canonical_partitions()
    expectations = expected_partitions(partitions)
    complete = _complete_runs(phase18)
    if not any(item.run_id.startswith(_BASE_PREFIX) for item in complete):
        raise Phase18AcceptanceError("No completed G2 baseline exists; run baseline mode first.")

    running = _running_window(phase18)
    validations = [item for item in complete if item.run_id.startswith(_INC_PREFIX)]
    validation_result: IncrementalRunResult | StoredCompleteRun | None = None
    if running is not None:
        if not running.run_id.startswith(_INC_PREFIX):
            raise Phase18AcceptanceError("Baseline is still RUNNING; resume baseline mode first.")
        window = running
    elif validations:
        validation_result = validations[-1]
        window = phase18.load_window(validation_result.run_id)
    else:
        window = phase18.begin_run(
            run_id=_new_run_id(_INC_PREFIX),
            scope_revision=G2_INCREMENTAL_SCOPE,
            started_at=_now(),
        )

    if window.state is IncrementalRunState.FULL_RECOVERY_REQUIRED:
        return {
            "state": "PHASE18_G2_FULL_RECOVERY_REQUIRED",
            "run_id": window.run_id,
            "lookback_days": window.lookback_days,
        }

    if validation_result is None:
        _run_retrieval(
            retrieval,
            partitions,
            run_id=window.run_id,
            scope_revision=G2_INCREMENTAL_SCOPE,
            window=window,
        )
        validation_result = phase18.finalize_run(
            run_id=window.run_id,
            expected_partitions=expectations,
            completed_at=_now(),
        )

    suffix = window.run_id.removeprefix(_INC_PREFIX)
    reference_id = f"{_FULL_PREFIX}{suffix}"
    _run_retrieval(
        retrieval,
        partitions,
        run_id=reference_id,
        scope_revision=G2_FULL_SCOPE,
        window=None,
    )
    phase19 = reconcile_runs(
        retrieval,
        incremental_run_id=window.run_id,
        full_reference_run_id=reference_id,
        full_reference_scope_revision=G2_FULL_SCOPE,
        full_reference_expected_partitions=expectations,
    )
    return {
        "state": "G2_ACCEPTANCE_PASS" if phase19.passed else "G2_ACCEPTANCE_FAILED",
        "incremental": _safe_phase18(
            validation_result, state="PHASE18_G2_INCREMENTAL_COMPLETE"
        ),
        "phase19": _safe_phase19(phase19),
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="User-local Phase18/19 G2 acceptance runner. No Pipeline writes."
    )
    parser.add_argument("mode", choices=("baseline", "validate"))
    parser.add_argument("--store", help="Optional local SQLite path; defaults under state_root.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        path = Path(args.store).expanduser() if args.store else default_g2_store_path()
        result = run_baseline(path) if args.mode == "baseline" else run_validate(path)
    except (
        Phase18AcceptanceError,
        Phase18InputError,
        Phase18IntegrityError,
        Phase19InputError,
        LiveNetworkDenied,
        Phase5Error,
    ) as exc:
        print(
            json.dumps(
                {"state": "G2_ACCEPTANCE_FAILED_CLOSED", "reason": str(exc)},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 2
    except Exception:
        print(
            json.dumps(
                {"state": "G2_ACCEPTANCE_FAILED_CLOSED", "reason": "UNEXPECTED_LOCAL_ERROR"},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    phase19 = result.get("phase19") if isinstance(result, dict) else None
    if isinstance(phase19, dict) and phase19.get("unexplained_material_miss_count", 0) != 0:
        return 2
    return 0 if result.get("state") != "PHASE18_G2_FULL_RECOVERY_REQUIRED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
