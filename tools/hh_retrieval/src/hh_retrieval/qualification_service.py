from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, Sequence

from .qualification_ambiguity_guard import guard_ambiguous_no_excerpt_rejection
from .qualification_config import QualificationConfigError, load_qualification_config
from .qualification_inputs import (
    CandidateBatchSource,
    QualificationInputError,
    QualificationIntegrityError,
    TextContext,
    apply_duplicate_history,
    load_latest_candidate_batch,
    load_pipeline_snapshot,
    load_policy_context,
    load_profile_context,
    newest_first,
)
from .qualification_models import (
    DuplicateState,
    QualificationCandidate,
    QualificationCandidateState,
    QualificationDecisionRow,
    QualificationReasonCode,
    QualificationResult,
    QualificationState,
    SemanticDecision,
    SemanticDecisionKind,
)
from .qualification_semantic import (
    SemanticAdapterConfig,
    SemanticAdapterError,
    SemanticAdapterResult,
    SubprocessSemanticAdapter,
)
from .qualification_state import (
    QualificationLock,
    QualificationStateError,
    create_qualification_run,
    default_qualification_root,
    validate_qualification_root,
    write_qualification_artifacts,
)


class SemanticEvaluator(Protocol):
    def evaluate(
        self,
        *,
        candidates: Sequence[QualificationCandidate],
        policy: TextContext,
        profile: TextContext,
    ) -> SemanticAdapterResult: ...


class QualificationServiceError(RuntimeError):
    def __init__(self, message: str, reason_code: QualificationReasonCode) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class _PreparedDecisions:
    rows: tuple[QualificationDecisionRow, ...]
    actionable_ids: tuple[str, ...]
    counts: dict[str, int]
    adapter_ref: str | None
    model_ref: str | None
    policy_digest: str | None
    profile_digest: str | None
    runtime_metadata: dict[str, object] | None


def qualify(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    now: datetime | None = None,
    semantic_evaluator: SemanticEvaluator | None = None,
) -> QualificationResult:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        source = load_latest_candidate_batch(operator_root)
    except QualificationInputError as exc:
        raise QualificationServiceError(str(exc), QualificationReasonCode.NO_CANDIDATE_BATCH) from exc
    except QualificationIntegrityError as exc:
        raise QualificationServiceError(
            str(exc), QualificationReasonCode.CANDIDATE_BATCH_INVALID
        ) from exc

    if not source.candidates:
        return QualificationResult(
            state=QualificationState.NO_CANDIDATES,
            qualification_id=None,
            source_operation_id=source.operation_id,
            source_retrieval_run_id=source.retrieval_run_id,
            source_candidate_batch_digest=None,
            counts={
                "input": 0,
                "exact_history_duplicates": 0,
                "same_role_history": 0,
                "semantic_evaluated": 0,
                "actionable": 0,
                "skip_scope": 0,
                "hold_verify": 0,
                "deferred_jit_limit": 0,
            },
            actionable_ids=(),
            reason_code=QualificationReasonCode.NO_CANDIDATE_BATCH,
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
        ordered = newest_first(with_history)
        non_duplicates = tuple(
            candidate
            for candidate in ordered
            if candidate.duplicate_state is not DuplicateState.EXACT_HISTORY_DUPLICATE
        )
        jit_candidates = non_duplicates[: config.jit_limit]
        deferred_ids = {candidate.vacancy_id for candidate in non_duplicates[config.jit_limit :]}

        semantic_result: SemanticAdapterResult | None = None
        policy: TextContext | None = None
        profile: TextContext | None = None
        if jit_candidates:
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
                semantic_result = evaluator.evaluate(
                    candidates=jit_candidates,
                    policy=policy,
                    profile=profile,
                )
            except SemanticAdapterError as exc:
                raise QualificationServiceError(
                    str(exc), QualificationReasonCode.SEMANTIC_ADAPTER_FAILED
                ) from exc

        prepared = _prepare_decisions(
            ordered=ordered,
            jit_candidates=jit_candidates,
            deferred_ids=deferred_ids,
            semantic_result=semantic_result,
            policy=policy,
            profile=profile,
        )
        qualification_id = _new_qualification_id(current)
        try:
            create_qualification_run(qroot, qualification_id)
            manifest_ref, output_digest = write_qualification_artifacts(
                qroot,
                qualification_id,
                decisions=prepared.rows,
                manifest=_manifest(
                    qualification_id=qualification_id,
                    source=source,
                    pipeline_digest=pipeline.digest,
                    pipeline_snapshot_at=pipeline.snapshot_at,
                    pipeline_age_hours=pipeline.age_hours,
                    jit_limit=config.jit_limit,
                    prepared=prepared,
                    completed_at=current,
                ),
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


def _prepare_decisions(
    *,
    ordered: Sequence[QualificationCandidate],
    jit_candidates: Sequence[QualificationCandidate],
    deferred_ids: set[str],
    semantic_result: SemanticAdapterResult | None,
    policy: TextContext | None,
    profile: TextContext | None,
) -> _PreparedDecisions:
    semantic_by_id: dict[str, SemanticDecision] = {}
    adapter_ref: str | None = None
    model_ref: str | None = None
    if semantic_result is not None:
        semantic_by_id = {decision.vacancy_id: decision for decision in semantic_result.decisions}
        expected = {candidate.vacancy_id for candidate in jit_candidates}
        if set(semantic_by_id) != expected or len(semantic_by_id) != len(semantic_result.decisions):
            raise QualificationServiceError(
                "Semantic decision identity set disagrees with JIT candidates.",
                QualificationReasonCode.SEMANTIC_RESPONSE_INVALID,
            )
        adapter_ref = semantic_result.adapter_ref
        model_ref = semantic_result.model_ref
    elif jit_candidates:
        raise QualificationServiceError(
            "Semantic decisions are missing for non-empty JIT candidates.",
            QualificationReasonCode.SEMANTIC_RESPONSE_INVALID,
        )

    rows: list[QualificationDecisionRow] = []
    actionable_ids: list[str] = []
    counts = {
        "input": len(ordered),
        "exact_history_duplicates": 0,
        "same_role_history": 0,
        "semantic_evaluated": len(jit_candidates),
        "actionable": 0,
        "skip_scope": 0,
        "hold_verify": 0,
        "deferred_jit_limit": 0,
    }
    for candidate in ordered:
        if candidate.duplicate_state is DuplicateState.EXACT_HISTORY_DUPLICATE:
            counts["exact_history_duplicates"] += 1
            rows.append(
                QualificationDecisionRow(
                    vacancy_id=candidate.vacancy_id,
                    duplicate_state=candidate.duplicate_state,
                    state=QualificationCandidateState.DUPLICATE_HISTORY,
                    duplicate_context=candidate.duplicate_context,
                )
            )
            continue
        if candidate.duplicate_state is DuplicateState.SAME_ROLE_NEW_ID_HISTORY:
            counts["same_role_history"] += 1
        if candidate.vacancy_id in deferred_ids:
            counts["deferred_jit_limit"] += 1
            rows.append(
                QualificationDecisionRow(
                    vacancy_id=candidate.vacancy_id,
                    duplicate_state=candidate.duplicate_state,
                    state=QualificationCandidateState.DEFERRED_JIT_LIMIT,
                    duplicate_context=candidate.duplicate_context,
                )
            )
            continue
        semantic = semantic_by_id.get(candidate.vacancy_id)
        if semantic is None:
            raise QualificationServiceError(
                "JIT candidate is missing a semantic decision.",
                QualificationReasonCode.SEMANTIC_RESPONSE_INVALID,
            )
        semantic = guard_ambiguous_no_excerpt_rejection(candidate, semantic)
        if semantic.decision is SemanticDecisionKind.ACTIONABLE:
            state = QualificationCandidateState.ACTIONABLE
            actionable_ids.append(candidate.vacancy_id)
            counts["actionable"] += 1
        elif semantic.decision is SemanticDecisionKind.SKIP_SCOPE:
            state = QualificationCandidateState.SKIP_SCOPE
            counts["skip_scope"] += 1
        else:
            state = QualificationCandidateState.HOLD_VERIFY
            counts["hold_verify"] += 1
        rows.append(
            QualificationDecisionRow(
                vacancy_id=candidate.vacancy_id,
                duplicate_state=candidate.duplicate_state,
                state=state,
                semantic_decision=semantic,
                duplicate_context=candidate.duplicate_context,
            )
        )
    if sum(
        counts[key]
        for key in (
            "exact_history_duplicates",
            "actionable",
            "skip_scope",
            "hold_verify",
            "deferred_jit_limit",
        )
    ) != len(ordered):
        raise QualificationServiceError(
            "Qualification partition does not conserve the input CandidateBatch.",
            QualificationReasonCode.ARTIFACT_INTEGRITY_FAILED,
        )
    return _PreparedDecisions(
        rows=tuple(rows),
        actionable_ids=tuple(actionable_ids),
        counts=counts,
        adapter_ref=adapter_ref,
        model_ref=model_ref,
        policy_digest=None if policy is None else policy.digest,
        profile_digest=None if profile is None else profile.digest,
        runtime_metadata=None if semantic_result is None else semantic_result.runtime_metadata,
    )


def _manifest(
    *,
    qualification_id: str,
    source: CandidateBatchSource,
    pipeline_digest: str,
    pipeline_snapshot_at: datetime,
    pipeline_age_hours: float,
    jit_limit: int,
    prepared: _PreparedDecisions,
    completed_at: datetime,
) -> dict[str, object]:
    return {
        "state": "COMPLETE",
        "qualification_id": qualification_id,
        "source_operation_id": source.operation_id,
        "source_retrieval_run_id": source.retrieval_run_id,
        "source_candidate_batch_ref": source.candidate_batch_ref,
        "source_candidate_batch_digest": source.candidate_batch_digest,
        "source_operational_contract_ref": source.operational_contract_ref,
        "pipeline_snapshot_digest": pipeline_digest,
        "pipeline_snapshot_at": pipeline_snapshot_at.astimezone(UTC).isoformat(),
        "pipeline_snapshot_age_hours": round(pipeline_age_hours, 6),
        "policy_digest": prepared.policy_digest,
        "profile_digest": prepared.profile_digest,
        "adapter_ref": prepared.adapter_ref,
        "model_ref": prepared.model_ref,
        "runtime_metadata": prepared.runtime_metadata,
        "jit_limit": jit_limit,
        "counts": prepared.counts,
        "actionable_ids": list(prepared.actionable_ids),
        "completed_at": completed_at.astimezone(UTC).isoformat(),
        "pipeline_write_count": 0,
        "hh_network_request_count": 0,
        "exact_live_verification_count": 0,
        "cv_adaptation_count": 0,
        "auto_apply_count": 0,
    }


def _new_qualification_id(now: datetime) -> str:
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%S")
    return f"qual-{stamp}-{secrets.token_hex(4)}"
