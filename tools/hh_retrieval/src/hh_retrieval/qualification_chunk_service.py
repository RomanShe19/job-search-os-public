from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

from .qualification_attempt import create_process_attempt, create_process_failure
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

PROCESS_CHUNK_SCOPE = "PROCESS_CHUNK_V1"
_REVIEWED_SEMANTIC_RETRY_CODES = frozenset(
    {
        "RUNTIME_TIMEOUT",
        "RUNTIME_FAILED",
        "REASON_CODE_DECISION_MISMATCH",
        "SCOPE_REJECT_EVIDENCE_MISSING",
        "EVIDENCE_FIELD_ABSENT",
        "SEMANTIC_RESPONSE_IDENTITY_DUPLICATE",
        "SEMANTIC_RESPONSE_IDENTITY_INCOMPLETE",
        "SEMANTIC_RESPONSE_EVIDENCE_FIELDS_DUPLICATE",
    }
)
_MAX_SEMANTIC_ATTEMPTS = 2


def _evaluate_semantic_with_bounded_retry(
    evaluator: SemanticEvaluator,
    *,
    candidates,
    policy: TextContext,
    profile: TextContext,
) -> SemanticAdapterResult:
    """Retry once only for reviewed retryable semantic failures on identical inputs."""
    for attempt_index in range(_MAX_SEMANTIC_ATTEMPTS):
        try:
            return evaluator.evaluate(
                candidates=candidates,
                policy=policy,
                profile=profile,
            )
        except SemanticAdapterError as exc:
            detail_code = safe_semantic_failure_code(exc)
            if attempt_index == 0 and detail_code in _REVIEWED_SEMANTIC_RETRY_CODES:
                continue
            raise
    raise AssertionError("bounded semantic retry loop exhausted without returning or raising")


def _combine_fastpath_with_model(
    *,
    semantic_candidates,
    fast_decisions,
    model_result: SemanticAdapterResult,
) -> SemanticAdapterResult:
    by_id = {decision.vacancy_id: decision for decision in fast_decisions}
    for decision in model_result.decisions:
        if decision.vacancy_id in by_id:
            raise QualificationServiceError(
                "Deterministic/model semantic decisions overlap.",
                QualificationReasonCode.SEMANTIC_RESPONSE_INVALID,
            )
        by_id[decision.vacancy_id] = decision
    expected = tuple(candidate.vacancy_id for candidate in semantic_candidates)
    if set(by_id) != set(expected) or len(by_id) != len(expected):
        raise QualificationServiceError(
            "Deterministic/model semantic decisions do not conserve candidate identities.",
            QualificationReasonCode.SEMANTIC_RESPONSE_INVALID,
        )
    return SemanticAdapterResult(
        adapter_ref=model_result.adapter_ref,
        model_ref=model_result.model_ref,
        decisions=tuple(by_id[vacancy_id] for vacancy_id in expected),
        runtime_metadata=model_result.runtime_metadata,
    )


def qualify_candidate_chunk(
    *,
    source: CandidateBatchSource,
    candidate_ids: Sequence[str],
    qualification_root: str | Path | None = None,
    config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    now: datetime | None = None,
    semantic_evaluator: SemanticEvaluator | None = None,
) -> QualificationResult:
    """Persist one immutable <=20-card semantic receipt for an exact CandidateBatch."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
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
                source_candidate_batch_digest=source.candidate_batch_digest,
                created_at=current,
            )
        except QualificationStateError as exc:
            raise QualificationServiceError(
                str(exc), QualificationReasonCode.ARTIFACT_INTEGRITY_FAILED
            ) from exc

        semantic_result: SemanticAdapterResult | None = None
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

            fast_decisions, model_candidates = deterministic_scope_decisions(semantic_candidates)
            # Preserve one real model evaluation when an entire chunk is literal-excluded.
            # This keeps existing adapter/model provenance truthful and homogeneous while
            # still reducing a 20-card all-excluded call to a single-card call.
            if fast_decisions and not model_candidates:
                anchor = semantic_candidates[0]
                model_candidates = (anchor,)
                fast_decisions = tuple(
                    decision
                    for decision in fast_decisions
                    if decision.vacancy_id != anchor.vacancy_id
                )

            evaluator = semantic_evaluator
            if evaluator is None:
                try:
                    evaluator = SubprocessSemanticAdapter(
                        SemanticAdapterConfig(
                            command=config.semantic_adapter,
                            timeout_seconds=config.semantic_timeout_seconds,
                        )
                    )
                except ValueError as exc:
                    raise QualificationServiceError(
                        str(exc), QualificationReasonCode.SEMANTIC_ADAPTER_REQUIRED
                    ) from exc
            try:
                model_result = _evaluate_semantic_with_bounded_retry(
                    evaluator,
                    candidates=model_candidates,
                    policy=policy,
                    profile=profile,
                )
                semantic_result = _combine_fastpath_with_model(
                    semantic_candidates=semantic_candidates,
                    fast_decisions=fast_decisions,
                    model_result=model_result,
                )
            except SemanticAdapterError as exc:
                detail_code = safe_semantic_failure_code(exc)
                try:
                    create_process_failure(
                        qroot,
                        qualification_id,
                        source_operation_id=source.operation_id,
                        source_candidate_batch_digest=source.candidate_batch_digest,
                        candidate_ids=tuple(candidate.vacancy_id for candidate in selected),
                        qualification_reason_code=(
                            QualificationReasonCode.SEMANTIC_ADAPTER_FAILED.value
                        ),
                        safe_detail_code=detail_code,
                        failed_at=datetime.now(UTC),
                    )
                except QualificationStateError as marker_exc:
                    raise QualificationServiceError(
                        "Process semantic failure marker could not be persisted safely.",
                        QualificationReasonCode.ARTIFACT_INTEGRITY_FAILED,
                    ) from marker_exc
                raise QualificationServiceError(
                    detail_code, QualificationReasonCode.SEMANTIC_ADAPTER_FAILED
                ) from exc

        prepared = _prepare_decisions(
            ordered=selected,
            jit_candidates=semantic_candidates,
            deferred_ids=set(),
            semantic_result=semantic_result,
            policy=policy,
            profile=profile,
        )
        manifest = _manifest(
            qualification_id=qualification_id,
            source=source,
            pipeline_digest=pipeline.digest,
            pipeline_snapshot_at=pipeline.snapshot_at,
            pipeline_age_hours=pipeline.age_hours,
            jit_limit=config.jit_limit,
            prepared=prepared,
            completed_at=current,
        )
        manifest.update(
            {
                "artifact_scope": PROCESS_CHUNK_SCOPE,
                "selected_candidate_ids": [candidate.vacancy_id for candidate in selected],
                "fact_pack_digest": config.fact_pack_digest,
                "fact_pack_provenance_digest": config.fact_pack_provenance_digest,
            }
        )
        try:
            manifest_ref, output_digest = write_qualification_artifacts(
                qroot,
                qualification_id,
                decisions=prepared.rows,
                manifest=manifest,
            )
        except QualificationStateError as exc:
            raise QualificationServiceError(
                str(exc), QualificationReasonCode.ARTIFACT_INTEGRITY_FAILED
            ) from exc
        return QualificationResult(
            state=QualificationState.RESULTS_READY,
            qualification_id=qualification_id,
            source_operation_id=source.operation_id,
            source_retrieval_run_id=source.retrieval_run_id,
            source_candidate_batch_digest=source.candidate_batch_digest,
            counts=prepared.counts,
            actionable_ids=prepared.actionable_ids,
            artifact_ref=manifest_ref,
            output_digest=output_digest,
            pipeline_snapshot_digest=pipeline.digest,
            policy_digest=prepared.policy_digest,
            profile_digest=prepared.profile_digest,
            adapter_ref=prepared.adapter_ref,
            model_ref=prepared.model_ref,
            reason_code=QualificationReasonCode.NONE,
        )
