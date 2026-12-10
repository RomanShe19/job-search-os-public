from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Sequence

from .bootstrap import SessionInputError
from .contracts import FailureKind
from .operational_runtime import OperationalRuntimeError, load_canonical_partitions
from .operator_models import OperationMode, OperationPlan, OperationResult, OperationState, ReasonCode
from .operator_recovery import recover
from .operator_service import OperatorServiceError, run, status
from .operator_state import (
    OperatorBusyError,
    OperatorStateError,
    default_runtime_root,
    epoch_store_path,
    read_operation,
)
from .phase5 import Phase5Error
from .phase14 import Phase14InputError, Phase14IntegrityError
from .phase15_secret import Phase15SecretError
from .phase18 import Phase18InputError, Phase18IntegrityError
from .qualification_models import QualificationReasonCode, QualificationResult, QualificationState
from .qualification_service import QualificationServiceError, qualify
from .qualification_state import QualificationBusyError, QualificationStateError
from .runtime import LiveNetworkDenied

_PROGRESS_POLL_SECONDS = 2.0
_PROGRESS_HEARTBEAT_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class _ProgressSnapshot:
    completed_pages: int
    total_pages: int
    completed_partitions: int
    total_partitions: int
    query_id: str | None
    partition_id: str | None
    last_completed_page: int | None
    max_page: int | None
    elapsed_seconds: int


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HH Job Search Operator / MVP-A+B")
    parser.add_argument(
        "command",
        nargs="?",
        choices=("run", "recover", "status", "qualify"),
        default="run",
    )
    parser.add_argument("--runtime-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--qualification-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--qualification-config", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.command == "qualify":
        return _run_qualification_command(args)
    try:
        if args.command == "status":
            result = status(args.runtime_root)
            _emit_plan(result, machine=args.json)
            return _plan_exit_code(result)
        with _progress_reporter(
            args.runtime_root,
            command=args.command,
            enabled=not args.json,
        ):
            if args.command == "recover":
                result = recover(args.runtime_root)
            else:
                result = run(args.runtime_root)
        _emit_result(result, machine=args.json)
        return _result_exit_code(result)
    except OperatorBusyError:
        return _emit_safe_failure(ReasonCode.OPERATOR_BUSY, machine=args.json)
    except OperatorServiceError as exc:
        return _emit_safe_failure(exc.reason_code, machine=args.json)
    except OperationalRuntimeError as exc:
        return _emit_safe_failure(
            _runtime_reason_code(exc.failure),
            machine=args.json,
            failure_kind=exc.failure,
        )
    except (Phase15SecretError, SessionInputError):
        return _emit_safe_failure(ReasonCode.SESSION_UNAVAILABLE, machine=args.json)
    except (
        Phase5Error,
        Phase18InputError,
        Phase18IntegrityError,
        Phase14InputError,
        Phase14IntegrityError,
    ):
        return _emit_safe_failure(ReasonCode.SOURCE_INTEGRITY_UNCERTAIN, machine=args.json)
    except LiveNetworkDenied:
        return _emit_safe_failure(ReasonCode.RETRIEVAL_FAILED_CLOSED, machine=args.json)
    except OperatorStateError:
        return _emit_safe_failure(ReasonCode.LOCAL_STATE_INVALID, machine=args.json)
    except Exception:
        return _emit_safe_failure(ReasonCode.UNEXPECTED_LOCAL_ERROR, machine=args.json, unexpected=True)


def _run_qualification_command(args: argparse.Namespace) -> int:
    try:
        result = qualify(
            operator_root=args.runtime_root,
            qualification_root=args.qualification_root,
            config_path=args.qualification_config,
        )
        _emit_qualification_result(result, machine=args.json)
        return 0
    except QualificationBusyError:
        return _emit_qualification_failure(
            QualificationReasonCode.QUALIFICATION_BUSY,
            machine=args.json,
        )
    except QualificationServiceError as exc:
        return _emit_qualification_failure(exc.reason_code, machine=args.json)
    except QualificationStateError:
        return _emit_qualification_failure(
            QualificationReasonCode.LOCAL_STATE_INVALID,
            machine=args.json,
        )
    except Exception:
        return _emit_qualification_failure(
            QualificationReasonCode.UNEXPECTED_LOCAL_ERROR,
            machine=args.json,
            unexpected=True,
        )


def _runtime_reason_code(failure: FailureKind | None) -> ReasonCode:
    mapping = {
        FailureKind.TRANSPORT_HTTP_FAILED: ReasonCode.TRANSIENT_HTTP_EXHAUSTED,
        FailureKind.SESSION_EXPIRED: ReasonCode.SESSION_UNAVAILABLE,
        FailureKind.SESSION_INVALID: ReasonCode.SESSION_UNAVAILABLE,
        FailureKind.SESSION_CHALLENGED: ReasonCode.SESSION_CHALLENGED,
        FailureKind.RATE_LIMITED: ReasonCode.RATE_LIMITED,
        FailureKind.PARSE_DRIFT: ReasonCode.PARSER_FAILURE,
        FailureKind.PAGE_PARTIAL: ReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
        FailureKind.CONVERGENCE_FAILED: ReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
        FailureKind.CIRCUIT_OPEN: ReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
        FailureKind.TRANSPORT_BROWSER_FAILED: ReasonCode.BROWSER_UNAVAILABLE,
    }
    return mapping.get(failure, ReasonCode.RETRIEVAL_FAILED_CLOSED)


@contextmanager
def _progress_reporter(
    runtime_root: Path | None,
    *,
    command: str,
    enabled: bool,
) -> Iterator[None]:
    if not enabled or command not in {"run", "recover"}:
        yield
        return

    mode = OperationMode.FULL_RECOVERY if command == "recover" else OperationMode.ROUTINE
    label = "Recovering HH baseline..." if command == "recover" else "Checking HH..."
    print(label, flush=True)

    stop = threading.Event()
    started = time.monotonic()
    root = Path(runtime_root).expanduser() if runtime_root is not None else default_runtime_root()

    def report() -> None:
        last_progress_key: tuple[object, ...] | None = None
        last_emit = 0.0
        while not stop.wait(_PROGRESS_POLL_SECONDS):
            try:
                snapshot = _read_progress_snapshot(
                    root,
                    mode=mode,
                    elapsed_seconds=max(0, int(time.monotonic() - started)),
                )
                if snapshot is None:
                    continue
                progress_key = (
                    snapshot.completed_pages,
                    snapshot.completed_partitions,
                    snapshot.query_id,
                    snapshot.partition_id,
                    snapshot.last_completed_page,
                )
                now = time.monotonic()
                if (
                    progress_key != last_progress_key
                    or now - last_emit >= _PROGRESS_HEARTBEAT_SECONDS
                ):
                    print(_format_progress(snapshot), flush=True)
                    last_progress_key = progress_key
                    last_emit = now
            except Exception:
                # Observability must never change retrieval behavior or failure semantics.
                continue

    thread = threading.Thread(target=report, name="hh-progress", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=_PROGRESS_POLL_SECONDS + 0.5)


def _read_progress_snapshot(
    root: Path,
    *,
    mode: OperationMode,
    elapsed_seconds: int,
) -> _ProgressSnapshot | None:
    operations_root = root / "operations"
    if not operations_root.is_dir() or operations_root.is_symlink():
        return None

    candidates: list[tuple[str, str, dict[str, object]]] = []
    for child in operations_root.iterdir():
        if not child.is_dir() or child.is_symlink():
            continue
        try:
            operation = read_operation(root, child.name)
        except Exception:
            continue
        if operation.get("mode") != mode.value:
            continue
        if operation.get("state") not in {"RUNNING", "STOPPED_SAFE"}:
            continue
        candidates.append(
            (
                str(operation.get("started_at") or ""),
                child.name,
                operation,
            )
        )

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    operation = candidates[-1][2]

    epoch_id = operation.get("epoch_id")
    run_id = operation.get("retrieval_run_id")
    if not isinstance(epoch_id, str) or not isinstance(run_id, str):
        return None

    partitions = load_canonical_partitions()
    total_pages = sum(item.max_page + 1 for item in partitions)
    total_partitions = len(partitions)
    expected_max = {
        (item.query_id, item.partition_id): item.max_page for item in partitions
    }

    store_path = epoch_store_path(root, epoch_id)
    if not store_path.is_file() or store_path.is_symlink():
        return None

    uri = f"file:{store_path.as_posix()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=1.0) as connection:
        connection.row_factory = sqlite3.Row
        completed_pages = int(
            connection.execute(
                "SELECT COUNT(*) FROM page_commits WHERE run_id = ?",
                (run_id,),
            ).fetchone()[0]
        )
        rows = connection.execute(
            """
            SELECT query_id, partition_id, last_completed_page, updated_at
            FROM checkpoints
            WHERE run_id = ?
            ORDER BY updated_at, query_id, partition_id
            """,
            (run_id,),
        ).fetchall()

    completed_partitions = sum(
        1
        for row in rows
        if int(row["last_completed_page"])
        >= expected_max.get((str(row["query_id"]), str(row["partition_id"])), 10**9)
    )
    latest = rows[-1] if rows else None
    query_id = str(latest["query_id"]) if latest is not None else None
    partition_id = str(latest["partition_id"]) if latest is not None else None
    last_completed_page = int(latest["last_completed_page"]) if latest is not None else None
    max_page = (
        expected_max.get((query_id, partition_id))
        if query_id is not None and partition_id is not None
        else None
    )

    return _ProgressSnapshot(
        completed_pages=completed_pages,
        total_pages=total_pages,
        completed_partitions=completed_partitions,
        total_partitions=total_partitions,
        query_id=query_id,
        partition_id=partition_id,
        last_completed_page=last_completed_page,
        max_page=max_page,
        elapsed_seconds=elapsed_seconds,
    )


def _format_progress(snapshot: _ProgressSnapshot) -> str:
    percent = (
        0
        if snapshot.total_pages <= 0
        else min(100, int(snapshot.completed_pages * 100 / snapshot.total_pages))
    )
    minutes, seconds = divmod(snapshot.elapsed_seconds, 60)
    elapsed = f"{minutes:02d}:{seconds:02d}"
    parts = [
        f"[HH {percent:3d}%]",
        f"pages {snapshot.completed_pages}/{snapshot.total_pages}",
        f"partitions {snapshot.completed_partitions}/{snapshot.total_partitions}",
    ]
    if (
        snapshot.query_id is not None
        and snapshot.partition_id is not None
        and snapshot.last_completed_page is not None
    ):
        page_suffix = (
            f"/{snapshot.max_page}" if snapshot.max_page is not None else ""
        )
        parts.append(
            "last "
            f"{snapshot.query_id}/{snapshot.partition_id} "
            f"page {snapshot.last_completed_page}{page_suffix}"
        )
    if snapshot.completed_pages >= snapshot.total_pages > 0:
        parts.append("finalizing")
    parts.append(f"elapsed {elapsed}")
    return " | ".join(parts)


def _emit_plan(result: OperationPlan, *, machine: bool) -> None:
    if machine:
        print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
        return
    if result.state is OperationState.READY:
        print("HH Operator is ready.")
    elif result.state is OperationState.RUNNING:
        print("HH search has saved progress and will resume on the next run.")
    elif result.state is OperationState.BOOTSTRAP_REQUIRED:
        print("HH baseline is not established. Run .\\hh.ps1 recover once.")
    elif result.state is OperationState.RECOVERY_REQUIRED:
        print("HH recovery is required before the next search. Run .\\hh.ps1 recover.")
    else:
        print("HH Operator stopped safely because local state needs attention.")


def _emit_result(result: OperationResult, *, machine: bool) -> None:
    if machine:
        print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
        return
    if result.state is OperationState.RESULTS_READY:
        new_count = int(result.counts.get("new", 0))
        changed_count = int(result.counts.get("changed", 0))
        ready_count = int(result.counts.get("ready", 0))
        print("Search complete")
        print(f"{new_count} new")
        print(f"{changed_count} changed")
        print(f"{ready_count} vacancies ready for review")
    elif result.state is OperationState.NO_CHANGES:
        print("Search complete")
        print("0 vacancies ready for review")
    elif result.state is OperationState.BASELINE_ESTABLISHED:
        print("HH baseline established safely.")
        print("Normal incremental search can now run with .\\hh.ps1")
    elif result.state is OperationState.BOOTSTRAP_REQUIRED:
        print("HH baseline is not established. Run .\\hh.ps1 recover once.")
    elif result.state is OperationState.RECOVERY_REQUIRED:
        print("HH recovery is required. Run .\\hh.ps1 recover explicitly.")
    else:
        print("Search stopped safely.")
        print(f"Reason: {result.reason_code.value}")
        print("Progress is saved.")
        print("Run the same command again to continue.")


def _emit_qualification_result(result: QualificationResult, *, machine: bool) -> None:
    if machine:
        print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
        return
    if result.state is QualificationState.NO_CANDIDATES:
        print("Qualification complete")
        print("0 new or changed HH vacancies to qualify")
        return
    print("Qualification complete")
    print(f"{int(result.counts.get('exact_history_duplicates', 0))} history duplicates excluded")
    print(f"{int(result.counts.get('semantic_evaluated', 0))} vacancies reviewed")
    print(f"{int(result.counts.get('actionable', 0))} actionable IDs")
    deferred = int(result.counts.get("deferred_jit_limit", 0))
    if deferred:
        print(f"{deferred} deferred by JIT limit")


def _emit_safe_failure(
    reason_code: ReasonCode,
    *,
    machine: bool,
    unexpected: bool = False,
    failure_kind: FailureKind | None = None,
) -> int:
    if machine:
        print(
            json.dumps(
                {
                    "state": OperationState.STOPPED_SAFE.value,
                    "reason_code": reason_code.value,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    else:
        print("Search stopped safely.")
        print(f"Reason: {reason_code.value}")
        if failure_kind is not None:
            print(f"Failure: {failure_kind.value}")
        print("Progress is saved.")
        print("Run the same command again to continue.")
    return 1 if unexpected else 2


def _emit_qualification_failure(
    reason_code: QualificationReasonCode,
    *,
    machine: bool,
    unexpected: bool = False,
) -> int:
    if machine:
        print(
            json.dumps(
                {
                    "state": QualificationState.STOPPED_SAFE.value,
                    "reason_code": reason_code.value,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    else:
        print("Qualification stopped safely.")
        print(f"Reason: {reason_code.value}")
        print("No actionable IDs were emitted.")
    return 1 if unexpected else 2


def _plan_exit_code(result: OperationPlan) -> int:
    if result.state in {OperationState.READY, OperationState.RUNNING}:
        return 0
    if result.state in {OperationState.BOOTSTRAP_REQUIRED, OperationState.RECOVERY_REQUIRED}:
        return 3
    return 2


def _result_exit_code(result: OperationResult) -> int:
    if result.state in {
        OperationState.RESULTS_READY,
        OperationState.NO_CHANGES,
        OperationState.BASELINE_ESTABLISHED,
    }:
        return 0
    if result.state in {OperationState.BOOTSTRAP_REQUIRED, OperationState.RECOVERY_REQUIRED}:
        return 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
