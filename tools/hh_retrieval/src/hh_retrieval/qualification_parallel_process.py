from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

from .qualification_attempt import create_process_attempt, create_process_failure
from .qualification_chunk_service import (
    PROCESS_CHUNK_SCOPE,
    _combine_fastpath_with_model,
    _evaluate_semantic_with_bounded_retry,
)
from .qualification_config import QualificationConfigError, load_qualification_config
from .qualification_fastpath import deterministic_scope_decisions
from .qualification_inputs import (
    CandidateBatchSource,
    QualificationInputError,
    QualificationIntegrityError,
    TextContext,
    apply_duplicate_history,
    load_pipeline_snapshot,
    load_policy_context,
    load_profile_context,
    newest_first,
)
from .qualification_models import (
    DuplicateState,
    QualificationCandidate,
    QualificationReasonCode,
    QualificationResult,
    QualificationState,
)
from .qualification_semantic import (
    SemanticAdapterConfig,
    SemanticAdapterError,
    SemanticAdapterResult,
    SubprocessSemanticAdapter,
    safe_semantic_failure_code,
)
from .qualification_service import (
    QualificationServiceError,
    SemanticEvaluator,
    _manifest,
    _new_qualification_id,
    _prepare_decisions,
)
from .qualification_state import (
    QualificationLock,
    QualificationStateError,
    default_qualification_root,
    validate_qualification_root,
    write_qualification_artifacts,
)


@dataclass(frozen=True, slots=True)
class PreparedParallelChunk:
    qualification_root: Path
    source: CandidateBatchSource
    qualification_id: str
    selected: tuple[QualificationCandidate, ...]
    semantic_candidates: tuple[QualificationCandidate, ...]
    pipeline_digest: str
    pipeline_snapshot_at: datetime
    pipeline_age_hours: float
    policy: TextContext | None
    profile: TextContext | None
    jit_limit: int
    semantic_adapter: tuple[str, ...]
    semantic_timeout_seconds: float
    fact_pack_digest: str | None
    fact_pack_provenance_digest: str | None
    prepared_at: datetime


@dataclass(frozen=True, slots=True)
class EvaluatedParallelChunk:
    prepared: PreparedParallelChunk
    semantic_result: SemanticAdapterResult | None


def prepare_parallel_candidate_chunk(
    *,
    source: CandidateBatchSource,
    candidate_ids: Sequence[str],
    qualification_root: str | Path | None = None,
    config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    now: datetime | None = None,
) -> PreparedParallelChunk:
    """Reserve one immutable attempt and freeze all read-only semantic inputs.

    The qualification lock is held only for bounded local reads plus attempt publication;
    model execution happens later without a writer lock.
    """
    current = (now or datetime.now(UTC)).astimezone(UTC)
    selected_ids = _validated_candidate_ids(source, candidate_ids)
    try:
        qroot = validate_qualification_root(qualification_root or default_qualification_root())
    except QualificationStateError as exc:
        raise QualificationServiceError(str(exc), QualificationReasonCode.LOCAL_STATE_INVALID) from exc

    with QualificationLock(qroot):
        try:
            config = load_qualification_config(qroot, config_path)
        except QualificationConfigError as exc:
            raise QualificationServiceError(str(exc), QualificationReasonCode.LOCAL_STATE_INVALID) from exc
        if len(selected_ids) > config.jit_limit:
            raise QualificationServiceError(
                "Process semantic chunk exceeds configured jit_limit.",
                QualificationReasonCode.LOCAL_STATE_INVALID,
            )
        try:
            pipeline = load_pipeline_snapshot(
                config.pipeline_snapshot,
                now=current,
                max_age_hours=config.pipeline_snapshot_max_age_hours,
            )
        except QualificationInputError as exc:
            raise QualificationServiceError(
                str(exc), QualificationReasonCode.PIPELINE_SNAPSHOT_INVALID
            ) from exc

        with_history = apply_duplicate_history(source.candidates, pipeline.records)
        selected_id_set = set(selected_ids)
        selected = newest_first(
            candidate for candidate in with_history if candidate.vacancy_id in selected_id_set
        )
        if len(selected) != len(selected_ids):
            raise QualificationServiceError(
                "Process semantic chunk selection failed exact identity conservation.",
                QualificationReasonCode.CANDIDATE_BATCH_INVALID,
            )
        semantic_candidates = tuple(
            candidate
            for candidate in selected
            if candidate.duplicate_state is not DuplicateState.EXACT_HISTORY_DUPLICATE
        )

        qualification_id = _new_qualification_id(current)
        try:
            create_process_attempt(
                qroot,
                qualification_id,
                source_operation_id=source.operation_id,
                source_candidate_batch_digest=str(source.candidate_batch_digest),
                created_at=current,
            )
        except QualificationStateError as exc:
            raise QualificationServiceError(
                str(exc), QualificationReasonCode.ARTIFACT_INTEGRITY_FAILED
            ) from exc

        policy: TextContext | None = None
        profile: TextContext | None = None
        if semantic_candidates:
            try:
                policy = load_policy_context(repo_root)
            except (QualificationInputError, QualificationIntegrityError) as exc:
                raise QualificationServiceError(
                    str(exc), QualificationReasonCode.POLICY_CONTEXT_INVALID
                ) from exc
            try:
                profile = load_profile_context(config.profile_context)
            except QualificationInputError as exc:
                raise QualificationServiceError(
                    str(exc), QualificationReasonCode.PROFILE_CONTEXT_INVALID
                ) from exc

        return PreparedParallelChunk(
            qualification_root=qroot,
            source=source,
            qualification_id=qualification_id,
            selected=selected,
            semantic_candidates=semantic_candidates,
            pipeline_digest=pipeline.digest,
            pipeline_snapshot_at=pipeline.snapshot_at,
            pipeline_age_hours=pipeline.age_hours,
            policy=policy,
            profile=profile,
            jit_limit=config.jit_limit,
            semantic_adapter=config.semantic_adapter,
            semantic_timeout_seconds=config.semantic_timeout_seconds,
            fact_pack_digest=config.fact_pack_digest,
            fact_pack_provenance_digest=config.fact_pack_provenance_digest,
            prepared_at=current,
        )


def evaluate_parallel_candidate_chunk(
    prepared: PreparedParallelChunk,
    *,
    semantic_evaluator: SemanticEvaluator | None = None,
) -> EvaluatedParallelChunk:
    """Evaluate one prepared chunk without touching qualification runtime state."""
    if not prepared.semantic_candidates:
        return EvaluatedParallelChunk(prepared=prepared, semantic_result=None)
    if prepared.policy is None or prepared.profile is None:
        raise QualificationServiceError(
            "Prepared semantic chunk is missing frozen policy/profile context.",
            QualificationReasonCode.LOCAL_STATE_INVALID,
        )

    fast_decisions, model_candidates = deterministic_scope_decisions(prepared.semantic_candidates)
    if fast_decisions and not model_candidates:
        anchor = prepared.semantic_candidates[0]
        model_candidates = (anchor,)
        fast_decisions = tuple(
            decision for decision in fast_decisions if decision.vacancy_id != anchor.vacancy_id
        )

    evaluator = semantic_evaluator
    if evaluator is None:
        try:
            evaluator = SubprocessSemanticAdapter(
                SemanticAdapterConfig(
                    command=prepared.semantic_adapter,
                    timeout_seconds=prepared.semantic_timeout_seconds,
                )
            )
        except ValueError as exc:
            raise QualificationServiceError(
                str(exc), QualificationReasonCode.SEMANTIC_ADAPTER_REQUIRED
            ) from exc

    model_result = _evaluate_semantic_with_bounded_retry(
        evaluator,
        candidates=model_candidates,
        policy=prepared.policy,
        profile=prepared.profile,
    )
    semantic_result = _combine_fastpath_with_model(
        semantic_candidates=prepared.semantic_candidates,
        fast_decisions=fast_decisions,
        model_result=model_result,
    )
    return EvaluatedParallelChunk(prepared=prepared, semantic_result=semantic_result)


def persist_parallel_candidate_chunk(
    evaluated: EvaluatedParallelChunk,
    *,
    config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
) -> QualificationResult:
    """Serialize one already-evaluated chunk after frozen-input drift checks."""
    prepared = evaluated.prepared
    qroot = prepared.qualification_root
    with QualificationLock(qroot):
        _verify_frozen_inputs(prepared, config_path=config_path, repo_root=repo_root)
        decisions = _prepare_decisions(
            ordered=prepared.selected,
            jit_candidates=prepared.semantic_candidates,
            deferred_ids=set(),
            semantic_result=evaluated.semantic_result,
            policy=prepared.policy,
            profile=prepared.profile,
        )
        manifest = _manifest(
            qualification_id=prepared.qualification_id,
            source=prepared.source,
            pipeline_digest=prepared.pipeline_digest,
            pipeline_snapshot_at=prepared.pipeline_snapshot_at,
            pipeline_age_hours=prepared.pipeline_age_hours,
            jit_limit=prepared.jit_limit,
            prepared=decisions,
            completed_at=datetime.now(UTC),
        )
        manifest.update(
            {
                "artifact_scope": PROCESS_CHUNK_SCOPE,
                "selected_candidate_ids": [candidate.vacancy_id for candidate in prepared.selected],
                "fact_pack_digest": prepared.fact_pack_digest,
                "fact_pack_provenance_digest": prepared.fact_pack_provenance_digest,
            }
        )
        try:
            manifest_ref, output_digest = write_qualification_artifacts(
                qroot,
                prepared.qualification_id,
                decisions=decisions.rows,
                manifest=manifest,
            )
        except QualificationStateError as exc:
            raise QualificationServiceError(
                str(exc), QualificationReasonCode.ARTIFACT_INTEGRITY_FAILED
            ) from exc

    return QualificationResult(
        state=QualificationState.RESULTS_READY,
        qualification_id=prepared.qualification_id,
        source_operation_id=prepared.source.operation_id,
        source_retrieval_run_id=prepared.source.retrieval_run_id,
        source_candidate_batch_digest=prepared.source.candidate_batch_digest,
        counts=decisions.counts,
        actionable_ids=decisions.actionable_ids,
        artifact_ref=manifest_ref,
        output_digest=output_digest,
        pipeline_snapshot_digest=prepared.pipeline_digest,
        policy_digest=decisions.policy_digest,
        profile_digest=decisions.profile_digest,
        adapter_ref=decisions.adapter_ref,
        model_ref=decisions.model_ref,
        reason_code=QualificationReasonCode.NONE,
    )


def record_parallel_candidate_failure(
    prepared: PreparedParallelChunk,
    error: SemanticAdapterError,
) -> QualificationServiceError:
    """Persist the same bounded safe failure evidence as the sequential chunk path."""
    detail_code = safe_semantic_failure_code(error)
    with QualificationLock(prepared.qualification_root):
        try:
            create_process_failure(
                prepared.qualification_root,
                prepared.qualification_id,
                source_operation_id=prepared.source.operation_id,
                source_candidate_batch_digest=str(prepared.source.candidate_batch_digest),
                candidate_ids=tuple(candidate.vacancy_id for candidate in prepared.selected),
                qualification_reason_code=QualificationReasonCode.SEMANTIC_ADAPTER_FAILED.value,
                safe_detail_code=detail_code,
                failed_at=datetime.now(UTC),
            )
        except QualificationStateError:
            return QualificationServiceError(
                "Process semantic failure marker could not be persisted safely.",
                QualificationReasonCode.ARTIFACT_INTEGRITY_FAILED,
            )
    return QualificationServiceError(detail_code, QualificationReasonCode.SEMANTIC_ADAPTER_FAILED)


def _validated_candidate_ids(
    source: CandidateBatchSource,
    candidate_ids: Sequence[str],
) -> tuple[str, ...]:
    selected_ids = tuple(candidate_ids)
    selected_id_set = set(selected_ids)
    if not 1 <= len(selected_ids) <= 20 or len(selected_id_set) != len(selected_ids):
        raise QualificationServiceError(
            "Process semantic chunk must contain 1 to 20 unique candidate IDs.",
            QualificationReasonCode.LOCAL_STATE_INVALID,
        )
    source_ids = {candidate.vacancy_id for candidate in source.candidates}
    if not selected_id_set.issubset(source_ids):
        raise QualificationServiceError(
            "Process semantic chunk contains a candidate outside its exact CandidateBatch.",
            QualificationReasonCode.CANDIDATE_BATCH_INVALID,
        )
    if source.candidate_batch_ref is None or source.candidate_batch_digest is None:
        raise QualificationServiceError(
            "Process semantic chunk requires a non-empty immutable CandidateBatch.",
            QualificationReasonCode.CANDIDATE_BATCH_INVALID,
        )
    return selected_ids


def _verify_frozen_inputs(
    prepared: PreparedParallelChunk,
    *,
    config_path: str | Path | None,
    repo_root: str | Path | None,
) -> None:
    try:
        config = load_qualification_config(prepared.qualification_root, config_path)
    except QualificationConfigError as exc:
        raise QualificationServiceError(str(exc), QualificationReasonCode.LOCAL_STATE_INVALID) from exc
    expected_config = (
        prepared.jit_limit,
        prepared.semantic_adapter,
        prepared.semantic_timeout_seconds,
        prepared.fact_pack_digest,
        prepared.fact_pack_provenance_digest,
    )
    current_config = (
        config.jit_limit,
        config.semantic_adapter,
        config.semantic_timeout_seconds,
        config.fact_pack_digest,
        config.fact_pack_provenance_digest,
    )
    if current_config != expected_config:
        raise QualificationServiceError(
            "Parallel semantic frozen configuration drifted before persistence.",
            QualificationReasonCode.LOCAL_STATE_INVALID,
        )
    try:
        pipeline = load_pipeline_snapshot(
            config.pipeline_snapshot,
            now=prepared.prepared_at,
            max_age_hours=config.pipeline_snapshot_max_age_hours,
        )
    except QualificationInputError as exc:
        raise QualificationServiceError(
            str(exc), QualificationReasonCode.PIPELINE_SNAPSHOT_INVALID
        ) from exc
    if pipeline.digest != prepared.pipeline_digest:
        raise QualificationServiceError(
            "Parallel semantic Pipeline snapshot drifted before persistence.",
            QualificationReasonCode.PIPELINE_SNAPSHOT_INVALID,
        )
    if prepared.semantic_candidates:
        try:
            policy = load_policy_context(repo_root)
            profile = load_profile_context(config.profile_context)
        except (QualificationInputError, QualificationIntegrityError) as exc:
            raise QualificationServiceError(
                str(exc), QualificationReasonCode.LOCAL_STATE_INVALID
            ) from exc
        if prepared.policy is None or prepared.profile is None:
            raise QualificationServiceError(
                "Parallel semantic frozen context is missing.",
                QualificationReasonCode.LOCAL_STATE_INVALID,
            )
        if policy.digest != prepared.policy.digest or profile.digest != prepared.profile.digest:
            raise QualificationServiceError(
                "Parallel semantic policy/profile drifted before persistence.",
                QualificationReasonCode.LOCAL_STATE_INVALID,
            )
