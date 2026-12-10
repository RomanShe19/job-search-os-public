from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

from .cohort_receipt import CohortReceiptError, read_cohort_receipt
from .operator_state import default_runtime_root, read_active, validate_runtime_root
from .qualification_chunk_service import qualify_candidate_chunk
from .qualification_cohort import (
    ExactCandidateBatch,
    list_completed_routine_batches,
    load_candidate_batch_by_operation,
)
from .qualification_config import QualificationConfigError, load_qualification_config
from .qualification_inputs import (
    QualificationInputError,
    QualificationIntegrityError,
    load_policy_context,
    load_profile_context,
    newest_first,
)
from .qualification_parallel import (
    ParallelSemanticError,
    evaluate_semantic_window,
    plan_semantic_window,
)
from .qualification_parallel_process import (
    PreparedParallelChunk,
    evaluate_parallel_candidate_chunk,
    persist_parallel_candidate_chunk,
    prepare_parallel_candidate_chunk,
    record_parallel_candidate_failure,
)
from .qualification_reconcile import reconcile_candidate_batch
from .qualification_semantic import SemanticAdapterError
from .qualification_service import QualificationServiceError, SemanticEvaluator
from .qualification_state import (
    QualificationStateError,
    default_qualification_root,
    validate_qualification_root,
)
from .qualification_work_state import (
    ProcessLock,
    QualificationWorkStateError,
    read_work_state,
    write_work_state,
)

ChunkPersistedHook = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class SemanticProcessResult:
    state: str
    reason_code: str
    cohorts_processed: int
    chunks: int
    semantic_processed: int
    semantic_pending: int
    history_duplicates: int

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "reason_code": self.reason_code,
            "cohorts_processed": self.cohorts_processed,
            "chunks": self.chunks,
            "semantic_processed": self.semantic_processed,
            "semantic_pending": self.semantic_pending,
            "history_duplicates": self.history_duplicates,
        }


def drain_semantic_backlog(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    now: datetime | None = None,
    semantic_evaluator: SemanticEvaluator | None = None,
    after_chunk: ChunkPersistedHook | None = None,
) -> SemanticProcessResult:
    """Resume exact cohorts and drain semantic pending in configured chunks <=20."""
    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    with ProcessLock(qroot):
        return drain_semantic_backlog_locked(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config_path,
            repo_root=repo_root,
            now=now,
            semantic_evaluator=semantic_evaluator,
            after_chunk=after_chunk,
        )


def drain_semantic_backlog_locked(
    *,
    operator_root: str | Path | None,
    qualification_root: Path,
    config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    now: datetime | None = None,
    semantic_evaluator: SemanticEvaluator | None = None,
    after_chunk: ChunkPersistedHook | None = None,
) -> SemanticProcessResult:
    """Semantic progression owner for callers already holding the process-wide lock."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    oroot = validate_runtime_root(operator_root or default_runtime_root())
    qroot = qualification_root

    try:
        config = load_qualification_config(qroot, config_path)
    except QualificationConfigError as exc:
        raise QualificationWorkStateError(str(exc)) from exc
    if not config.uses_structured_fact_pack:
        raise QualificationWorkStateError(
            "Canonical HH process requires an accepted Structured Master Fact Pack."
        )
    try:
        current_profile_digest = load_profile_context(config.profile_context).digest
        current_policy_digest = load_policy_context(repo_root).digest
    except (QualificationInputError, QualificationIntegrityError) as exc:
        raise QualificationWorkStateError(str(exc)) from exc

    active = read_active(oroot)
    if active is None or not isinstance(active.get("epoch_id"), str):
        raise QualificationWorkStateError("HH Operator active epoch is required for process.")
    active_epoch_id = str(active["epoch_id"])
    state = read_work_state(qroot)
    chunks = 0
    semantic_processed = 0
    cohorts_processed = 0

    active_cohort_id = state.get("active_cohort_id")
    if isinstance(active_cohort_id, str):
        exact = load_candidate_batch_by_operation(oroot, active_cohort_id)
        saved = _find_cohort(state, active_cohort_id)
        _verify_saved_source(saved, exact)
        if saved.get("lifecycle_state") == "STOPPED_SAFE":
            return _result(state, "STOPPED_SAFE", "EXPLICIT_RECONCILIATION_REQUIRED", 0, 0, 0)
        if exact.epoch_id != active_epoch_id:
            stopped = dict(saved)
            stopped["lifecycle_state"] = "STOPPED_SAFE"
            state = _upsert_cohort(state, stopped, active_cohort_id=active_cohort_id)
            write_work_state(qroot, state)
            return _result(state, "STOPPED_SAFE", "ACTIVE_EPOCH_DRIFT", 0, 0, 0)
        state, added_chunks, added_semantic = _drain_exact(
            exact=exact,
            state=state,
            qroot=qroot,
            config_path=config_path,
            repo_root=repo_root,
            now=current,
            semantic_evaluator=semantic_evaluator,
            chunk_limit=config.jit_limit,
            semantic_workers=config.semantic_workers,
            current_profile_digest=current_profile_digest,
            current_policy_digest=current_policy_digest,
            current_fact_pack_digest=config.fact_pack_digest,
            current_fact_pack_provenance_digest=config.fact_pack_provenance_digest,
            after_chunk=after_chunk,
        )
        chunks += added_chunks
        semantic_processed += added_semantic
        cohorts_processed += 1

    try:
        batches = list_completed_routine_batches(oroot)
    except (QualificationInputError, QualificationIntegrityError) as exc:
        raise QualificationWorkStateError(str(exc)) from exc
    for exact in batches:
        if exact.epoch_id != active_epoch_id or not exact.source.candidates:
            continue
        existing = _find_cohort_optional(state, exact.source.operation_id)
        if existing is not None and existing.get("lifecycle_state") == "STOPPED_SAFE":
            state = _upsert_cohort(state, existing, active_cohort_id=exact.source.operation_id)
            write_work_state(qroot, state)
            return _result(
                state,
                "STOPPED_SAFE",
                "EXPLICIT_RECONCILIATION_REQUIRED",
                cohorts_processed,
                chunks,
                semantic_processed,
            )
        if _has_valid_completed_receipt(qroot, exact):
            if existing is not None and existing.get("lifecycle_state") != "SEMANTIC_COMPLETE":
                raise QualificationWorkStateError(
                    "Completed cohort receipt disagrees with mutable work-state lifecycle."
                )
            continue
        cohort = reconcile_candidate_batch(exact, qroot)
        if cohort is None:
            continue
        _verify_current_provenance(
            cohort,
            current_profile_digest=current_profile_digest,
            current_policy_digest=current_policy_digest,
            current_fact_pack_digest=config.fact_pack_digest,
            current_fact_pack_provenance_digest=config.fact_pack_provenance_digest,
        )
        if cohort["lifecycle_state"] == "SEMANTIC_COMPLETE":
            state = _upsert_cohort(state, cohort, active_cohort_id=None)
            write_work_state(qroot, state)
            continue
        state = _upsert_cohort(
            state,
            cohort,
            active_cohort_id=exact.source.operation_id,
        )
        write_work_state(qroot, state)
        state, added_chunks, added_semantic = _drain_exact(
            exact=exact,
            state=state,
            qroot=qroot,
            config_path=config_path,
            repo_root=repo_root,
            now=current,
            semantic_evaluator=semantic_evaluator,
            chunk_limit=config.jit_limit,
            semantic_workers=config.semantic_workers,
            current_profile_digest=current_profile_digest,
            current_policy_digest=current_policy_digest,
            current_fact_pack_digest=config.fact_pack_digest,
            current_fact_pack_provenance_digest=config.fact_pack_provenance_digest,
            after_chunk=after_chunk,
        )
        chunks += added_chunks
        semantic_processed += added_semantic
        cohorts_processed += 1

    return _result(
        state,
        "SEMANTIC_COMPLETE",
        "NONE",
        cohorts_processed,
        chunks,
        semantic_processed,
    )


def _drain_exact(
    *,
    exact: ExactCandidateBatch,
    state: dict[str, object],
    qroot: Path,
    config_path: str | Path | None,
    repo_root: str | Path | None,
    now: datetime,
    semantic_evaluator: SemanticEvaluator | None,
    chunk_limit: int,
    semantic_workers: int,
    current_profile_digest: str,
    current_policy_digest: str,
    current_fact_pack_digest: str | None,
    current_fact_pack_provenance_digest: str | None,
    after_chunk: ChunkPersistedHook | None,
) -> tuple[dict[str, object], int, int]:
    chunks = 0
    semantic_processed = 0
    while True:
        cohort = reconcile_candidate_batch(exact, qroot)
        if cohort is None:
            return state, chunks, semantic_processed
        _verify_current_provenance(
            cohort,
            current_profile_digest=current_profile_digest,
            current_policy_digest=current_policy_digest,
            current_fact_pack_digest=current_fact_pack_digest,
            current_fact_pack_provenance_digest=current_fact_pack_provenance_digest,
        )
        pending_ids = _pending_ids(exact, cohort)
        if not pending_ids:
            state = _upsert_cohort(state, cohort, active_cohort_id=None)
            write_work_state(qroot, state)
            return state, chunks, semantic_processed
        state = _upsert_cohort(state, cohort, active_cohort_id=exact.source.operation_id)
        write_work_state(qroot, state)

        if semantic_workers == 1:
            try:
                result = qualify_candidate_chunk(
                    source=exact.source,
                    candidate_ids=pending_ids[:chunk_limit],
                    qualification_root=qroot,
                    config_path=config_path,
                    repo_root=repo_root,
                    now=now,
                    semantic_evaluator=semantic_evaluator,
                )
            except (QualificationServiceError, QualificationStateError) as exc:
                raise QualificationWorkStateError(str(exc)) from exc
            chunks += 1
            semantic_processed += int(result.counts.get("semantic_evaluated", 0))
            state = _commit_persisted_chunk(
                exact=exact,
                state=state,
                qroot=qroot,
                result=result,
                current_profile_digest=current_profile_digest,
                current_policy_digest=current_policy_digest,
                current_fact_pack_digest=current_fact_pack_digest,
                current_fact_pack_provenance_digest=current_fact_pack_provenance_digest,
                after_chunk=after_chunk,
            )
            continue

        plans = plan_semantic_window(
            pending_ids,
            chunk_limit=chunk_limit,
            workers=semantic_workers,
        )
        prepared: list[PreparedParallelChunk] = []
        try:
            for plan in plans:
                prepared.append(
                    prepare_parallel_candidate_chunk(
                        source=exact.source,
                        candidate_ids=plan.candidate_ids,
                        qualification_root=qroot,
                        config_path=config_path,
                        repo_root=repo_root,
                        now=now,
                    )
                )
            evaluated = evaluate_semantic_window(
                plans,
                workers=semantic_workers,
                evaluate=lambda plan: evaluate_parallel_candidate_chunk(
                    prepared[plan.index],
                    semantic_evaluator=semantic_evaluator,
                ),
            )
        except ParallelSemanticError as exc:
            cause = exc.__cause__
            if isinstance(cause, SemanticAdapterError):
                failure = record_parallel_candidate_failure(prepared[exc.failed_index], cause)
                raise QualificationWorkStateError(str(failure)) from failure
            if isinstance(cause, QualificationServiceError):
                raise QualificationWorkStateError(str(cause)) from cause
            raise QualificationWorkStateError("Parallel semantic evaluation failed closed.") from cause
        except (QualificationServiceError, QualificationStateError, ValueError) as exc:
            raise QualificationWorkStateError(str(exc)) from exc

        for item in evaluated:
            try:
                result = persist_parallel_candidate_chunk(
                    item,
                    config_path=config_path,
                    repo_root=repo_root,
                )
            except (QualificationServiceError, QualificationStateError) as exc:
                raise QualificationWorkStateError(str(exc)) from exc
            chunks += 1
            semantic_processed += int(result.counts.get("semantic_evaluated", 0))
            state = _commit_persisted_chunk(
                exact=exact,
                state=state,
                qroot=qroot,
                result=result,
                current_profile_digest=current_profile_digest,
                current_policy_digest=current_policy_digest,
                current_fact_pack_digest=current_fact_pack_digest,
                current_fact_pack_provenance_digest=current_fact_pack_provenance_digest,
                after_chunk=after_chunk,
            )


def _commit_persisted_chunk(
    *,
    exact: ExactCandidateBatch,
    state: dict[str, object],
    qroot: Path,
    result,
    current_profile_digest: str,
    current_policy_digest: str,
    current_fact_pack_digest: str | None,
    current_fact_pack_provenance_digest: str | None,
    after_chunk: ChunkPersistedHook | None,
) -> dict[str, object]:
    cohort = reconcile_candidate_batch(exact, qroot)
    if cohort is None:
        raise QualificationWorkStateError("Process chunk reconciliation lost its exact cohort.")
    _verify_current_provenance(
        cohort,
        current_profile_digest=current_profile_digest,
        current_policy_digest=current_policy_digest,
        current_fact_pack_digest=current_fact_pack_digest,
        current_fact_pack_provenance_digest=current_fact_pack_provenance_digest,
    )
    state = _upsert_cohort(
        state,
        cohort,
        active_cohort_id=(
            None if cohort["lifecycle_state"] == "SEMANTIC_COMPLETE" else exact.source.operation_id
        ),
    )
    write_work_state(qroot, state)
    if result.qualification_id is None:
        raise QualificationWorkStateError(
            "Persisted semantic process chunk is missing qualification identity."
        )
    if after_chunk is not None:
        after_chunk(result.qualification_id)
        state = read_work_state(qroot)
    return state


def _pending_ids(exact: ExactCandidateBatch, cohort: dict[str, object]) -> tuple[str, ...]:
    versions = cohort.get("candidate_versions")
    if not isinstance(versions, list):
        raise QualificationWorkStateError("Qualification cohort candidate_versions are invalid.")
    pending = {
        str(item["vacancy_id"])
        for item in versions
        if isinstance(item, dict) and item.get("coverage_state") == "PENDING"
    }
    ordered = newest_first(
        candidate for candidate in exact.source.candidates if candidate.vacancy_id in pending
    )
    if len(ordered) != len(pending):
        raise QualificationWorkStateError("Pending semantic identities disagree with exact CandidateBatch.")
    return tuple(candidate.vacancy_id for candidate in ordered)


def _verify_current_provenance(
    cohort: dict[str, object],
    *,
    current_profile_digest: str,
    current_policy_digest: str,
    current_fact_pack_digest: str | None,
    current_fact_pack_provenance_digest: str | None,
) -> None:
    if cohort.get("fact_pack_digest") is None:
        return
    expected = {
        "profile_digest": current_profile_digest,
        "policy_digest": current_policy_digest,
        "fact_pack_digest": current_fact_pack_digest,
        "fact_pack_provenance_digest": current_fact_pack_provenance_digest,
    }
    for field, value in expected.items():
        if cohort.get(field) != value:
            raise QualificationWorkStateError(f"Qualification process provenance drift: {field}.")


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
            raise QualificationWorkStateError(f"Saved qualification cohort source drift: {field}.")


def _has_valid_completed_receipt(qroot: Path, exact: ExactCandidateBatch) -> bool:
    operation_id = exact.source.operation_id
    receipts_root = qroot / "receipts"
    completed_root = receipts_root / "completed"
    target = completed_root / f"{operation_id}.json"
    if receipts_root.is_symlink() or completed_root.is_symlink() or target.is_symlink():
        raise QualificationWorkStateError("Completed cohort receipt path is unsafe.")
    if not target.exists():
        return False
    if not target.is_file():
        raise QualificationWorkStateError("Completed cohort receipt path is unsafe.")
    try:
        receipt = read_cohort_receipt(qroot, operation_id, completed=True)
    except CohortReceiptError as exc:
        raise QualificationWorkStateError(str(exc)) from exc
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
            raise QualificationWorkStateError(
                f"Completed cohort receipt source drift: {field}."
            )
    return True


def _find_cohort(state: dict[str, object], cohort_id: str) -> dict[str, object]:
    cohort = _find_cohort_optional(state, cohort_id)
    if cohort is None:
        raise QualificationWorkStateError("Active qualification cohort is missing from work-state.")
    return cohort


def _find_cohort_optional(
    state: dict[str, object], cohort_id: str
) -> dict[str, object] | None:
    cohorts = state.get("cohorts")
    if not isinstance(cohorts, list):
        raise QualificationWorkStateError("Qualification work-state cohorts are invalid.")
    for item in cohorts:
        if isinstance(item, dict) and item.get("cohort_id") == cohort_id:
            return item
    return None


def _upsert_cohort(
    state: dict[str, object],
    cohort: dict[str, object],
    *,
    active_cohort_id: str | None,
) -> dict[str, object]:
    cohorts = state.get("cohorts")
    if not isinstance(cohorts, list):
        raise QualificationWorkStateError("Qualification work-state cohorts are invalid.")
    updated: list[dict[str, object]] = []
    replaced = False
    for item in cohorts:
        if not isinstance(item, dict):
            raise QualificationWorkStateError("Qualification work-state cohort is invalid.")
        if item.get("cohort_id") == cohort.get("cohort_id"):
            updated.append(dict(cohort))
            replaced = True
        else:
            updated.append(dict(item))
    if not replaced:
        updated.append(dict(cohort))
    return {
        "schema_version": state.get("schema_version"),
        "active_cohort_id": active_cohort_id,
        "cohorts": updated,
        "network_blocker": state.get("network_blocker"),
    }


def _result(
    state: dict[str, object],
    process_state: str,
    reason_code: str,
    cohorts_processed: int,
    chunks: int,
    semantic_processed: int,
) -> SemanticProcessResult:
    cohorts = state.get("cohorts")
    if not isinstance(cohorts, list):
        raise QualificationWorkStateError("Qualification work-state cohorts are invalid.")
    pending = 0
    duplicates = 0
    for cohort in cohorts:
        if not isinstance(cohort, dict):
            raise QualificationWorkStateError("Qualification work-state cohort is invalid.")
        versions = cohort.get("candidate_versions")
        if not isinstance(versions, list):
            raise QualificationWorkStateError("Qualification candidate_versions are invalid.")
        pending += sum(
            isinstance(item, dict) and item.get("coverage_state") == "PENDING"
            for item in versions
        )
        duplicates += sum(
            isinstance(item, dict) and item.get("coverage_state") == "HISTORY_DUPLICATE"
            for item in versions
        )
    return SemanticProcessResult(
        state=process_state,
        reason_code=reason_code,
        cohorts_processed=cohorts_processed,
        chunks=chunks,
        semantic_processed=semantic_processed,
        semantic_pending=pending,
        history_duplicates=duplicates,
    )
