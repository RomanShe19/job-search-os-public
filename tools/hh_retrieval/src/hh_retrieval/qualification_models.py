from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping


class DuplicateState(str, Enum):
    CLEAR = "CLEAR"
    EXACT_HISTORY_DUPLICATE = "EXACT_HISTORY_DUPLICATE"
    SAME_ROLE_NEW_ID_HISTORY = "SAME_ROLE_NEW_ID_HISTORY"


class SemanticDecisionKind(str, Enum):
    ACTIONABLE = "ACTIONABLE"
    SKIP_SCOPE = "SKIP_SCOPE"
    HOLD_VERIFY = "HOLD_VERIFY"


class QualificationCandidateState(str, Enum):
    DUPLICATE_HISTORY = "DUPLICATE_HISTORY"
    ACTIONABLE = "ACTIONABLE"
    SKIP_SCOPE = "SKIP_SCOPE"
    HOLD_VERIFY = "HOLD_VERIFY"
    DEFERRED_JIT_LIMIT = "DEFERRED_JIT_LIMIT"


class QualificationState(str, Enum):
    RESULTS_READY = "QUALIFICATION_RESULTS_READY"
    NO_CANDIDATES = "QUALIFICATION_NO_CANDIDATES"
    STOPPED_SAFE = "QUALIFICATION_STOPPED_SAFE"


class QualificationReasonCode(str, Enum):
    NONE = "NONE"
    NO_CANDIDATE_BATCH = "NO_CANDIDATE_BATCH"
    CANDIDATE_BATCH_INVALID = "CANDIDATE_BATCH_INVALID"
    PIPELINE_SNAPSHOT_REQUIRED = "PIPELINE_SNAPSHOT_REQUIRED"
    PIPELINE_SNAPSHOT_INVALID = "PIPELINE_SNAPSHOT_INVALID"
    PIPELINE_SNAPSHOT_STALE = "PIPELINE_SNAPSHOT_STALE"
    PROFILE_CONTEXT_REQUIRED = "PROFILE_CONTEXT_REQUIRED"
    PROFILE_CONTEXT_INVALID = "PROFILE_CONTEXT_INVALID"
    POLICY_CONTEXT_INVALID = "POLICY_CONTEXT_INVALID"
    SEMANTIC_ADAPTER_REQUIRED = "SEMANTIC_ADAPTER_REQUIRED"
    SEMANTIC_ADAPTER_FAILED = "SEMANTIC_ADAPTER_FAILED"
    SEMANTIC_RESPONSE_INVALID = "SEMANTIC_RESPONSE_INVALID"
    QUALIFICATION_BUSY = "QUALIFICATION_BUSY"
    ARTIFACT_INTEGRITY_FAILED = "ARTIFACT_INTEGRITY_FAILED"
    LOCAL_STATE_INVALID = "LOCAL_STATE_INVALID"
    UNEXPECTED_LOCAL_ERROR = "UNEXPECTED_LOCAL_ERROR"


@dataclass(frozen=True, slots=True)
class PipelineHistoryRecord:
    company: str
    vacancy: str
    exact_url: str | None
    readiness: str | None
    stage: str | None
    date_applied: str | None
    opportunity_id: str | None
    batch_id: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "company": self.company,
            "vacancy": self.vacancy,
            "exact_url": self.exact_url,
            "readiness": self.readiness,
            "stage": self.stage,
            "date_applied": self.date_applied,
            "opportunity_id": self.opportunity_id,
            "batch_id": self.batch_id,
        }


@dataclass(frozen=True, slots=True)
class QualificationCandidate:
    vacancy_id: str
    company_name: str
    title: str
    exact_url: str
    area: str
    work_format: str | None
    salary: str | None
    published_at: str | None
    updated_at: str | None
    retrieved_at: str
    disposition: str
    duplicate_state: DuplicateState
    duplicate_context: tuple[str, ...] = ()
    # Optional safe card excerpt. Released MVP-A currently supplies none; never use full JD.
    card_excerpt: str | None = None

    def as_semantic_dict(self) -> dict[str, object]:
        return {
            "vacancy_id": self.vacancy_id,
            "company_name": self.company_name,
            "title": self.title,
            "area": self.area,
            "work_format": self.work_format,
            "salary": self.salary,
            "published_at": self.published_at,
            "updated_at": self.updated_at,
            "card_excerpt": self.card_excerpt,
        }


@dataclass(frozen=True, slots=True)
class SemanticDecision:
    vacancy_id: str
    decision: SemanticDecisionKind
    reason_code: str
    reason: str
    evidence_fields: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "vacancy_id": self.vacancy_id,
            "decision": self.decision.value,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "evidence_fields": list(self.evidence_fields),
        }


@dataclass(frozen=True, slots=True)
class QualificationDecisionRow:
    vacancy_id: str
    duplicate_state: DuplicateState
    state: QualificationCandidateState
    semantic_decision: SemanticDecision | None = None
    duplicate_context: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "vacancy_id": self.vacancy_id,
            "duplicate_state": self.duplicate_state.value,
            "state": self.state.value,
            "semantic_decision": (
                None if self.semantic_decision is None else self.semantic_decision.as_dict()
            ),
            "duplicate_context": list(self.duplicate_context),
        }


@dataclass(frozen=True, slots=True)
class QualificationResult:
    state: QualificationState
    qualification_id: str | None
    source_operation_id: str | None
    source_retrieval_run_id: str | None
    source_candidate_batch_digest: str | None
    counts: Mapping[str, int] = field(default_factory=dict)
    actionable_ids: tuple[str, ...] = ()
    artifact_ref: str | None = None
    output_digest: str | None = None
    pipeline_snapshot_digest: str | None = None
    policy_digest: str | None = None
    profile_digest: str | None = None
    adapter_ref: str | None = None
    model_ref: str | None = None
    reason_code: QualificationReasonCode = QualificationReasonCode.NONE

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "qualification_id": self.qualification_id,
            "source_operation_id": self.source_operation_id,
            "source_retrieval_run_id": self.source_retrieval_run_id,
            "source_candidate_batch_digest": self.source_candidate_batch_digest,
            "counts": dict(self.counts),
            "actionable_ids": list(self.actionable_ids),
            "artifact_ref": self.artifact_ref,
            "output_digest": self.output_digest,
            "pipeline_snapshot_digest": self.pipeline_snapshot_digest,
            "policy_digest": self.policy_digest,
            "profile_digest": self.profile_digest,
            "adapter_ref": self.adapter_ref,
            "model_ref": self.model_ref,
            "reason_code": self.reason_code.value,
        }
