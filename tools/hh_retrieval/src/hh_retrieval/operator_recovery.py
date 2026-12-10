from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import operator_service as service
from .contracts import FailureKind
from .operational_runtime import OperationalRuntimeError, expected_partitions, run_retrieval
from .operator_models import EpochManifest, OperationMode, OperationResult, OperationState, ReasonCode
from .operator_state import (
    OperatorLock,
    OperatorStateError,
    create_epoch,
    create_operation,
    default_runtime_root,
    epoch_store_path,
    read_active,
    read_epoch_manifest,
    read_operation,
    validate_runtime_root,
    write_active,
    write_epoch_manifest,
    write_operation,
)
from .phase5 import SQLiteRetrievalStore
from .phase18 import IncrementalRunState, Phase18IncrementalStore


@dataclass(frozen=True, slots=True)
class _RecoveryResume:
    epoch_id: str
    run_id: str
    operation_id: str
    created_at: str
    started_at: str
    resume_count: int


def recover(runtime_root: str | Path | None = None) -> OperationResult:
    """Resume the newest compatible staging recovery, otherwise create one.

    Historical staging attempts remain immutable evidence. Only the newest compatible
    nonterminal attempt is resumed; activation remains atomic and occurs only after
    full Phase18 finalization plus read-back verification.
    """

    root = validate_runtime_root(runtime_root or default_runtime_root())
    with OperatorLock(root):
        partitions, contract_ref = service._current_contract()
        previous_active = read_active(root)
        resume = _latest_compatible_staging(root, contract_ref)

        if resume is None:
            epoch_id = service._new_id("epoch")
            create_epoch(root, epoch_id)
            created_at = service._timestamp()
            write_epoch_manifest(
                root,
                EpochManifest(
                    schema_version=service.OPERATOR_STATE_SCHEMA_VERSION,
                    epoch_id=epoch_id,
                    state=service._EPOCH_STATE_STAGING,
                    operational_contract_ref=contract_ref,
                    created_at=created_at,
                    activated_at=None,
                    baseline_run_id=None,
                    baseline_output_digest=None,
                ),
            )
            run_id = service._new_id("hh-base")
            operation_id = f"op-{run_id}"
            create_operation(root, operation_id)
            started_at = service._timestamp()
            resume_count = 0
            write_operation(
                root,
                operation_id,
                _operation_document(
                    epoch_id=epoch_id,
                    run_id=run_id,
                    contract_ref=contract_ref,
                    state=service._OPERATION_RUNNING,
                    started_at=started_at,
                    resume_count=resume_count,
                ),
            )
            store_path = epoch_store_path(root, epoch_id)
            retrieval = SQLiteRetrievalStore(store_path)
            phase18 = Phase18IncrementalStore(retrieval)
            window = phase18.begin_run(
                run_id=run_id,
                scope_revision=service.OPERATOR_PHASE18_SCOPE,
                started_at=service._now(),
            )
        else:
            epoch_id = resume.epoch_id
            run_id = resume.run_id
            operation_id = resume.operation_id
            created_at = resume.created_at
            started_at = resume.started_at
            resume_count = resume.resume_count + 1
            store_path = epoch_store_path(root, epoch_id)
            retrieval = SQLiteRetrievalStore(store_path)
            phase18 = Phase18IncrementalStore(retrieval)
            window = phase18.load_window(run_id)
            write_operation(
                root,
                operation_id,
                _operation_document(
                    epoch_id=epoch_id,
                    run_id=run_id,
                    contract_ref=contract_ref,
                    state=service._OPERATION_RUNNING,
                    started_at=started_at,
                    resume_count=resume_count,
                ),
            )

        if not window.is_baseline or window.requires_full_recovery:
            raise service.OperatorServiceError(
                "Recovery staging run does not have baseline semantics.",
                ReasonCode.LOCAL_STATE_INVALID,
            )

        try:
            if window.state is IncrementalRunState.RUNNING:
                run_retrieval(
                    retrieval,
                    partitions,
                    run_id=run_id,
                    scope_revision=service.OPERATOR_PHASE18_SCOPE,
                    window=window,
                )
                completed_at = service._now()
            elif window.state is IncrementalRunState.COMPLETE:
                completed_at = service._completed_at_for_run(store_path, run_id)
            else:
                raise service.OperatorServiceError(
                    "Recovery staging run is not resumable.",
                    ReasonCode.LOCAL_STATE_INVALID,
                )

            result = phase18.finalize_run(
                run_id=run_id,
                expected_partitions=expected_partitions(partitions),
                completed_at=completed_at,
            )
            service._verify_recovery_read_back(store_path, run_id, result)
            trusted = EpochManifest(
                schema_version=service.OPERATOR_STATE_SCHEMA_VERSION,
                epoch_id=epoch_id,
                state=service._EPOCH_STATE_TRUSTED,
                operational_contract_ref=contract_ref,
                created_at=created_at,
                activated_at=service._timestamp(),
                baseline_run_id=run_id,
                baseline_output_digest=result.output_digest,
            )
            write_epoch_manifest(root, trusted)
            if read_epoch_manifest(root, epoch_id) != trusted:
                raise service.OperatorServiceError(
                    "Recovery epoch read-back failed before activation.",
                    ReasonCode.ARTIFACT_INTEGRITY_FAILED,
                )
            counts = {"baseline_unique": result.current_unique_id_count}
            write_operation(
                root,
                operation_id,
                {
                    **_operation_document(
                        epoch_id=epoch_id,
                        run_id=run_id,
                        contract_ref=contract_ref,
                        state=service._OPERATION_COMPLETE,
                        started_at=started_at,
                        resume_count=resume_count,
                    ),
                    "completed_at": service._timestamp(),
                    "counts": counts,
                    "baseline_output_digest": result.output_digest,
                },
            )
            write_active(root, epoch_id=epoch_id, operational_contract_ref=contract_ref)
        except OperationalRuntimeError as exc:
            _mark_stopped(
                root,
                operation_id=operation_id,
                epoch_id=epoch_id,
                run_id=run_id,
                contract_ref=contract_ref,
                started_at=started_at,
                resume_count=resume_count,
                reason_code=_runtime_reason_code(exc.failure),
                failure=exc.failure,
            )
            _assert_active_unchanged(root, previous_active)
            raise
        except Exception:
            _mark_stopped(
                root,
                operation_id=operation_id,
                epoch_id=epoch_id,
                run_id=run_id,
                contract_ref=contract_ref,
                started_at=started_at,
                resume_count=resume_count,
                reason_code=ReasonCode.RETRIEVAL_FAILED_CLOSED,
                failure=None,
            )
            _assert_active_unchanged(root, previous_active)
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


def _latest_compatible_staging(root: Path, contract_ref: str) -> _RecoveryResume | None:
    operations_root = root / "operations"
    if not operations_root.exists():
        return None
    if operations_root.is_symlink():
        raise OperatorStateError("Operations directory must not be a symlink.")

    candidates: list[tuple[str, str, _RecoveryResume]] = []
    for child in operations_root.iterdir():
        if not child.is_dir() or child.is_symlink():
            raise OperatorStateError("Operation state contains an unsafe directory entry.")
        operation_id = child.name
        operation = read_operation(root, operation_id)
        if (
            operation.get("mode") != OperationMode.FULL_RECOVERY.value
            or operation.get("state") not in {service._OPERATION_RUNNING, service._OPERATION_STOPPED}
            or operation.get("operational_contract_ref") != contract_ref
        ):
            continue
        epoch_id = operation.get("epoch_id")
        run_id = operation.get("retrieval_run_id")
        if not isinstance(epoch_id, str) or not isinstance(run_id, str):
            raise OperatorStateError("Recovery operation identity is malformed.")
        manifest = read_epoch_manifest(root, epoch_id)
        if manifest.state != service._EPOCH_STATE_STAGING:
            continue
        store_path = epoch_store_path(root, epoch_id)
        if not store_path.is_file() or store_path.is_symlink():
            raise OperatorStateError("Recovery staging store is missing or unsafe.")
        phase18 = Phase18IncrementalStore(SQLiteRetrievalStore(store_path))
        window = phase18.load_window(run_id)
        if (
            not window.is_baseline
            or window.requires_full_recovery
            or window.state not in {IncrementalRunState.RUNNING, IncrementalRunState.COMPLETE}
        ):
            continue
        started_at = str(operation.get("started_at") or "")
        if not started_at:
            raise OperatorStateError("Recovery operation started_at is missing.")
        raw_resume_count = operation.get("resume_count", 0)
        if isinstance(raw_resume_count, bool) or not isinstance(raw_resume_count, int) or raw_resume_count < 0:
            raise OperatorStateError("Recovery operation resume_count is invalid.")
        candidate = _RecoveryResume(
            epoch_id=epoch_id,
            run_id=run_id,
            operation_id=operation_id,
            created_at=manifest.created_at,
            started_at=started_at,
            resume_count=raw_resume_count,
        )
        candidates.append((started_at, operation_id, candidate))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


def _operation_document(
    *,
    epoch_id: str,
    run_id: str,
    contract_ref: str,
    state: str,
    started_at: str,
    resume_count: int,
    reason_code: ReasonCode = ReasonCode.NONE,
    failure: FailureKind | None = None,
) -> dict[str, object]:
    document = service._operation_document(
        mode=OperationMode.FULL_RECOVERY,
        epoch_id=epoch_id,
        run_id=run_id,
        contract_ref=contract_ref,
        state=state,
        started_at=started_at,
        reason_code=reason_code,
    )
    document["resume_count"] = resume_count
    if failure is not None:
        document["failure_kind"] = failure.value
    return document


def _mark_stopped(
    root: Path,
    *,
    operation_id: str,
    epoch_id: str,
    run_id: str,
    contract_ref: str,
    started_at: str,
    resume_count: int,
    reason_code: ReasonCode,
    failure: FailureKind | None,
) -> None:
    try:
        write_operation(
            root,
            operation_id,
            _operation_document(
                epoch_id=epoch_id,
                run_id=run_id,
                contract_ref=contract_ref,
                state=service._OPERATION_STOPPED,
                started_at=started_at,
                resume_count=resume_count,
                reason_code=reason_code,
                failure=failure,
            ),
        )
    except Exception:
        return


def _assert_active_unchanged(root: Path, previous_active: dict[str, object] | None) -> None:
    if read_active(root) != previous_active:
        raise service.OperatorServiceError(
            "Recovery failure changed active epoch unexpectedly.",
            ReasonCode.ARTIFACT_INTEGRITY_FAILED,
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
