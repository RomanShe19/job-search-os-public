from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

from .cohort_receipt import (
    CohortReceiptError,
    build_cohort_receipt,
    read_cohort_receipt,
    write_cohort_receipt,
)
from .operator_models import OperationResult, OperationState
from .operator_service import run as run_routine
from .operator_state import default_runtime_root, read_active, validate_runtime_root
from .qualification_cohort import (
    ExactCandidateBatch,
    list_completed_routine_batches,
    load_candidate_batch_by_operation,
)
from .qualification_config import QualificationConfigError, load_qualification_config
from .qualification_inputs import QualificationInputError, QualificationIntegrityError
from .qualification_process import drain_semantic_backlog_locked
from .qualification_reconcile import reconcile_candidate_batch
from .qualification_service import SemanticEvaluator
from .qualification_state import default_qualification_root, validate_qualification_root
from .qualification_work_state import (
    ProcessLock,
    QualificationWorkStateError,
    read_work_state,
    write_work_state,
)
from .verification_obligations import (
    VerificationObligationError,
    derive_verification_obligations,
)
from .verification_progress import (
    VerificationProgressError,
    VerificationProgressResult,
    drain_pending_verifications_locked,
)
from .verification_service import ExactFetcher, PreparationVerifier, SemanticVerifier
from .verification_state import default_verification_root, validate_verification_root

RoutineRunner = Callable[[str | Path | None], OperationResult]


class ProcessServiceError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ProcessResult:
    state: str
    reason_code: str
    retrieval_state: str | None
    retrieval_operation_id: str | None
    retrieval_new: int
    retrieval_changed: int
    cohorts: int
    chunks: int
    semantic_reviewed: int
    semantic_pending: int
    verification_resolved: int
    verification_pending: int
    history_duplicates: int
    network_blocker: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "reason_code": self.reason_code,
            "retrieval_state": self.retrieval_state,
            "retrieval_operation_id": self.retrieval_operation_id,
            "retrieval_new": self.retrieval_new,
            "retrieval_changed": self.retrieval_changed,
            "cohorts": self.cohorts,
            "chunks": self.chunks,
            "semantic_reviewed": self.semantic_reviewed,
            "semantic_pending": self.semantic_pending,
            "verification_resolved": self.verification_resolved,
            "verification_pending": self.verification_pending,
            "history_duplicates": self.history_duplicates,
            "network_blocker": self.network_blocker,
        }


@dataclass(frozen=True, slots=True)
class _BacklogSnapshot:
    operation_ids: tuple[str, ...]
    semantic_pending: int
    verification_pending: int
    stopped_reason: str | None = None


def process(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    verification_root: str | Path | None = None,
    qualification_config: str | Path | None = None,
    repo_root: str | Path | None = None,
    now: datetime | None = None,
    semantic_evaluator: SemanticEvaluator | None = None,
    fetcher: ExactFetcher | None = None,
    semantic_verifier: SemanticVerifier | None = None,
    final_verifier: PreparationVerifier | None = None,
    sleeper=time.sleep,
    routine_runner: RoutineRunner = run_routine,
    source_specific_search_period_days: int | None = None,
) -> ProcessResult:
    """Canonical one-invocation HH progression owner. Never performs FULL_RECOVERY."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    oroot = validate_runtime_root(operator_root or default_runtime_root())
    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    vroot = validate_verification_root(verification_root or default_verification_root())

    with ProcessLock(qroot):
        try:
            config = load_qualification_config(qroot, qualification_config)
        except QualificationConfigError as exc:
            raise ProcessServiceError(str(exc)) from exc
        if not config.uses_structured_fact_pack:
            raise ProcessServiceError(
                "Canonical HH process requires an accepted Structured Master Fact Pack."
            )

        _prune_receipted_work_state(
            operator_root=oroot,
            qualification_root=qroot,
        )

        snapshot = _backlog_snapshot(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
        )
        if snapshot.stopped_reason is not None:
            return _stopped_result(
                snapshot=snapshot,
                reason=snapshot.stopped_reason,
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )

        # A discovered cohort with fully durable semantic+verification evidence but no
        # completion receipt is lifecycle backlog. Finalize it before a fresh ROUTINE.
        _write_lifecycle_receipts(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
            operation_ids=snapshot.operation_ids,
        )
        snapshot = _backlog_snapshot(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
        )

        had_backlog = bool(snapshot.semantic_pending or snapshot.verification_pending)
        scope_ids = snapshot.operation_ids
        verification_resolved = 0
        network_blocker: str | None = None
        network_enabled = True
        verified_before_semantic = False

        # Verification-only recovery still progresses immediately. If any semantic work
        # remains, exact verification is deliberately deferred until semantic reaches zero.
        if snapshot.semantic_pending == 0 and snapshot.verification_pending:
            progress = _verify_progress(
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
                qualification_config=qualification_config,
                repo_root=repo_root,
                operation_ids=scope_ids,
                now=now,
                fetcher=fetcher,
                semantic_verifier=semantic_verifier,
                final_verifier=final_verifier,
                sleeper=sleeper,
            )
            verified_before_semantic = True
            verification_resolved += progress.resolved_this_invocation
            if progress.state == "STOPPED_SAFE":
                network_enabled = False
                network_blocker = progress.reason_code

        semantic = _semantic_progress(
            operator_root=oroot,
            qualification_root=qroot,
            config_path=qualification_config,
            repo_root=repo_root,
            now=current,
            semantic_evaluator=semantic_evaluator,
            after_chunk=None,
        )
        if semantic.state == "STOPPED_SAFE":
            final = _backlog_snapshot(
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )
            return _finish_result(
                state="STOPPED_SAFE",
                reason_code=semantic.reason_code,
                retrieval=None,
                snapshot=final,
                semantic=semantic,
                verification_resolved=verification_resolved,
                network_blocker=network_blocker,
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )

        if network_enabled and not verified_before_semantic:
            progress = _verify_progress(
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
                qualification_config=qualification_config,
                repo_root=repo_root,
                operation_ids=scope_ids,
                now=now,
                fetcher=fetcher,
                semantic_verifier=semantic_verifier,
                final_verifier=final_verifier,
                sleeper=sleeper,
            )
            verification_resolved += progress.resolved_this_invocation
            if progress.state == "STOPPED_SAFE":
                network_enabled = False
                network_blocker = progress.reason_code

        after_existing = _backlog_snapshot(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
        )
        if had_backlog:
            complete = (
                after_existing.semantic_pending == 0
                and after_existing.verification_pending == 0
            )
            return _finish_result(
                state="COMPLETE" if complete else "STOPPED_SAFE",
                reason_code="NONE" if complete else network_blocker or "INCOMPLETE",
                retrieval=None,
                snapshot=after_existing,
                semantic=semantic,
                verification_resolved=verification_resolved,
                network_blocker=network_blocker,
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )

        if source_specific_search_period_days not in (None, 30):
            raise ProcessServiceError("source_specific_search_period_days only accepts 30.")
        if source_specific_search_period_days is not None and routine_runner is run_routine:
            retrieval = run_routine(
                oroot,
                source_specific_search_period_days=source_specific_search_period_days,
            )
        else:
            retrieval = routine_runner(oroot)
        if retrieval.state is OperationState.NO_CHANGES:
            final = _backlog_snapshot(
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )
            return _finish_result(
                state="COMPLETE",
                reason_code="NONE",
                retrieval=retrieval,
                snapshot=final,
                semantic=semantic,
                verification_resolved=verification_resolved,
                network_blocker=None,
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )
        if retrieval.state is not OperationState.RESULTS_READY or retrieval.operation_id is None:
            final = _backlog_snapshot(
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )
            return _finish_result(
                state="STOPPED_SAFE",
                reason_code=retrieval.reason_code.value,
                retrieval=retrieval,
                snapshot=final,
                semantic=semantic,
                verification_resolved=verification_resolved,
                network_blocker=None,
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )

        new_snapshot = _backlog_snapshot(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
        )
        scope_ids = new_snapshot.operation_ids
        semantic = _semantic_progress(
            operator_root=oroot,
            qualification_root=qroot,
            config_path=qualification_config,
            repo_root=repo_root,
            now=current,
            semantic_evaluator=semantic_evaluator,
            after_chunk=None,
        )
        if semantic.state == "STOPPED_SAFE":
            final = _backlog_snapshot(
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )
            return _finish_result(
                state="STOPPED_SAFE",
                reason_code=semantic.reason_code,
                retrieval=retrieval,
                snapshot=final,
                semantic=semantic,
                verification_resolved=verification_resolved,
                network_blocker=network_blocker,
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )
        if network_enabled:
            progress = _verify_progress(
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
                qualification_config=qualification_config,
                repo_root=repo_root,
                operation_ids=scope_ids,
                now=now,
                fetcher=fetcher,
                semantic_verifier=semantic_verifier,
                final_verifier=final_verifier,
                sleeper=sleeper,
            )
            verification_resolved += progress.resolved_this_invocation
            if progress.state == "STOPPED_SAFE":
                network_enabled = False
                network_blocker = progress.reason_code

        final = _backlog_snapshot(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
        )
        complete = final.semantic_pending == 0 and final.verification_pending == 0
        return _finish_result(
            state="COMPLETE" if complete else "STOPPED_SAFE",
            reason_code="NONE" if complete else network_blocker or "INCOMPLETE",
            retrieval=retrieval,
            snapshot=final,
            semantic=semantic,
            verification_resolved=verification_resolved,
            network_blocker=network_blocker,
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
        )


def _prune_receipted_work_state(
    *,
    operator_root: Path,
    qualification_root: Path,
) -> None:
    """Drop only non-active cohorts already sealed by a validated COMPLETE receipt."""
    state = read_work_state(qualification_root)
    cohorts = state.get("cohorts")
    if not isinstance(cohorts, list):
        raise ProcessServiceError("Qualification work-state cohorts are invalid.")
    active_cohort_id = state.get("active_cohort_id")
    blocker = state.get("network_blocker")
    blocker_qualification_id = (
        blocker.get("source_qualification_id") if isinstance(blocker, dict) else None
    )

    kept: list[dict[str, object]] = []
    pruned = False
    for cohort in cohorts:
        if not isinstance(cohort, dict):
            raise ProcessServiceError("Qualification work-state cohort is invalid.")
        cohort_id = cohort.get("cohort_id")
        if not isinstance(cohort_id, str):
            raise ProcessServiceError("Qualification work-state cohort identity is invalid.")
        if cohort_id == active_cohort_id:
            kept.append(dict(cohort))
            continue

        completed_receipt = _completed_receipt_if_present(
            qualification_root,
            cohort_id,
        )
        if completed_receipt is None:
            kept.append(dict(cohort))
            continue
        if cohort.get("lifecycle_state") != "SEMANTIC_COMPLETE":
            raise ProcessServiceError(
                "Completed cohort receipt disagrees with mutable work-state lifecycle."
            )
        refs = cohort.get("qualification_refs")
        if (
            isinstance(blocker_qualification_id, str)
            and isinstance(refs, list)
            and blocker_qualification_id in refs
        ):
            raise ProcessServiceError(
                "Completed cohort receipt still owns the active network blocker."
            )
        try:
            exact = load_candidate_batch_by_operation(operator_root, cohort_id)
        except (QualificationInputError, QualificationIntegrityError) as exc:
            raise ProcessServiceError(
                "Completed cohort source failed validation during work-state compaction."
            ) from exc
        _verify_saved_source(cohort, exact)
        _verify_completed_receipt_source(completed_receipt, exact)
        pruned = True

    if not pruned:
        return
    try:
        write_work_state(
            qualification_root,
            {
                "schema_version": state.get("schema_version"),
                "active_cohort_id": active_cohort_id,
                "cohorts": kept,
                "network_blocker": blocker,
            },
        )
    except QualificationWorkStateError as exc:
        raise ProcessServiceError(str(exc)) from exc


def _backlog_snapshot(
    *,
    operator_root: Path,
    qualification_root: Path,
    verification_root: Path,
) -> _BacklogSnapshot:
    active = read_active(operator_root)
    if active is None or not isinstance(active.get("epoch_id"), str):
        return _BacklogSnapshot((), 0, 0, "NO_ACTIVE_EPOCH")
    active_epoch_id = str(active["epoch_id"])
    state = read_work_state(qualification_root)
    active_cohort_id = state.get("active_cohort_id")
    if isinstance(active_cohort_id, str):
        saved = _find_saved_cohort(state, active_cohort_id)
        exact = load_candidate_batch_by_operation(operator_root, active_cohort_id)
        _verify_saved_source(saved, exact)
        if saved.get("lifecycle_state") == "STOPPED_SAFE":
            return _BacklogSnapshot(
                (active_cohort_id,),
                _semantic_pending(saved),
                0,
                "EXPLICIT_RECONCILIATION_REQUIRED",
            )
        if exact.epoch_id != active_epoch_id:
            stopped = dict(saved)
            stopped["lifecycle_state"] = "STOPPED_SAFE"
            _replace_saved_cohort(state, stopped, qualification_root)
            return _BacklogSnapshot(
                (active_cohort_id,),
                _semantic_pending(stopped),
                0,
                "ACTIVE_EPOCH_DRIFT",
            )

    try:
        discovered = tuple(
            exact
            for exact in list_completed_routine_batches(operator_root)
            if exact.epoch_id == active_epoch_id and exact.source.candidates
        )
    except Exception as exc:
        raise ProcessServiceError("Completed ROUTINE inventory failed validation.") from exc

    batches: list[ExactCandidateBatch] = []
    for exact in discovered:
        completed_receipt = _completed_receipt_if_present(
            qualification_root,
            exact.source.operation_id,
        )
        if completed_receipt is not None:
            _verify_completed_receipt_source(completed_receipt, exact)
            continue
        batches.append(exact)

    operation_ids = tuple(exact.source.operation_id for exact in batches)
    semantic_pending = 0
    for exact in batches:
        try:
            cohort = reconcile_candidate_batch(exact, qualification_root)
        except QualificationWorkStateError as exc:
            raise ProcessServiceError(str(exc)) from exc
        if cohort is None:
            continue
        semantic_pending += _semantic_pending(cohort)

    verification = _verification_inventory(
        operator_root=operator_root,
        qualification_root=qualification_root,
        verification_root=verification_root,
        operation_ids=operation_ids,
    )
    return _BacklogSnapshot(
        operation_ids=operation_ids,
        semantic_pending=semantic_pending,
        verification_pending=verification.verification_pending,
    )


def _semantic_progress(**kwargs):
    try:
        return drain_semantic_backlog_locked(**kwargs)
    except QualificationWorkStateError as exc:
        raise ProcessServiceError(str(exc)) from exc


def _verify_progress(**kwargs) -> VerificationProgressResult:
    try:
        return drain_pending_verifications_locked(**kwargs)
    except VerificationProgressError as exc:
        raise ProcessServiceError(str(exc)) from exc


def _verification_inventory(
    *,
    operator_root: Path,
    qualification_root: Path,
    verification_root: Path,
    operation_ids: tuple[str, ...],
):
    try:
        return derive_verification_obligations(
            operator_root=operator_root,
            qualification_root=qualification_root,
            verification_root=verification_root,
            operation_ids=operation_ids,
        )
    except VerificationObligationError as exc:
        raise ProcessServiceError(str(exc)) from exc


def _find_saved_cohort(state: dict[str, object], cohort_id: str) -> dict[str, object]:
    cohort = _find_saved_cohort_optional(state, cohort_id)
    if cohort is None:
        raise ProcessServiceError("Active qualification cohort is missing from work-state.")
    return cohort


def _find_saved_cohort_optional(
    state: dict[str, object], cohort_id: str
) -> dict[str, object] | None:
    cohorts = state.get("cohorts")
    if not isinstance(cohorts, list):
        raise ProcessServiceError("Qualification work-state cohorts are invalid.")
    for item in cohorts:
        if isinstance(item, dict) and item.get("cohort_id") == cohort_id:
            return item
    return None


def _semantic_pending(cohort: dict[str, object]) -> int:
    versions = cohort.get("candidate_versions")
    if not isinstance(versions, list):
        raise ProcessServiceError("Qualification cohort candidate versions are invalid.")
    return sum(
        isinstance(item, dict) and item.get("coverage_state") == "PENDING"
        for item in versions
    )


def _verify_saved_source(saved: dict[str, object], exact: ExactCandidateBatch) -> None:
    source = exact.source
    expected = {
        "source_operation_id": source.operation_id,
        "source_retrieval_run_id": source.retrieval_run_id,
        "source_epoch_id": exact.epoch_id,
        "source_candidate_batch_ref": source.candidate_batch_ref,
        "source_candidate_batch_digest": source.candidate_batch_digest,
        "operational_contract_ref": source.operational_contract_ref,
    }
    for field, value in expected.items():
        if saved.get(field) != value:
            raise ProcessServiceError(f"Saved qualification cohort source drift: {field}.")


def _completed_receipt_if_present(
    qualification_root: Path,
    operation_id: str,
) -> dict[str, object] | None:
    receipts_root = qualification_root / "receipts"
    completed_root = receipts_root / "completed"
    target = completed_root / f"{operation_id}.json"
    if receipts_root.is_symlink() or completed_root.is_symlink() or target.is_symlink():
        raise ProcessServiceError("Completed cohort receipt path is unsafe.")
    if not target.exists():
        return None
    try:
        return read_cohort_receipt(qualification_root, operation_id, completed=True)
    except CohortReceiptError as exc:
        raise ProcessServiceError(str(exc)) from exc


def _verify_completed_receipt_source(
    receipt: dict[str, object],
    exact: ExactCandidateBatch,
) -> None:
    source = exact.source
    expected = {
        "source_operation_id": source.operation_id,
        "source_retrieval_run_id": source.retrieval_run_id,
        "source_epoch_id": exact.epoch_id,
        "source_candidate_batch_ref": source.candidate_batch_ref,
        "source_candidate_batch_digest": source.candidate_batch_digest,
        "operational_contract_ref": source.operational_contract_ref,
        "source_candidate_count": len(source.candidates),
        "lifecycle_state": "COMPLETE",
    }
    for field, value in expected.items():
        if receipt.get(field) != value:
            raise ProcessServiceError(f"Completed cohort receipt source drift: {field}.")


def _replace_saved_cohort(
    state: dict[str, object],
    replacement: dict[str, object],
    qualification_root: Path,
) -> None:
    cohorts = state.get("cohorts")
    if not isinstance(cohorts, list):
        raise ProcessServiceError("Qualification work-state cohorts are invalid.")
    updated = [
        (
            dict(replacement)
            if isinstance(item, dict)
            and item.get("cohort_id") == replacement.get("cohort_id")
            else item
        )
        for item in cohorts
    ]
    write_work_state(
        qualification_root,
        {
            "schema_version": state.get("schema_version"),
            "active_cohort_id": replacement.get("cohort_id"),
            "cohorts": updated,
            "network_blocker": state.get("network_blocker"),
        },
    )


def _write_lifecycle_receipts(
    *,
    operator_root: Path,
    qualification_root: Path,
    verification_root: Path,
    operation_ids: tuple[str, ...],
) -> None:
    if not operation_ids:
        return
    state = read_work_state(qualification_root)
    blocker = state.get("network_blocker")
    blocker_reason = blocker.get("reason_code") if isinstance(blocker, dict) else None
    blocker_qualification_id = (
        blocker.get("source_qualification_id") if isinstance(blocker, dict) else None
    )

    for operation_id in operation_ids:
        cohort = _find_saved_cohort_optional(state, operation_id)
        if cohort is None:
            continue
        inventory = _verification_inventory(
            operator_root=operator_root,
            qualification_root=qualification_root,
            verification_root=verification_root,
            operation_ids=(operation_id,),
        )
        pending_ids = {item.qualification_id for item in inventory.pending}
        cohort_blocker = (
            str(blocker_reason)
            if isinstance(blocker_reason, str)
            and blocker_qualification_id in pending_ids
            else None
        )
        try:
            receipt = build_cohort_receipt(
                cohort,
                verification_resolved=inventory.resolved_count,
                verification_pending=inventory.verification_pending,
                verification_no_target=inventory.no_target_count,
                network_blocker_reason=cohort_blocker,
            )
            write_cohort_receipt(qualification_root, receipt)
        except CohortReceiptError as exc:
            raise ProcessServiceError(str(exc)) from exc


def _stopped_result(
    *,
    snapshot: _BacklogSnapshot,
    reason: str,
    operator_root: Path,
    qualification_root: Path,
    verification_root: Path,
) -> ProcessResult:
    _write_lifecycle_receipts(
        operator_root=operator_root,
        qualification_root=qualification_root,
        verification_root=verification_root,
        operation_ids=snapshot.operation_ids,
    )
    blocker = read_work_state(qualification_root).get("network_blocker")
    blocker_reason = blocker.get("reason_code") if isinstance(blocker, dict) else None
    return ProcessResult(
        state="STOPPED_SAFE",
        reason_code=reason,
        retrieval_state=None,
        retrieval_operation_id=None,
        retrieval_new=0,
        retrieval_changed=0,
        cohorts=len(snapshot.operation_ids),
        chunks=0,
        semantic_reviewed=0,
        semantic_pending=snapshot.semantic_pending,
        verification_resolved=0,
        verification_pending=snapshot.verification_pending,
        history_duplicates=0,
        network_blocker=str(blocker_reason) if blocker_reason is not None else None,
    )


def _finish_result(
    *,
    state: str,
    reason_code: str,
    retrieval: OperationResult | None,
    snapshot: _BacklogSnapshot,
    semantic,
    verification_resolved: int,
    network_blocker: str | None,
    operator_root: Path,
    qualification_root: Path,
    verification_root: Path,
) -> ProcessResult:
    _write_lifecycle_receipts(
        operator_root=operator_root,
        qualification_root=qualification_root,
        verification_root=verification_root,
        operation_ids=snapshot.operation_ids,
    )
    return _result(
        state=state,
        reason_code=reason_code,
        retrieval=retrieval,
        snapshot=snapshot,
        semantic=semantic,
        verification_resolved=verification_resolved,
        network_blocker=network_blocker,
    )


def _result(
    *,
    state: str,
    reason_code: str,
    retrieval: OperationResult | None,
    snapshot: _BacklogSnapshot,
    semantic,
    verification_resolved: int,
    network_blocker: str | None,
) -> ProcessResult:
    counts = {} if retrieval is None else retrieval.counts
    return ProcessResult(
        state=state,
        reason_code=reason_code,
        retrieval_state=None if retrieval is None else retrieval.state.value,
        retrieval_operation_id=None if retrieval is None else retrieval.operation_id,
        retrieval_new=int(counts.get("new", 0)),
        retrieval_changed=int(counts.get("changed", 0)),
        cohorts=len(snapshot.operation_ids),
        chunks=int(semantic.chunks),
        semantic_reviewed=int(semantic.semantic_processed),
        semantic_pending=snapshot.semantic_pending,
        verification_resolved=verification_resolved,
        verification_pending=snapshot.verification_pending,
        history_duplicates=int(semantic.history_duplicates),
        network_blocker=network_blocker,
    )
