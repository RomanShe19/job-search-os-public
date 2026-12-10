from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

from .operational_runtime import (
    CanonicalPartition,
    expected_partitions,
    load_canonical_partitions,
    operational_contract_ref,
    run_retrieval,
)
from .operator_models import (
    CandidateBatchItem,
    EpochManifest,
    OperationMode,
    OperationPlan,
    OperationResult,
    OperationState,
    ReasonCode,
)
from .operator_state import (
    CANDIDATE_BATCH_SCHEMA_VERSION,
    OPERATOR_STATE_SCHEMA_VERSION,
    OperatorLock,
    OperatorStateError,
    create_epoch,
    create_operation,
    default_runtime_root,
    epoch_store_path,
    operation_dir,
    read_active,
    read_candidate_batch_bytes,
    read_epoch_manifest,
    read_operation,
    validate_runtime_root,
    write_active,
    write_candidate_batch,
    write_epoch_manifest,
    write_operation,
)
from .phase14 import Phase14InputError, build_handoff_candidates
from .phase5 import SQLiteRetrievalStore
from .phase18 import (
    DEFAULT_MAX_RECENCY_DAYS,
    DEFAULT_OVERLAP_DAYS,
    IncrementalDisposition,
    IncrementalRunResult,
    IncrementalRunState,
    Phase18IncrementalStore,
)

OPERATOR_PHASE18_SCOPE = "hh-operator-v1"
_EPOCH_STATE_STAGING = "STAGING"
_EPOCH_STATE_TRUSTED = "TRUSTED"
_OPERATION_RUNNING = "RUNNING"
_OPERATION_COMPLETE = "COMPLETE"
_OPERATION_STOPPED = "STOPPED_SAFE"


class OperatorServiceError(RuntimeError):
    """Raised when the Operator cannot safely continue."""

    def __init__(self, message: str, reason_code: ReasonCode) -> None:
        super().__init__(message)
        self.reason_code = reason_code


def _now() -> datetime:
    return datetime.now(UTC)


def _timestamp() -> str:
    return _now().isoformat().replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    stamp = _now().strftime("%Y%m%dT%H%M%S")
    return f"{prefix}-{stamp}-{uuid.uuid4().hex[:10]}"


def _current_contract() -> tuple[tuple[CanonicalPartition, ...], str]:
    partitions = load_canonical_partitions()
    return partitions, operational_contract_ref(partitions)


def plan(runtime_root: str | Path | None = None) -> OperationPlan:
    root = validate_runtime_root(runtime_root or default_runtime_root())
    partitions, contract_ref = _current_contract()
    del partitions
    try:
        active = read_active(root)
        if active is None:
            return OperationPlan(
                mode=OperationMode.ROUTINE,
                state=OperationState.BOOTSTRAP_REQUIRED,
                reason="No trusted HH baseline exists. Run explicit recovery once to establish it.",
                reason_code=ReasonCode.NO_ACTIVE_EPOCH,
                active_epoch_id=None,
                lookback_days=None,
                resume_run_id=None,
                operational_contract_ref=contract_ref,
            )
        epoch_id = str(active["epoch_id"])
        manifest = read_epoch_manifest(root, epoch_id)
        store_path = epoch_store_path(root, epoch_id)
        if not store_path.exists() or store_path.is_symlink():
            return _invalid_plan(contract_ref, epoch_id, ReasonCode.ACTIVE_EPOCH_MISSING)
        if manifest.state != _EPOCH_STATE_TRUSTED:
            return _invalid_plan(contract_ref, epoch_id, ReasonCode.LOCAL_STATE_INVALID)
        if active["operational_contract_ref"] != manifest.operational_contract_ref:
            return _invalid_plan(contract_ref, epoch_id, ReasonCode.LOCAL_STATE_INVALID)
        if manifest.operational_contract_ref != contract_ref:
            return OperationPlan(
                mode=OperationMode.ROUTINE,
                state=OperationState.RECOVERY_REQUIRED,
                reason="The accepted HH operational contract changed; explicit recovery is required.",
                reason_code=ReasonCode.CONTRACT_DRIFT,
                active_epoch_id=epoch_id,
                lookback_days=None,
                resume_run_id=None,
                operational_contract_ref=contract_ref,
            )
        recoverable = _recoverable_routine_runs(root, epoch_id, store_path)
        if len(recoverable) > 1:
            return _invalid_plan(contract_ref, epoch_id, ReasonCode.LOCAL_STATE_INVALID)
        if recoverable:
            run_id, lookback_days = recoverable[0]
            return OperationPlan(
                mode=OperationMode.ROUTINE,
                state=OperationState.RUNNING,
                reason="A saved HH run is incomplete and will resume from its checkpoints.",
                reason_code=ReasonCode.NONE,
                active_epoch_id=epoch_id,
                lookback_days=lookback_days,
                resume_run_id=run_id,
                operational_contract_ref=contract_ref,
            )
        lookback_days = _next_lookback_days(store_path)
        if lookback_days > DEFAULT_MAX_RECENCY_DAYS:
            return OperationPlan(
                mode=OperationMode.ROUTINE,
                state=OperationState.RECOVERY_REQUIRED,
                reason="The incremental lookback exceeds the accepted 30-day boundary.",
                reason_code=ReasonCode.LOOKBACK_EXCEEDED,
                active_epoch_id=epoch_id,
                lookback_days=lookback_days,
                resume_run_id=None,
                operational_contract_ref=contract_ref,
            )
        return OperationPlan(
            mode=OperationMode.ROUTINE,
            state=OperationState.READY,
            reason="Trusted epoch is ready for routine HH retrieval.",
            reason_code=ReasonCode.NONE,
            active_epoch_id=epoch_id,
            lookback_days=lookback_days,
            resume_run_id=None,
            operational_contract_ref=contract_ref,
        )
    except (OperatorStateError, sqlite3.DatabaseError, KeyError, TypeError, ValueError):
        return _invalid_plan(contract_ref, None, ReasonCode.LOCAL_STATE_INVALID)


def status(runtime_root: str | Path | None = None) -> OperationPlan:
    return plan(runtime_root)


def run(
    runtime_root: str | Path | None = None,
    *,
    source_specific_search_period_days: int | None = None,
) -> OperationResult:
    if source_specific_search_period_days not in (None, 30):
        raise OperatorServiceError(
            "source_specific_search_period_days only accepts 30.",
            ReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
        )
    root = validate_runtime_root(runtime_root or default_runtime_root())
    with OperatorLock(root):
        current_plan = plan(root)
        if current_plan.state in {
            OperationState.BOOTSTRAP_REQUIRED,
            OperationState.RECOVERY_REQUIRED,
            OperationState.STOPPED_SAFE,
        }:
            return OperationResult(
                operation_id=None,
                mode=OperationMode.ROUTINE,
                state=current_plan.state,
                retrieval_run_id=current_plan.resume_run_id,
                reason_code=current_plan.reason_code,
                lookback_days=current_plan.lookback_days,
                active_epoch_id=current_plan.active_epoch_id,
            )
        if current_plan.active_epoch_id is None:
            raise OperatorServiceError(
                "Planner returned no active epoch for a runnable operation.",
                ReasonCode.LOCAL_STATE_INVALID,
            )
        partitions, contract_ref = _current_contract()
        if contract_ref != current_plan.operational_contract_ref:
            raise OperatorServiceError(
                "Operational contract changed during planning.",
                ReasonCode.CONTRACT_DRIFT,
            )
        epoch_id = current_plan.active_epoch_id
        store_path = epoch_store_path(root, epoch_id)
        retrieval = SQLiteRetrievalStore(store_path)
        phase18 = Phase18IncrementalStore(retrieval)

        if current_plan.resume_run_id is not None:
            if source_specific_search_period_days is not None:
                saved_window = phase18.load_window(current_plan.resume_run_id)
                if saved_window.lookback_days != source_specific_search_period_days:
                    raise OperatorServiceError(
                        "Saved Phase18 window is immutable and differs from the requested source period.",
                        ReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
                    )
            run_id = current_plan.resume_run_id
            operation_id = f"op-{run_id}"
            operation = read_operation(root, operation_id)
            if operation.get("state") not in {_OPERATION_RUNNING, _OPERATION_STOPPED}:
                raise OperatorServiceError(
                    "Saved operation state is inconsistent with the Phase18 run.",
                    ReasonCode.LOCAL_STATE_INVALID,
                )
            window = phase18.load_window(run_id)
            write_operation(
                root,
                operation_id,
                _operation_document(
                    mode=OperationMode.ROUTINE,
                    epoch_id=epoch_id,
                    run_id=run_id,
                    contract_ref=contract_ref,
                    state=_OPERATION_RUNNING,
                    started_at=str(operation.get("started_at") or _timestamp()),
                ),
            )
        else:
            run_id = _new_id("hh-inc")
            operation_id = f"op-{run_id}"
            create_operation(root, operation_id)
            started_at = _timestamp()
            write_operation(
                root,
                operation_id,
                _operation_document(
                    mode=OperationMode.ROUTINE,
                    epoch_id=epoch_id,
                    run_id=run_id,
                    contract_ref=contract_ref,
                    state=_OPERATION_RUNNING,
                    started_at=started_at,
                ),
            )
            window = phase18.begin_run(
                run_id=run_id,
                scope_revision=OPERATOR_PHASE18_SCOPE,
                started_at=_now(),
                source_specific_search_period_days=source_specific_search_period_days,
            )
        if window.state is IncrementalRunState.FULL_RECOVERY_REQUIRED:
            write_operation(
                root,
                operation_id,
                _operation_document(
                    mode=OperationMode.ROUTINE,
                    epoch_id=epoch_id,
                    run_id=run_id,
                    contract_ref=contract_ref,
                    state=_OPERATION_STOPPED,
                    started_at=str(read_operation(root, operation_id).get("started_at")),
                    reason_code=ReasonCode.LOOKBACK_EXCEEDED,
                ),
            )
            return OperationResult(
                operation_id=operation_id,
                mode=OperationMode.ROUTINE,
                state=OperationState.RECOVERY_REQUIRED,
                retrieval_run_id=run_id,
                reason_code=ReasonCode.LOOKBACK_EXCEEDED,
                lookback_days=window.lookback_days,
                active_epoch_id=epoch_id,
            )
        try:
            if window.state is IncrementalRunState.RUNNING:
                run_retrieval(
                    retrieval,
                    partitions,
                    run_id=run_id,
                    scope_revision=OPERATOR_PHASE18_SCOPE,
                    window=window,
                )
                completed_at = _now()
            elif window.state is IncrementalRunState.COMPLETE:
                completed_at = _completed_at_for_run(store_path, run_id)
            else:
                raise OperatorServiceError(
                    "Phase18 run is not resumable by ROUTINE.",
                    ReasonCode.LOCAL_STATE_INVALID,
                )
            result = phase18.finalize_run(
                run_id=run_id,
                expected_partitions=expected_partitions(partitions),
                completed_at=completed_at,
            )
            batch_ref, digest = _materialize_candidate_batch(
                root=root,
                operation_id=operation_id,
                store_path=store_path,
                contract_ref=contract_ref,
                result=result,
            )
        except Exception:
            _mark_operation_stopped_best_effort(
                root,
                operation_id,
                OperationMode.ROUTINE,
                epoch_id,
                run_id,
                contract_ref,
            )
            raise
        counts = {
            "new": result.new_count,
            "changed": result.changed_count,
            "unchanged": result.unchanged_count,
            "ready": result.candidate_count,
        }
        write_operation(
            root,
            operation_id,
            {
                **_operation_document(
                    mode=OperationMode.ROUTINE,
                    epoch_id=epoch_id,
                    run_id=run_id,
                    contract_ref=contract_ref,
                    state=_OPERATION_COMPLETE,
                    started_at=str(read_operation(root, operation_id).get("started_at")),
                ),
                "completed_at": _timestamp(),
                "counts": counts,
                "candidate_batch_ref": batch_ref,
                "output_digest": digest,
                "phase18_output_digest": result.output_digest,
            },
        )
        return OperationResult(
            operation_id=operation_id,
            mode=OperationMode.ROUTINE,
            state=(
                OperationState.RESULTS_READY
                if result.candidate_count
                else OperationState.NO_CHANGES
            ),
            retrieval_run_id=run_id,
            counts=counts,
            candidate_batch_ref=batch_ref,
            output_digest=digest,
            reason_code=ReasonCode.NONE,
            lookback_days=window.lookback_days,
            active_epoch_id=epoch_id,
        )


def recover(runtime_root: str | Path | None = None) -> OperationResult:
    root = validate_runtime_root(runtime_root or default_runtime_root())
    with OperatorLock(root):
        partitions, contract_ref = _current_contract()
        previous_active = read_active(root)
        epoch_id = _new_id("epoch")
        create_epoch(root, epoch_id)
        created_at = _timestamp()
        manifest = EpochManifest(
            schema_version=OPERATOR_STATE_SCHEMA_VERSION,
            epoch_id=epoch_id,
            state=_EPOCH_STATE_STAGING,
            operational_contract_ref=contract_ref,
            created_at=created_at,
            activated_at=None,
            baseline_run_id=None,
            baseline_output_digest=None,
        )
        write_epoch_manifest(root, manifest)
        run_id = _new_id("hh-base")
        operation_id = f"op-{run_id}"
        create_operation(root, operation_id)
        write_operation(
            root,
            operation_id,
            _operation_document(
                mode=OperationMode.FULL_RECOVERY,
                epoch_id=epoch_id,
                run_id=run_id,
                contract_ref=contract_ref,
                state=_OPERATION_RUNNING,
                started_at=_timestamp(),
            ),
        )
        store_path = epoch_store_path(root, epoch_id)
        retrieval = SQLiteRetrievalStore(store_path)
        phase18 = Phase18IncrementalStore(retrieval)
        window = phase18.begin_run(
            run_id=run_id,
            scope_revision=OPERATOR_PHASE18_SCOPE,
            started_at=_now(),
        )
        if not window.is_baseline or window.requires_full_recovery:
            raise OperatorServiceError(
                "Fresh recovery epoch did not establish baseline semantics.",
                ReasonCode.LOCAL_STATE_INVALID,
            )
        try:
            run_retrieval(
                retrieval,
                partitions,
                run_id=run_id,
                scope_revision=OPERATOR_PHASE18_SCOPE,
                window=window,
            )
            result = phase18.finalize_run(
                run_id=run_id,
                expected_partitions=expected_partitions(partitions),
                completed_at=_now(),
            )
            _verify_recovery_read_back(store_path, run_id, result)
            trusted = EpochManifest(
                schema_version=OPERATOR_STATE_SCHEMA_VERSION,
                epoch_id=epoch_id,
                state=_EPOCH_STATE_TRUSTED,
                operational_contract_ref=contract_ref,
                created_at=created_at,
                activated_at=_timestamp(),
                baseline_run_id=run_id,
                baseline_output_digest=result.output_digest,
            )
            write_epoch_manifest(root, trusted)
            if read_epoch_manifest(root, epoch_id) != trusted:
                raise OperatorServiceError(
                    "Recovery epoch read-back failed before activation.",
                    ReasonCode.ARTIFACT_INTEGRITY_FAILED,
                )
            counts = {"baseline_unique": result.current_unique_id_count}
            write_operation(
                root,
                operation_id,
                {
                    **_operation_document(
                        mode=OperationMode.FULL_RECOVERY,
                        epoch_id=epoch_id,
                        run_id=run_id,
                        contract_ref=contract_ref,
                        state=_OPERATION_COMPLETE,
                        started_at=str(read_operation(root, operation_id).get("started_at")),
                    ),
                    "completed_at": _timestamp(),
                    "counts": counts,
                    "baseline_output_digest": result.output_digest,
                },
            )
            write_active(root, epoch_id=epoch_id, operational_contract_ref=contract_ref)
        except Exception:
            _mark_operation_stopped_best_effort(
                root,
                operation_id,
                OperationMode.FULL_RECOVERY,
                epoch_id,
                run_id,
                contract_ref,
            )
            if read_active(root) != previous_active:
                raise OperatorServiceError(
                    "Recovery failure changed active epoch unexpectedly.",
                    ReasonCode.ARTIFACT_INTEGRITY_FAILED,
                )
            raise
        return OperationResult(
            operation_id=operation_id,
            mode=OperationMode.FULL_RECOVERY,
            state=OperationState.BASELINE_ESTABLISHED,
            retrieval_run_id=run_id,
            counts=counts,
            candidate_batch_ref=None,
            output_digest=result.output_digest,
            reason_code=ReasonCode.NONE,
            lookback_days=window.lookback_days,
            active_epoch_id=epoch_id,
        )


def _materialize_candidate_batch(
    *,
    root: Path,
    operation_id: str,
    store_path: Path,
    contract_ref: str,
    result: IncrementalRunResult,
) -> tuple[str, str]:
    try:
        normalized = build_handoff_candidates(
            retrieval_store_path=store_path,
            run_id=result.run_id,
            phase10_store_path=None,
        )
    except Phase14InputError:
        if result.candidate_count != 0:
            raise
        normalized = ()
    by_id = {item.vacancy_id: item for item in normalized}
    if len(by_id) != len(normalized):
        raise OperatorServiceError(
            "Phase14 normalization returned duplicate vacancy identities.",
            ReasonCode.CANDIDATE_SET_MISMATCH,
        )
    delta_ids = {candidate.vacancy_id for candidate in result.candidates}
    if len(delta_ids) != len(result.candidates):
        raise OperatorServiceError(
            "Phase18 delta contains duplicate vacancy identities.",
            ReasonCode.CANDIDATE_SET_MISMATCH,
        )
    if delta_ids - set(by_id):
        raise OperatorServiceError(
            "Phase14 normalization does not exactly cover the Phase18 delta.",
            ReasonCode.CANDIDATE_SET_MISMATCH,
        )
    items: list[CandidateBatchItem] = []
    for incremental in sorted(result.candidates, key=lambda item: int(item.vacancy_id)):
        if incremental.disposition not in {
            IncrementalDisposition.NEW,
            IncrementalDisposition.CHANGED,
        }:
            raise OperatorServiceError(
                "CandidateBatch attempted to include a non-actionable Phase18 disposition.",
                ReasonCode.CANDIDATE_SET_MISMATCH,
            )
        candidate = by_id[incremental.vacancy_id]
        candidate_dict = candidate.as_dict()
        if candidate.full_jd is not None or candidate.full_jd_source_kind is not None:
            raise OperatorServiceError(
                "CandidateBatch unexpectedly contains full-JD evidence.",
                ReasonCode.ARTIFACT_INTEGRITY_FAILED,
            )
        _assert_safe_candidate_keys(candidate_dict)
        items.append(
            CandidateBatchItem(
                operator_batch_schema_version=CANDIDATE_BATCH_SCHEMA_VERSION,
                operation_id=operation_id,
                retrieval_run_id=result.run_id,
                operational_contract_ref=contract_ref,
                disposition=incremental.disposition.value,
                current_fingerprint=incremental.current_fingerprint,
                previous_fingerprint=incremental.previous_fingerprint,
                candidate=candidate_dict,
            )
        )
    if {item.candidate["vacancy_id"] for item in items} != delta_ids:
        raise OperatorServiceError(
            "CandidateBatch identities differ from the Phase18 delta.",
            ReasonCode.CANDIDATE_SET_MISMATCH,
        )
    existing = operation_dir(root, operation_id) / "candidate_batch.jsonl"
    if existing.exists():
        raw = read_candidate_batch_bytes(root, operation_id)
        expected = _encode_candidate_items(items)
        if raw != expected:
            raise OperatorServiceError(
                "Existing CandidateBatch differs from deterministic reconstruction.",
                ReasonCode.ARTIFACT_INTEGRITY_FAILED,
            )
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        return existing.relative_to(root).as_posix(), digest
    return write_candidate_batch(root, operation_id, items)


def _encode_candidate_items(items: Sequence[CandidateBatchItem]) -> bytes:
    text = "".join(
        json.dumps(
            item.as_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
        for item in items
    )
    return text.encode("utf-8")


def _verify_recovery_read_back(
    store_path: Path,
    run_id: str,
    result: IncrementalRunResult,
) -> None:
    retrieval = SQLiteRetrievalStore(store_path)
    phase18 = Phase18IncrementalStore(retrieval)
    window = phase18.load_window(run_id)
    if window.state is not IncrementalRunState.COMPLETE:
        raise OperatorServiceError(
            "Recovery baseline is not terminal after finalization.",
            ReasonCode.ARTIFACT_INTEGRITY_FAILED,
        )
    with sqlite3.connect(store_path) as connection:
        row = connection.execute(
            "SELECT output_digest FROM phase18_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    if row is None or row[0] != result.output_digest:
        raise OperatorServiceError(
            "Recovery baseline digest read-back failed.",
            ReasonCode.ARTIFACT_INTEGRITY_FAILED,
        )


def _recoverable_routine_runs(
    root: Path,
    epoch_id: str,
    store_path: Path,
) -> list[tuple[str, int]]:
    phase_rows = _phase18_nonterminal_or_complete_rows(store_path)
    phase_by_id = {run_id: (state, lookback) for run_id, state, lookback in phase_rows}
    operations_root = root / "operations"
    if not operations_root.exists():
        running = [row for row in phase_rows if row[1] == IncrementalRunState.RUNNING.value]
        if running:
            raise OperatorStateError("RUNNING Phase18 state has no Operator operation.")
        return []
    if operations_root.is_symlink():
        raise OperatorStateError("Operations directory must not be a symlink.")
    recoverable: list[tuple[str, int]] = []
    for child in sorted(operations_root.iterdir(), key=lambda item: item.name):
        if not child.is_dir() or child.is_symlink():
            raise OperatorStateError("Operation state contains an unsafe directory entry.")
        operation_id = child.name
        operation = read_operation(root, operation_id)
        if (
            operation.get("mode") != OperationMode.ROUTINE.value
            or operation.get("epoch_id") != epoch_id
            or operation.get("state") not in {_OPERATION_RUNNING, _OPERATION_STOPPED}
        ):
            continue
        run_id = operation.get("retrieval_run_id")
        if not isinstance(run_id, str) or f"op-{run_id}" != operation_id:
            raise OperatorStateError("Operation-to-run identity is inconsistent.")
        phase = phase_by_id.get(run_id)
        if phase is None:
            raise OperatorStateError("Incomplete operation has no matching Phase18 run.")
        state, lookback = phase
        if state in {IncrementalRunState.RUNNING.value, IncrementalRunState.COMPLETE.value}:
            recoverable.append((run_id, lookback))
    running_ids = {
        run_id
        for run_id, state, _lookback in phase_rows
        if state == IncrementalRunState.RUNNING.value
    }
    recoverable_ids = {run_id for run_id, _lookback in recoverable}
    if running_ids - recoverable_ids:
        raise OperatorStateError("RUNNING Phase18 state has no matching Operator operation.")
    return recoverable


def _phase18_nonterminal_or_complete_rows(store_path: Path) -> list[tuple[str, str, int]]:
    with sqlite3.connect(f"file:{store_path}?mode=ro", uri=True) as connection:
        rows = connection.execute(
            """
            SELECT run_id, state, lookback_days FROM phase18_runs
            WHERE scope_revision = ?
              AND state IN (?, ?)
            ORDER BY started_at, run_id
            """,
            (
                OPERATOR_PHASE18_SCOPE,
                IncrementalRunState.RUNNING.value,
                IncrementalRunState.COMPLETE.value,
            ),
        ).fetchall()
    return [(str(row[0]), str(row[1]), int(row[2])) for row in rows]


def _completed_at_for_run(store_path: Path, run_id: str) -> datetime:
    with sqlite3.connect(f"file:{store_path}?mode=ro", uri=True) as connection:
        row = connection.execute(
            "SELECT completed_at FROM phase18_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    if row is None or row[0] is None:
        raise OperatorStateError("Completed Phase18 run has no completion timestamp.")
    return datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))


def _next_lookback_days(store_path: Path) -> int:
    with sqlite3.connect(f"file:{store_path}?mode=ro", uri=True) as connection:
        row = connection.execute(
            """
            SELECT completed_at FROM phase18_runs
            WHERE scope_revision = ? AND state = ?
            ORDER BY completed_at DESC, run_id DESC LIMIT 1
            """,
            (OPERATOR_PHASE18_SCOPE, IncrementalRunState.COMPLETE.value),
        ).fetchone()
    if row is None:
        raise OperatorStateError("Trusted epoch has no completed Phase18 baseline.")
    previous = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
    elapsed = math.ceil((_now() - previous).total_seconds() / 86400)
    return max(1, elapsed + DEFAULT_OVERLAP_DAYS)


def _operation_document(
    *,
    mode: OperationMode,
    epoch_id: str,
    run_id: str,
    contract_ref: str,
    state: str,
    started_at: str,
    reason_code: ReasonCode = ReasonCode.NONE,
) -> dict[str, object]:
    return {
        "mode": mode.value,
        "state": state,
        "epoch_id": epoch_id,
        "retrieval_run_id": run_id,
        "operational_contract_ref": contract_ref,
        "started_at": started_at,
        "reason_code": reason_code.value,
    }


def _mark_operation_stopped_best_effort(
    root: Path,
    operation_id: str,
    mode: OperationMode,
    epoch_id: str,
    run_id: str,
    contract_ref: str,
) -> None:
    try:
        previous = read_operation(root, operation_id)
        write_operation(
            root,
            operation_id,
            _operation_document(
                mode=mode,
                epoch_id=epoch_id,
                run_id=run_id,
                contract_ref=contract_ref,
                state=_OPERATION_STOPPED,
                started_at=str(previous.get("started_at") or _timestamp()),
                reason_code=ReasonCode.RETRIEVAL_FAILED_CLOSED,
            ),
        )
    except Exception:
        return


def _invalid_plan(
    contract_ref: str,
    epoch_id: str | None,
    reason_code: ReasonCode,
) -> OperationPlan:
    return OperationPlan(
        mode=OperationMode.ROUTINE,
        state=OperationState.STOPPED_SAFE,
        reason="Local HH Operator state is inconsistent; no network retrieval was started.",
        reason_code=reason_code,
        active_epoch_id=epoch_id,
        lookback_days=None,
        resume_run_id=None,
        operational_contract_ref=contract_ref,
    )


def _assert_safe_candidate_keys(value: object) -> None:
    forbidden = {
        "cookie",
        "cookies",
        "authorization",
        "auth_headers",
        "headers",
        "raw_html",
        "authenticated_html",
        "session_secret",
        "ssr",
    }
    if isinstance(value, dict):
        for key, nested in value.items():
            if str(key).lower() in forbidden:
                raise OperatorServiceError(
                    "CandidateBatch contains a forbidden authenticated/runtime field.",
                    ReasonCode.ARTIFACT_INTEGRITY_FAILED,
                )
            _assert_safe_candidate_keys(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            _assert_safe_candidate_keys(nested)
