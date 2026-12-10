from __future__ import annotations

import json
import secrets
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, Sequence

from .action3_jd_invalidation import compute_normalized_jd_sha256
from .verification_semantic_cache import SemanticCache, SemanticCacheError
from .browser_exact_transport import (
    BrowserExactFetchOutcome,
    BrowserNativeExactFetcher,
    ExactTerminalObservation,
)
from .contracts import FailureKind
from .phase3 import DEFAULT_INTER_REQUEST_DELAY_SECONDS
from .phase10 import (
    ExactFetchOutcome,
    ExactVacancyRequest,
    ExactVacancyStatus,
    FullJDEvidence,
    Phase10GroundTruthStore,
    Phase10StoreIntegrityError,
)
from .preparation_verifier import (
    ADAPTER_REF as FINAL_ADAPTER_REF,
    CONTRACT_DIGEST as FINAL_CONTRACT_DIGEST,
    FinalVerifierError,
    evaluate as evaluate_preparation,
)
from .qualification_chunk_service import PROCESS_CHUNK_SCOPE
from .qualification_codex import is_supported_codex_cli_version, is_supported_semantic_model
from .qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from .qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from .qualification_codex import MODEL as QUALIFICATION_MODEL
from .qualification_config import QualificationConfigError, load_qualification_config
from .qualification_inputs import (
    CandidateBatchSource,
    QualificationInputError,
    QualificationIntegrityError,
    TextContext,
    load_latest_candidate_batch,
    load_pipeline_snapshot,
    load_policy_context,
    load_profile_context,
)
from .qualification_models import QualificationCandidate, QualificationCandidateState
from .qualification_state import (
    QualificationStateError,
    default_qualification_root,
    read_decisions_bytes,
    read_qualification_manifest,
    validate_qualification_root,
)
from .verification_codex import (
    ADAPTER_REF as VERIFICATION_ADAPTER_REF,
    CONTRACT_DIGEST as VERIFICATION_CONTRACT_DIGEST,
    FULL_VERIFICATION_TASK,
    MODEL as VERIFICATION_MODEL,
    SOURCING_ONLY_ADAPTER_REF,
    SOURCING_ONLY_CONTRACT_DIGEST,
    SOURCING_ONLY_TASK,
    VerificationSemanticError,
    _validate_decision_consistency,
    evaluate as evaluate_full_jd,
)
from .verification_models import (
    CvAdaptationDecision,
    EligibilityDecision,
    FinalVerifierDecision,
    FinalVerifierVerdict,
    FitDecision,
    FullJDSemanticDecision,
    GeographyDecision,
    ScopeDecision,
    VerificationCandidateState,
    VerificationDecisionRow,
    VerificationReasonCode,
    VerificationResult,
    VerificationState,
    WorkFromRussia,
)
from .verification_source_recovery import RecoveryParent, load_recovery_parent
from .verification_qualification_binding import (
    VerificationQualificationBindingError,
    load_explicit_qualification_binding,
)
from .verification_state import (
    VerificationLock,
    VerificationStateError,
    create_verification_run,
    default_verification_root,
    phase10_store_path,
    validate_verification_root,
    write_verification_artifacts,
)

EXACT_REUSE_TTL = timedelta(hours=24)
_MAX_TARGETS = 20
_MAX_SEMANTIC_WORKERS = 6
_FUTURE_TOLERANCE = timedelta(minutes=5)
_RESTRICTED_TERMINAL_REASON = "BROWSER_ACCESS_RESTRICTED"


class VerificationServiceError(RuntimeError):
    def __init__(self, message: str, reason_code: VerificationReasonCode) -> None:
        super().__init__(message)
        self.reason_code = reason_code


class ExactFetcher(Protocol):
    def fetch(
        self, request: ExactVacancyRequest
    ) -> ExactFetchOutcome | BrowserExactFetchOutcome: ...


class SemanticVerifier(Protocol):
    def __call__(
        self,
        evidence: FullJDEvidence,
        policy: TextContext,
        profile: TextContext,
    ) -> tuple[FullJDSemanticDecision, dict[str, object]]: ...


class PreparationVerifier(Protocol):
    def __call__(
        self,
        evidence: FullJDEvidence,
        decision: FullJDSemanticDecision,
        policy: TextContext,
        profile: TextContext,
    ) -> tuple[FinalVerifierDecision, dict[str, object]]: ...


def verify(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    verification_root: str | Path | None = None,
    qualification_config: str | Path | None = None,
    qualification_id: str | None = None,
    recover_source_unresolved_from: str | None = None,
    repo_root: str | Path | None = None,
    now: datetime | None = None,
    fetcher: ExactFetcher | None = None,
    semantic_verifier: SemanticVerifier | None = None,
    final_verifier: PreparationVerifier | None = None,
    semantic_workers: int | None = None,
    sourcing_only: bool = False,
    use_semantic_cache: bool = False,
    sleeper=time.sleep,
) -> VerificationResult:
    if recover_source_unresolved_from is not None and qualification_id is None:
        raise VerificationServiceError("Source recovery requires qualification_id.", VerificationReasonCode.QUALIFICATION_REQUIRED)
    current = (now or datetime.now(UTC)).astimezone(UTC)
    qroot: Path | None = None
    explicit_binding = None
    if qualification_id is None:
        try:
            source = load_latest_candidate_batch(operator_root)
        except QualificationInputError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.QUALIFICATION_REQUIRED
            ) from exc
        except QualificationIntegrityError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.SOURCE_INTEGRITY_UNCERTAIN
            ) from exc
    else:
        try:
            qroot = validate_qualification_root(
                qualification_root or default_qualification_root()
            )
        except QualificationStateError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.LOCAL_STATE_INVALID
            ) from exc
        try:
            explicit_binding = load_explicit_qualification_binding(
                qroot=qroot,
                operator_root=operator_root,
                qualification_id=qualification_id,
            )
        except VerificationQualificationBindingError as exc:
            reason = {
                "REQUIRED": VerificationReasonCode.QUALIFICATION_REQUIRED,
                "STALE": VerificationReasonCode.QUALIFICATION_CONTRACT_STALE,
                "INVALID": VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
            }.get(exc.kind, VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID)
            raise VerificationServiceError(str(exc), reason) from exc
        source = explicit_binding.source

    if not source.candidates or source.candidate_batch_digest is None:
        return VerificationResult(
            state=VerificationState.NO_TARGETS,
            verification_id=None,
            source_qualification_id=qualification_id,
            source_candidate_batch_digest=source.candidate_batch_digest,
            counts={"targets": 0},
            reason_code=VerificationReasonCode.NONE,
        )

    try:
        if qroot is None:
            qroot = validate_qualification_root(
                qualification_root or default_qualification_root()
            )
        vroot = validate_verification_root(verification_root or default_verification_root())
    except (QualificationStateError, VerificationStateError) as exc:
        raise VerificationServiceError(str(exc), VerificationReasonCode.LOCAL_STATE_INVALID) from exc

    with VerificationLock(vroot):
        try:
            config = load_qualification_config(qroot, qualification_config)
            pipeline = load_pipeline_snapshot(
                config.pipeline_snapshot,
                now=current,
                max_age_hours=config.pipeline_snapshot_max_age_hours,
            )
            profile = load_profile_context(config.profile_context)
            policy = load_policy_context(repo_root)
        except QualificationConfigError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.LOCAL_STATE_INVALID
            ) from exc
        except QualificationInputError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.PIPELINE_SNAPSHOT_INVALID
            ) from exc
        except QualificationIntegrityError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.POLICY_CONTEXT_INVALID
            ) from exc

        if explicit_binding is None:
            qualification_id, manifest, decision_rows = _load_accepted_qualification(
                qroot=qroot,
                source=source,
            )
        else:
            qualification_id = explicit_binding.qualification_id
            manifest = explicit_binding.manifest
            decision_rows = explicit_binding.decision_rows
        _validate_qualification_context(
            manifest=manifest,
            pipeline_digest=pipeline.digest,
            profile=profile,
            policy=policy,
            fact_pack_digest=config.fact_pack_digest,
            fact_pack_provenance_digest=config.fact_pack_provenance_digest,
        )
        targets = _select_targets(source, decision_rows)
        if not targets:
            return VerificationResult(
                state=VerificationState.NO_TARGETS,
                verification_id=None,
                source_qualification_id=qualification_id,
                source_candidate_batch_digest=source.candidate_batch_digest,
                counts={"targets": 0},
                reason_code=VerificationReasonCode.NONE,
            )
        if len(targets) > _MAX_TARGETS:
            raise VerificationServiceError(
                "Accepted qualification produced more than 20 verification targets.",
                VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
            )

        recovery_parent: RecoveryParent | None = None
        carried_rows: list[VerificationDecisionRow] = []
        carried_pipeline_rows: list[dict[str, object]] = []
        if recover_source_unresolved_from is not None:
            try:
                recovery_parent = load_recovery_parent(
                    vroot=vroot, verification_id=recover_source_unresolved_from,
                    qualification_id=qualification_id or "", source=source,
                    qualification_manifest=manifest, pipeline_digest=pipeline.digest,
                    profile_digest=profile.digest, policy_digest=policy.digest,
                    sourcing_only=sourcing_only,
                )
            except ValueError as exc:
                raise VerificationServiceError(str(exc), VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED) from exc
            original_ids = {candidate.vacancy_id for candidate, _ in targets}
            if {row.vacancy_id for row in recovery_parent.rows} != original_ids:
                raise VerificationServiceError("Recovery parent target identities do not match qualification.", VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED)
            targets_by_id = {candidate.vacancy_id: (candidate, state) for candidate, state in targets}
            for parent_row in recovery_parent.rows:
                candidate, expected_state = targets_by_id[parent_row.vacancy_id]
                if parent_row.exact_url != candidate.exact_url or parent_row.qualification_state != expected_state:
                    raise VerificationServiceError("Recovery parent target context does not match qualification.", VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED)
                if parent_row.state is VerificationCandidateState.READY:
                    _final_verify_row(parent_row, now=current if now is not None else datetime.now(UTC))
            retry_ids = {row.vacancy_id for row in recovery_parent.rows if row.state is VerificationCandidateState.SOURCE_UNRESOLVED}
            if not retry_ids:
                return recovery_parent.result
            carried_rows = [row for row in recovery_parent.rows if row.vacancy_id not in retry_ids]

            carried_pipeline_rows.extend(
                _pipeline_handoff_row(candidate=row, decision=row.semantic_decision, verification_id="PENDING")
                for row in carried_rows
                if row.state is VerificationCandidateState.READY and row.semantic_decision is not None
            )
            targets = tuple(item for item in targets if item[0].vacancy_id in retry_ids)

        try:
            evidence_store = Phase10GroundTruthStore(phase10_store_path(vroot))
        except Phase10StoreIntegrityError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.LOCAL_STATE_INVALID
            ) from exc

        if semantic_workers is None:
            effective_workers = (
                config.semantic_workers
                if semantic_verifier is None and final_verifier is None
                else 1
            )
        else:
            effective_workers = semantic_workers
        if type(effective_workers) is not int or not 1 <= effective_workers <= _MAX_SEMANTIC_WORKERS:
            raise VerificationServiceError(
                "semantic_workers must be an integer between 1 and 6.",
                VerificationReasonCode.LOCAL_STATE_INVALID,
            )

        rows: list[VerificationDecisionRow] = []
        semantic_metadata: list[dict[str, object]] = []
        final_metadata: list[dict[str, object]] = []
        ready_ids: list[str] = []
        preparation_ids: list[str] = []
        hold_ids: list[str] = []
        pipeline_rows: list[dict[str, object]] = []
        network_requests = 0
        reused_evidence = 0
        semantic_calls = 0
        semantic_cache_hits = 0
        try:
            semantic_cache = SemanticCache(vroot) if use_semantic_cache else None
        except SemanticCacheError as exc:
            raise VerificationServiceError(str(exc), VerificationReasonCode.LOCAL_STATE_INVALID) from exc
        cache_contexts: dict[int, dict] = {}
        cached_decisions: dict[int, tuple] = {}
        final_calls = 0
        active_fetcher = fetcher
        network_started = False

        verifier = semantic_verifier or (
            _default_sourcing_semantic_verifier if sourcing_only else _default_semantic_verifier
        )
        final_checker = final_verifier or evaluate_preparation
        pipeline_rows.extend(carried_pipeline_rows)

        # Phase 1 (serial): exact HH retrieval + local evidence_store persistence.
        staged_rows: list[VerificationDecisionRow | None] = [None] * len(targets)
        live_work: list[tuple[int, QualificationCandidate, str, FullJDEvidence]] = []
        for idx, (candidate, qualification_state) in enumerate(targets):
            evidence_now = datetime.now(UTC) if now is None else current
            evidence = _reusable_evidence(
                evidence_store,
                candidate=candidate,
                now=evidence_now,
            )
            if evidence is not None:
                reused_evidence += 1
            else:
                if active_fetcher is None:
                    active_fetcher = BrowserNativeExactFetcher()
                if network_started:
                    sleeper(DEFAULT_INTER_REQUEST_DELAY_SECONDS)
                outcome = active_fetcher.fetch(
                    ExactVacancyRequest(candidate.vacancy_id, candidate.exact_url)
                )
                network_started = True
                network_requests += outcome.attempts
                terminal = (
                    outcome.terminal_observation
                    if isinstance(outcome, BrowserExactFetchOutcome)
                    else None
                )
                if terminal is not None:
                    staged_rows[idx] = _terminal_observation_row(
                        candidate,
                        qualification_state=qualification_state,
                        observation=terminal,
                    )
                    continue
                if outcome.evidence is None:
                    failure = outcome.failure or FailureKind.PARSE_DRIFT
                    fatal = _fatal_source_reason(failure)
                    if failure is FailureKind.TRANSPORT_BROWSER_FAILED:
                        fatal = VerificationReasonCode.SOURCE_FETCH_FAILED
                    if fatal is not None:
                        raise VerificationServiceError(
                            f"Exact verification stopped safely: {failure.value}.", fatal
                        )
                    staged_rows[idx] = VerificationDecisionRow(
                        vacancy_id=candidate.vacancy_id,
                        qualification_state=qualification_state,
                        state=VerificationCandidateState.SOURCE_UNRESOLVED,
                        exact_url=candidate.exact_url,
                        title=candidate.title,
                        company_name=candidate.company_name,
                        vacancy_status=ExactVacancyStatus.UNRESOLVED.value,
                        verified_at=None,
                        evidence_digest=None,
                        source_failure=failure.value,
                        semantic_failure=None,
                    )
                    continue
                evidence = outcome.evidence
                try:
                    evidence_store.store_evidence(evidence)
                except Phase10StoreIntegrityError as exc:
                    raise VerificationServiceError(
                        str(exc), VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED
                    ) from exc

            if evidence.exact_url != candidate.exact_url or evidence.vacancy_id != candidate.vacancy_id:
                raise VerificationServiceError(
                    "Exact evidence identity disagrees with qualification candidate.",
                    VerificationReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
                )
            if evidence.vacancy_status in {
                ExactVacancyStatus.CLOSED,
                ExactVacancyStatus.ARCHIVED,
            }:
                staged_rows[idx] = _terminal_source_row(
                    candidate,
                    qualification_state=qualification_state,
                    evidence=evidence,
                )
                continue
            if evidence.vacancy_status is not ExactVacancyStatus.LIVE:
                raise VerificationServiceError(
                    "Persisted exact evidence contains an unresolved status.",
                    VerificationReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
                )
            if semantic_cache is not None:
                context = dict(
                    vacancy_id=candidate.vacancy_id,
                    normalized_jd_sha256=compute_normalized_jd_sha256(
                        vacancy_id=evidence.vacancy_id, title=evidence.title,
                        company_name=evidence.company_name, description=evidence.description),
                    policy_digest=policy.digest, profile_digest=profile.digest,
                    contract_digest=(SOURCING_ONLY_CONTRACT_DIGEST if sourcing_only else VERIFICATION_CONTRACT_DIGEST),
                    adapter_ref=(SOURCING_ONLY_ADAPTER_REF if sourcing_only else VERIFICATION_ADAPTER_REF),
                    sourcing_only=sourcing_only,
                )
                cache_contexts[idx] = context
                try:
                    cached = semantic_cache.get(context)
                except SemanticCacheError as exc:
                    raise VerificationServiceError(str(exc), VerificationReasonCode.LOCAL_STATE_INVALID) from exc
                if cached is not None:
                    cached_decisions[idx] = cached
            live_work.append((idx, candidate, qualification_state, evidence))

        # Phase 2 (parallel read/model only): full-JD semantic (+ optional final_verifier).
        def _evaluate_one(
            item: tuple[int, QualificationCandidate, str, FullJDEvidence],
        ) -> tuple[
            int,
            VerificationDecisionRow,
            dict[str, object] | None,
            dict[str, object] | None,
            int,
            int,
        ]:
            item_idx, item_candidate, item_qstate, item_evidence = item
            try:
                if item_idx in cached_decisions:
                    decision, metadata = cached_decisions[item_idx]
                else:
                    decision, metadata = verifier(item_evidence, policy, profile)
            except VerificationSemanticError as exc:
                code = str(exc)
                if code in {"JD_BUDGET_EXCEEDED", "INPUT_BUDGET_EXCEEDED"}:
                    budget_row = VerificationDecisionRow(
                        vacancy_id=item_candidate.vacancy_id,
                        qualification_state=item_qstate,
                        state=VerificationCandidateState.HOLD_VERIFY,
                        exact_url=item_evidence.exact_url,
                        title=item_evidence.title,
                        company_name=item_evidence.company_name,
                        vacancy_status=item_evidence.vacancy_status.value,
                        verified_at=item_evidence.retrieved_at.isoformat(),
                        evidence_digest=item_evidence.evidence_digest,
                        source_failure=None,
                        semantic_failure=code,
                    )
                    return item_idx, budget_row, None, None, 0, 0
                raise VerificationServiceError(
                    "Full-JD semantic verification failed closed.",
                    VerificationReasonCode.SEMANTIC_ADAPTER_FAILED,
                ) from exc
            _validate_semantic_metadata(metadata, sourcing_only=sourcing_only)
            if decision.vacancy_id != item_candidate.vacancy_id:
                raise VerificationServiceError(
                    "Full-JD semantic decision identity disagreed with target vacancy.",
                    VerificationReasonCode.SEMANTIC_RESPONSE_INVALID,
                )
            if sourcing_only:
                try:
                    _validate_decision_consistency(decision, sourcing_only=True)
                except VerificationSemanticError as exc:
                    raise VerificationServiceError(
                        f"Full-JD semantic decision failed consistency gate: {exc}.",
                        VerificationReasonCode.SEMANTIC_RESPONSE_INVALID,
                    ) from exc
            state = _derived_state(decision, sourcing_only=sourcing_only)
            final_decision: FinalVerifierDecision | None = None
            final_meta_out: dict[str, object] | None = None
            item_final_calls = 0
            if not sourcing_only and state is VerificationCandidateState.READY:
                try:
                    final_decision, final_meta = final_checker(
                        item_evidence, decision, policy, profile
                    )
                    item_final_calls = 1
                except FinalVerifierError as exc:
                    raise VerificationServiceError(
                        "Final preparation verification failed closed.",
                        VerificationReasonCode.FINAL_VERIFIER_FAILED,
                    ) from exc
                _validate_final_metadata(final_meta)
                final_meta_out = dict(final_meta)
                if final_decision.verdict is FinalVerifierVerdict.FAIL:
                    state = VerificationCandidateState.PREPARATION_REQUIRED

            row = VerificationDecisionRow(
                vacancy_id=item_candidate.vacancy_id,
                qualification_state=item_qstate,
                state=state,
                exact_url=item_evidence.exact_url,
                title=item_evidence.title,
                company_name=item_evidence.company_name,
                vacancy_status=item_evidence.vacancy_status.value,
                verified_at=item_evidence.retrieved_at.isoformat(),
                evidence_digest=item_evidence.evidence_digest,
                source_failure=None,
                semantic_failure=None,
                semantic_decision=decision,
                final_verifier=final_decision,
            )
            return (item_idx, row, dict(metadata), final_meta_out,
                    int(item_idx not in cached_decisions), item_final_calls)

        evaluated_by_idx: dict[
            int,
            tuple[
                VerificationDecisionRow,
                dict[str, object] | None,
                dict[str, object] | None,
                int,
                int,
            ],
        ] = {}
        if effective_workers == 1 or len(live_work) <= 1:
            for item in live_work:
                item_idx, row, sem_meta, fin_meta, sem_cnt, fin_cnt = _evaluate_one(item)
                evaluated_by_idx[item_idx] = (row, sem_meta, fin_meta, sem_cnt, fin_cnt)
        else:
            with ThreadPoolExecutor(max_workers=effective_workers) as executor:
                futures = [executor.submit(_evaluate_one, item) for item in live_work]
                for future in futures:
                    item_idx, row, sem_meta, fin_meta, sem_cnt, fin_cnt = future.result()
                    evaluated_by_idx[item_idx] = (row, sem_meta, fin_meta, sem_cnt, fin_cnt)

        # Phase 3 (serial): deterministic ordering, final row gate validation, and aggregation.
        for idx, (candidate, _) in enumerate(targets):
            sem_meta = None
            if idx in evaluated_by_idx:
                row, sem_meta, fin_meta, sem_cnt, fin_cnt = evaluated_by_idx[idx]
                semantic_calls += sem_cnt
                semantic_cache_hits += int(idx in cached_decisions)
                final_calls += fin_cnt
                if sem_meta is not None:
                    semantic_metadata.append(sem_meta)
                if fin_meta is not None:
                    final_metadata.append(fin_meta)
                _final_verify_row(
                    row, now=datetime.now(UTC) if now is None else current
                )
            else:
                staged = staged_rows[idx]
                assert staged is not None
                row = staged
            if (semantic_cache is not None and idx in cache_contexts
                    and idx not in cached_decisions and row.semantic_decision is not None
                    and sem_meta is not None):
                try:
                    semantic_cache.put(cache_contexts[idx], row.semantic_decision, sem_meta)
                except SemanticCacheError as exc:
                    raise VerificationServiceError(str(exc), VerificationReasonCode.LOCAL_STATE_INVALID) from exc
            rows.append(row)
            if row.state is VerificationCandidateState.READY:
                assert row.semantic_decision is not None
                ready_ids.append(candidate.vacancy_id)
                pipeline_rows.append(
                    _pipeline_handoff_row(
                        candidate=row,
                        decision=row.semantic_decision,
                        verification_id="PENDING",
                    )
                )
            elif row.state is VerificationCandidateState.PREPARATION_REQUIRED:
                preparation_ids.append(candidate.vacancy_id)
            elif row.state in {
                VerificationCandidateState.HOLD_VERIFY,
                VerificationCandidateState.SOURCE_UNRESOLVED,
            }:
                hold_ids.append(candidate.vacancy_id)

        if recovery_parent is not None:
            rows = carried_rows + rows
            validation_now = current if now is not None else datetime.now(UTC)
            for completed_row in rows:
                if completed_row.state is VerificationCandidateState.READY:
                    _final_verify_row(completed_row, now=validation_now)
        verification_id = _new_verification_id(current)
        pipeline_rows = [
            {**row, "verification_id": verification_id} for row in pipeline_rows
        ]
        counts = Counter(row.state.value for row in rows)
        ready_ids = [row.vacancy_id for row in rows if row.state is VerificationCandidateState.READY]
        preparation_ids = [row.vacancy_id for row in rows if row.state is VerificationCandidateState.PREPARATION_REQUIRED]
        hold_ids = [row.vacancy_id for row in rows if row.state in {VerificationCandidateState.HOLD_VERIFY, VerificationCandidateState.SOURCE_UNRESOLVED}]
        manifest_payload = {
            "state": "COMPLETE",
            "source_qualification_id": qualification_id,
            "source_operation_id": source.operation_id,
            "source_retrieval_run_id": source.retrieval_run_id,
            "source_candidate_batch_digest": source.candidate_batch_digest,
            "source_operational_contract_ref": source.operational_contract_ref,
            **({
                "recovery_parent_verification_id": recovery_parent.verification_id,
                "recovery_parent_output_digest": recovery_parent.output_digest,
                "recovered_ids": sorted(row.vacancy_id for row in rows if row.vacancy_id not in {item.vacancy_id for item in carried_rows}),
            } if recovery_parent is not None else {}),
            "qualification_adapter_ref": QUALIFICATION_ADAPTER_REF,
            "qualification_model_ref": QUALIFICATION_MODEL,
            "qualification_contract_digest": QUALIFICATION_CONTRACT_DIGEST,
            "pipeline_snapshot_digest": pipeline.digest,
            "policy_digest": policy.digest,
            "profile_digest": profile.digest,
            "verification_adapter_ref": (
                SOURCING_ONLY_ADAPTER_REF if sourcing_only else VERIFICATION_ADAPTER_REF
            ),
            "verification_model_ref": VERIFICATION_MODEL,
            "verification_contract_digest": (
                SOURCING_ONLY_CONTRACT_DIGEST if sourcing_only else VERIFICATION_CONTRACT_DIGEST
            ),
            "final_verifier_adapter_ref": None if sourcing_only else FINAL_ADAPTER_REF,
            "final_verifier_contract_digest": None if sourcing_only else FINAL_CONTRACT_DIGEST,
            "exact_reuse_ttl_hours": 24,
            "counts": {
                "targets": len(rows),
                "ready": counts.get(VerificationCandidateState.READY.value, 0),
                "preparation_required": counts.get(
                    VerificationCandidateState.PREPARATION_REQUIRED.value, 0
                ),
                "hold_verify": counts.get(VerificationCandidateState.HOLD_VERIFY.value, 0),
                "source_unresolved": counts.get(
                    VerificationCandidateState.SOURCE_UNRESOLVED.value, 0
                ),
                "skip_closed": counts.get(VerificationCandidateState.SKIP_CLOSED.value, 0),
                "skip_geo": counts.get(VerificationCandidateState.SKIP_GEO.value, 0),
                "skip_scope": counts.get(VerificationCandidateState.SKIP_SCOPE.value, 0),
                "skip_objective_blocker": counts.get(
                    VerificationCandidateState.SKIP_OBJECTIVE_BLOCKER.value, 0
                ),
                "skip_fit": counts.get(VerificationCandidateState.SKIP_FIT.value, 0),
            },
            "ready_ids": ready_ids,
            "preparation_required_ids": preparation_ids,
            "hold_ids": hold_ids,
            "runtime_summary": {
                "exact_network_requests": network_requests,
                "exact_evidence_reused": reused_evidence,
                "semantic_workers": effective_workers,
                "sourcing_only": sourcing_only,
                "semantic_calls": semantic_calls,
                "semantic_cache_hits": semantic_cache_hits,
                "semantic_input_tokens": _sum_metric(semantic_metadata, "input_tokens"),
                "semantic_output_tokens": _sum_metric(semantic_metadata, "output_tokens"),
                "semantic_elapsed_ms": _sum_metric(semantic_metadata, "elapsed_ms"),
                "final_verifier_calls": final_calls,
                "final_input_tokens": _sum_metric(final_metadata, "input_tokens"),
                "final_output_tokens": _sum_metric(final_metadata, "output_tokens"),
                "final_elapsed_ms": _sum_metric(final_metadata, "elapsed_ms"),
                "cost_usd": "UNKNOWN",
            },
            "completed_at": current.isoformat(),
            "pipeline_handoff_count": len(pipeline_rows),
            "pipeline_write_count": 0,
            "cv_fork_count": 0,
            "auto_apply_count": 0,
        }
        try:
            create_verification_run(vroot, verification_id)
            artifact_ref, output_digest, pipeline_ref, pipeline_digest = (
                write_verification_artifacts(
                    vroot,
                    verification_id,
                    rows=rows,
                    manifest=manifest_payload,
                    pipeline_rows=pipeline_rows,
                )
            )
        except VerificationStateError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED
            ) from exc
        return VerificationResult(
            state=VerificationState.RESULTS_READY,
            verification_id=verification_id,
            source_qualification_id=qualification_id,
            source_candidate_batch_digest=source.candidate_batch_digest,
            counts=manifest_payload["counts"],
            ready_ids=tuple(row.vacancy_id for row in rows if row.state is VerificationCandidateState.READY),
            preparation_required_ids=tuple(row.vacancy_id for row in rows if row.state is VerificationCandidateState.PREPARATION_REQUIRED),
            hold_ids=tuple(row.vacancy_id for row in rows if row.state in {VerificationCandidateState.HOLD_VERIFY, VerificationCandidateState.SOURCE_UNRESOLVED}),
            artifact_ref=artifact_ref,
            output_digest=output_digest,
            pipeline_packet_ref=pipeline_ref,
            pipeline_packet_digest=pipeline_digest,
            reason_code=VerificationReasonCode.NONE,
        )


def _load_accepted_qualification(
    *,
    qroot: Path,
    source: CandidateBatchSource,
) -> tuple[str, dict[str, object], tuple[dict[str, object], ...]]:
    runs_root = qroot / "runs"
    if not runs_root.is_dir() or runs_root.is_symlink():
        raise VerificationServiceError(
            "No safe qualification runs directory exists.",
            VerificationReasonCode.QUALIFICATION_REQUIRED,
        )
    same_source: list[tuple[str, str, dict[str, object]]] = []
    accepted: list[tuple[str, str, dict[str, object]]] = []
    for child in runs_root.iterdir():
        if child.is_symlink() or not child.is_dir():
            raise VerificationServiceError(
                "Qualification runs directory contains an unsafe entry.",
                VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
            )
        if not (child / "qualification.json").is_file():
            continue
        try:
            manifest = read_qualification_manifest(qroot, child.name)
        except QualificationStateError as exc:
            raise VerificationServiceError(
                str(exc), VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID
            ) from exc
        if (
            manifest.get("state") != "COMPLETE"
            or manifest.get("source_candidate_batch_digest") != source.candidate_batch_digest
        ):
            continue
        completed_at = str(manifest.get("completed_at") or "")
        item = (completed_at, child.name, manifest)
        same_source.append(item)
        runtime_metadata = manifest.get("runtime_metadata")
        if (
            manifest.get("adapter_ref") == QUALIFICATION_ADAPTER_REF
            and is_supported_semantic_model(manifest.get("model_ref"))
            and isinstance(runtime_metadata, dict)
            and is_supported_codex_cli_version(runtime_metadata.get("runtime_version"))
            and is_supported_semantic_model(runtime_metadata.get("model"))
            and runtime_metadata.get("model") == manifest.get("model_ref")
            and runtime_metadata.get("reasoning") == "low"
            and runtime_metadata.get("contract_digest") == QUALIFICATION_CONTRACT_DIGEST
            and runtime_metadata.get("tools_used") == 0
            and runtime_metadata.get("cost_usd") == "UNKNOWN"
        ):
            accepted.append(item)
    if not accepted:
        reason = (
            VerificationReasonCode.QUALIFICATION_CONTRACT_STALE
            if same_source
            else VerificationReasonCode.QUALIFICATION_REQUIRED
        )
        raise VerificationServiceError(
            "Run .\\hh.ps1 qualify on the accepted v5 contract before MVP-C verification.",
            reason,
        )
    accepted.sort(key=lambda item: (item[0], item[1]))
    _completed_at, qualification_id, manifest = accepted[-1]
    try:
        raw = read_decisions_bytes(qroot, qualification_id).decode("utf-8")
    except (QualificationStateError, UnicodeDecodeError) as exc:
        raise VerificationServiceError(
            "Qualification decisions artifact is unreadable.",
            VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
        ) from exc
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise VerificationServiceError(
                "Qualification decisions artifact contains malformed JSONL.",
                VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
            ) from exc
        if not isinstance(row, dict) or not isinstance(row.get("vacancy_id"), str):
            raise VerificationServiceError(
                "Qualification decision row is malformed.",
                VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
            )
        vacancy_id = str(row["vacancy_id"])
        if vacancy_id in seen:
            raise VerificationServiceError(
                "Qualification decisions contain duplicate identities.",
                VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
            )
        seen.add(vacancy_id)
        rows.append(row)
    counts = manifest.get("counts")
    if not isinstance(counts, dict) or counts.get("input") != len(rows):
        raise VerificationServiceError(
            "Qualification decision accounting is inconsistent.",
            VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
        )
    return qualification_id, manifest, tuple(rows)


def _validate_qualification_context(
    *,
    manifest: dict[str, object],
    pipeline_digest: str,
    profile: TextContext,
    policy: TextContext,
    fact_pack_digest: str | None,
    fact_pack_provenance_digest: str | None,
) -> None:
    if (
        manifest.get("pipeline_snapshot_digest") != pipeline_digest
        or manifest.get("profile_digest") != profile.digest
        or manifest.get("policy_digest") != policy.digest
    ):
        raise VerificationServiceError(
            "Qualification inputs changed after semantic qualification; rerun qualify.",
            VerificationReasonCode.QUALIFICATION_INPUT_DRIFT,
        )
    if manifest.get("jit_limit") != 20:
        raise VerificationServiceError(
            "Accepted production qualification jit_limit must remain 20.",
            VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
        )
    if manifest.get("artifact_scope") == PROCESS_CHUNK_SCOPE and (
        manifest.get("fact_pack_digest") != fact_pack_digest
        or manifest.get("fact_pack_provenance_digest") != fact_pack_provenance_digest
    ):
        raise VerificationServiceError(
            "Structured Fact Pack changed after semantic qualification.",
            VerificationReasonCode.QUALIFICATION_INPUT_DRIFT,
        )


def _select_targets(
    source: CandidateBatchSource,
    rows: Sequence[dict[str, object]],
) -> tuple[tuple[QualificationCandidate, str], ...]:
    by_id = {candidate.vacancy_id: candidate for candidate in source.candidates}
    targets: list[tuple[QualificationCandidate, str]] = []
    for row in rows:
        state = row.get("state")
        if state not in {
            QualificationCandidateState.ACTIONABLE.value,
            QualificationCandidateState.HOLD_VERIFY.value,
        }:
            continue
        vacancy_id = str(row["vacancy_id"])
        candidate = by_id.get(vacancy_id)
        if candidate is None:
            raise VerificationServiceError(
                "Qualification target is absent from the source CandidateBatch.",
                VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
            )
        semantic = row.get("semantic_decision")
        if not isinstance(semantic, dict) or semantic.get("decision") != state:
            raise VerificationServiceError(
                "Qualification target state disagrees with its semantic decision.",
                VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
            )
        targets.append((candidate, str(state)))
    return tuple(targets)


def _reusable_evidence(
    store: Phase10GroundTruthStore,
    *,
    candidate: QualificationCandidate,
    now: datetime,
) -> FullJDEvidence | None:
    evidence = store.latest_evidence(candidate.vacancy_id)
    if evidence is None or evidence.exact_url != candidate.exact_url:
        return None
    retrieved = evidence.retrieved_at.astimezone(UTC)
    if retrieved > now + _FUTURE_TOLERANCE or now - retrieved > EXACT_REUSE_TTL:
        return None
    return evidence


def _build_semantic_request(
    evidence: FullJDEvidence,
    policy: TextContext,
    profile: TextContext,
    *,
    task: str,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "task": task,
        "policy": {"digest": policy.digest, "text": policy.text},
        "profile": {"digest": profile.digest, "text": profile.text},
        "vacancy": {
            "vacancy_id": evidence.vacancy_id,
            "exact_url": evidence.exact_url,
            "title": evidence.title,
            "company_name": evidence.company_name,
            "description": evidence.description,
            "area": evidence.area,
            "work_format": evidence.work_format,
            "published_at": (
                None if evidence.published_at is None else evidence.published_at.isoformat()
            ),
            "updated_at": None if evidence.updated_at is None else evidence.updated_at.isoformat(),
        },
    }


def _default_semantic_verifier(
    evidence: FullJDEvidence,
    policy: TextContext,
    profile: TextContext,
) -> tuple[FullJDSemanticDecision, dict[str, object]]:
    return evaluate_full_jd(
        _build_semantic_request(evidence, policy, profile, task=FULL_VERIFICATION_TASK)
    )


def _default_sourcing_semantic_verifier(
    evidence: FullJDEvidence,
    policy: TextContext,
    profile: TextContext,
) -> tuple[FullJDSemanticDecision, dict[str, object]]:
    return evaluate_full_jd(
        _build_semantic_request(evidence, policy, profile, task=SOURCING_ONLY_TASK)
    )


def _fatal_source_reason(failure: FailureKind) -> VerificationReasonCode | None:
    if failure in {FailureKind.SESSION_EXPIRED, FailureKind.SESSION_INVALID}:
        return VerificationReasonCode.SESSION_UNAVAILABLE
    if failure is FailureKind.SESSION_CHALLENGED:
        return VerificationReasonCode.SESSION_CHALLENGED
    if failure is FailureKind.RATE_LIMITED:
        return VerificationReasonCode.RATE_LIMITED
    if failure is FailureKind.PARSE_DRIFT:
        return VerificationReasonCode.PARSER_FAILURE
    if failure is FailureKind.CIRCUIT_OPEN:
        return VerificationReasonCode.SOURCE_INTEGRITY_UNCERTAIN
    return None


def _terminal_source_row(
    candidate: QualificationCandidate,
    *,
    qualification_state: str,
    evidence: FullJDEvidence,
) -> VerificationDecisionRow:
    return VerificationDecisionRow(
        vacancy_id=candidate.vacancy_id,
        qualification_state=qualification_state,
        state=VerificationCandidateState.SKIP_CLOSED,
        exact_url=evidence.exact_url,
        title=evidence.title,
        company_name=evidence.company_name,
        vacancy_status=evidence.vacancy_status.value,
        verified_at=evidence.retrieved_at.isoformat(),
        evidence_digest=evidence.evidence_digest,
        source_failure=None,
        semantic_failure=None,
    )


def _terminal_observation_row(
    candidate: QualificationCandidate,
    *,
    qualification_state: str,
    observation: ExactTerminalObservation,
) -> VerificationDecisionRow:
    if (
        observation.vacancy_id != candidate.vacancy_id
        or observation.exact_url != candidate.exact_url
        or observation.vacancy_status is not ExactVacancyStatus.ARCHIVED
        or observation.reason_code != _RESTRICTED_TERMINAL_REASON
        or observation.observed_at.tzinfo is None
        or observation.observed_at.utcoffset() is None
    ):
        raise VerificationServiceError(
            "Restricted exact terminal observation failed identity/status validation.",
            VerificationReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
        )
    return VerificationDecisionRow(
        vacancy_id=candidate.vacancy_id,
        qualification_state=qualification_state,
        state=VerificationCandidateState.SKIP_CLOSED,
        exact_url=candidate.exact_url,
        title=candidate.title,
        company_name=candidate.company_name,
        vacancy_status=ExactVacancyStatus.ARCHIVED.value,
        verified_at=observation.observed_at.astimezone(UTC).isoformat(),
        evidence_digest=None,
        source_failure=observation.reason_code,
        semantic_failure=None,
    )


def _derived_state(
    decision: FullJDSemanticDecision, *, sourcing_only: bool = False
) -> VerificationCandidateState:
    if decision.scope is ScopeDecision.SKIP:
        return VerificationCandidateState.SKIP_SCOPE
    if decision.geography is GeographyDecision.SKIP_GEO:
        return VerificationCandidateState.SKIP_GEO
    if decision.eligibility is EligibilityDecision.SKIP:
        return VerificationCandidateState.SKIP_OBJECTIVE_BLOCKER
    if (
        decision.scope is ScopeDecision.HOLD
        or decision.geography is GeographyDecision.HOLD
        or decision.eligibility is EligibilityDecision.HOLD
        or decision.fit is FitDecision.HOLD
    ):
        return VerificationCandidateState.HOLD_VERIFY
    if decision.fit is FitDecision.SKIP:
        return VerificationCandidateState.SKIP_FIT
    if decision.fit in {FitDecision.APPLY, FitDecision.STRETCH}:
        if sourcing_only:
            return VerificationCandidateState.PREPARATION_REQUIRED
        if decision.cv_adaptation is CvAdaptationDecision.NONE:
            return VerificationCandidateState.READY
        return VerificationCandidateState.PREPARATION_REQUIRED
    raise VerificationServiceError(
        "Full-JD semantic decision did not map to an MVP-C state.",
        VerificationReasonCode.SEMANTIC_RESPONSE_INVALID,
    )


def _final_verify_row(row: VerificationDecisionRow, *, now: datetime) -> None:
    if row.state is not VerificationCandidateState.READY:
        return
    decision = row.semantic_decision
    final = row.final_verifier
    if decision is None or final is None or final.verdict is not FinalVerifierVerdict.PASS:
        raise VerificationServiceError(
            "READY row lacks independent final-verifier PASS.",
            VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED,
        )
    if row.vacancy_status != ExactVacancyStatus.LIVE.value or row.verified_at is None:
        raise VerificationServiceError(
            "READY row lacks current exact-live evidence.",
            VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED,
        )
    try:
        verified_at = datetime.fromisoformat(row.verified_at).astimezone(UTC)
    except ValueError as exc:
        raise VerificationServiceError(
            "READY verified_at is invalid.",
            VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED,
        ) from exc
    if verified_at > now + _FUTURE_TOLERANCE or now - verified_at > EXACT_REUSE_TTL:
        raise VerificationServiceError(
            "READY exact-live evidence is outside the 24-hour TTL.",
            VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED,
        )
    if (
        decision.scope is not ScopeDecision.PASS
        or decision.geography is not GeographyDecision.PASS
        or decision.work_from_russia
        not in {WorkFromRussia.CONFIRMED, WorkFromRussia.NOT_APPLICABLE}
        or decision.eligibility is not EligibilityDecision.PASS
        or decision.fit not in {FitDecision.APPLY, FitDecision.STRETCH}
        or decision.cv_adaptation is not CvAdaptationDecision.NONE
        or not decision.cover_letter_draft
    ):
        raise VerificationServiceError(
            "READY row failed final gate verification.",
            VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED,
        )


def _pipeline_handoff_row(
    *,
    candidate: VerificationDecisionRow,
    decision: FullJDSemanticDecision,
    verification_id: str,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "verification_id": verification_id,
        "vacancy_id": candidate.vacancy_id,
        "company_name": candidate.company_name,
        "vacancy_title": candidate.title,
        "exact_url": candidate.exact_url,
        "source": "HH",
        "source_class": "HH",
        "live_status": ExactVacancyStatus.LIVE.value,
        "verified_at": candidate.verified_at,
        "geography_eligibility": GeographyDecision.PASS.value,
        "work_from_russia": decision.work_from_russia.value,
        "scope_eligibility": ScopeDecision.PASS.value,
        "eligibility": EligibilityDecision.PASS.value,
        "fit": decision.fit.value,
        "duplicate_check": "PASS",
        "readiness": "READY",
        "cv_adaptation": decision.cv_adaptation.value,
        "cover_letter_draft": decision.cover_letter_draft,
        "final_verifier": FinalVerifierVerdict.PASS.value,
        "evidence_digest": candidate.evidence_digest,
    }


def _validate_semantic_metadata(
    metadata: dict[str, object], *, sourcing_only: bool = False
) -> None:
    expected_adapter = SOURCING_ONLY_ADAPTER_REF if sourcing_only else VERIFICATION_ADAPTER_REF
    expected_digest = (
        SOURCING_ONLY_CONTRACT_DIGEST if sourcing_only else VERIFICATION_CONTRACT_DIGEST
    )
    if (
        not is_supported_codex_cli_version(metadata.get("runtime_version"))
        or not is_supported_semantic_model(metadata.get("model"))
        or metadata.get("adapter_ref") != expected_adapter
        or metadata.get("contract_digest") != expected_digest
        or metadata.get("reasoning") != "low"
        or metadata.get("tools_used") != 0
        or metadata.get("cost_usd") != "UNKNOWN"
    ):
        raise VerificationServiceError(
            "Full-JD semantic runtime metadata drifted from the reviewed contract.",
            VerificationReasonCode.SEMANTIC_RESPONSE_INVALID,
        )


def _validate_final_metadata(metadata: dict[str, object]) -> None:
    if (
        not is_supported_codex_cli_version(metadata.get("runtime_version"))
        or not is_supported_semantic_model(metadata.get("model"))
        or metadata.get("adapter_ref") != FINAL_ADAPTER_REF
        or metadata.get("contract_digest") != FINAL_CONTRACT_DIGEST
        or metadata.get("reasoning") != "low"
        or metadata.get("tools_used") != 0
        or metadata.get("cost_usd") != "UNKNOWN"
    ):
        raise VerificationServiceError(
            "Final-verifier runtime metadata drifted from the reviewed contract.",
            VerificationReasonCode.FINAL_VERIFIER_FAILED,
        )


def _sum_metric(metadata: Sequence[dict[str, object]], key: str) -> int | str:
    values = [item.get(key) for item in metadata]
    if values and all(type(value) is int and value >= 0 for value in values):
        return sum(value for value in values if isinstance(value, int))
    if not values:
        return 0
    return "UNKNOWN"


def _new_verification_id(now: datetime) -> str:
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%S")
    return f"verify-{stamp}-{secrets.token_hex(4)}"
