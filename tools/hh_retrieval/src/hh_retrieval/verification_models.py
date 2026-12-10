from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping


class ScopeDecision(str, Enum):
    PASS = "PASS"
    SKIP = "SKIP"
    HOLD = "HOLD"


class GeographyDecision(str, Enum):
    PASS = "PASS"
    SKIP_GEO = "SKIP_GEO"
    HOLD = "HOLD"


class WorkFromRussia(str, Enum):
    CONFIRMED = "CONFIRMED"
    NO = "NO"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class EligibilityDecision(str, Enum):
    PASS = "PASS"
    SKIP = "SKIP"
    HOLD = "HOLD"


class FitDecision(str, Enum):
    APPLY = "APPLY"
    STRETCH = "STRETCH"
    SKIP = "SKIP"
    HOLD = "HOLD_VERIFY"


class RequirementAssessment(str, Enum):
    CONFIRMED = "CONFIRMED"
    PARTIAL = "PARTIAL"
    GAP = "GAP"


class CvAdaptationDecision(str, Enum):
    NONE = "NONE"
    LIGHT = "LIGHT"
    SUBSTANTIVE = "SUBSTANTIVE"


class FinalVerifierVerdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"


class VerificationCandidateState(str, Enum):
    READY = "READY"
    PREPARATION_REQUIRED = "PREPARATION_REQUIRED"
    HOLD_VERIFY = "HOLD_VERIFY"
    SKIP_CLOSED = "SKIP_CLOSED"
    SKIP_GEO = "SKIP_GEO"
    SKIP_SCOPE = "SKIP_SCOPE"
    SKIP_OBJECTIVE_BLOCKER = "SKIP_OBJECTIVE_BLOCKER"
    SKIP_FIT = "SKIP_FIT"
    SOURCE_UNRESOLVED = "SOURCE_UNRESOLVED"


class VerificationState(str, Enum):
    RESULTS_READY = "VERIFICATION_RESULTS_READY"
    NO_TARGETS = "VERIFICATION_NO_TARGETS"
    STOPPED_SAFE = "VERIFICATION_STOPPED_SAFE"


class VerificationReasonCode(str, Enum):
    NONE = "NONE"
    QUALIFICATION_REQUIRED = "QUALIFICATION_REQUIRED"
    QUALIFICATION_CONTRACT_STALE = "QUALIFICATION_CONTRACT_STALE"
    QUALIFICATION_INPUT_DRIFT = "QUALIFICATION_INPUT_DRIFT"
    QUALIFICATION_ARTIFACT_INVALID = "QUALIFICATION_ARTIFACT_INVALID"
    PIPELINE_SNAPSHOT_INVALID = "PIPELINE_SNAPSHOT_INVALID"
    PROFILE_CONTEXT_INVALID = "PROFILE_CONTEXT_INVALID"
    POLICY_CONTEXT_INVALID = "POLICY_CONTEXT_INVALID"
    SOURCE_FETCH_FAILED = "SOURCE_FETCH_FAILED"
    SESSION_UNAVAILABLE = "SESSION_UNAVAILABLE"
    SESSION_CHALLENGED = "SESSION_CHALLENGED"
    RATE_LIMITED = "RATE_LIMITED"
    PARSER_FAILURE = "PARSER_FAILURE"
    SOURCE_INTEGRITY_UNCERTAIN = "SOURCE_INTEGRITY_UNCERTAIN"
    SEMANTIC_ADAPTER_FAILED = "SEMANTIC_ADAPTER_FAILED"
    SEMANTIC_RESPONSE_INVALID = "SEMANTIC_RESPONSE_INVALID"
    FINAL_VERIFIER_FAILED = "FINAL_VERIFIER_FAILED"
    VERIFICATION_BUSY = "VERIFICATION_BUSY"
    ARTIFACT_INTEGRITY_FAILED = "ARTIFACT_INTEGRITY_FAILED"
    LOCAL_STATE_INVALID = "LOCAL_STATE_INVALID"
    UNEXPECTED_LOCAL_ERROR = "UNEXPECTED_LOCAL_ERROR"


@dataclass(frozen=True, slots=True)
class RequirementFit:
    requirement: str
    assessment: RequirementAssessment
    jd_evidence: str
    profile_evidence: str

    def as_dict(self) -> dict[str, str]:
        return {
            "requirement": self.requirement,
            "assessment": self.assessment.value,
            "jd_evidence": self.jd_evidence,
            "profile_evidence": self.profile_evidence,
        }


@dataclass(frozen=True, slots=True)
class FullJDSemanticDecision:
    vacancy_id: str
    scope: ScopeDecision
    geography: GeographyDecision
    work_from_russia: WorkFromRussia
    eligibility: EligibilityDecision
    fit: FitDecision
    cv_adaptation: CvAdaptationDecision
    requirements: tuple[RequirementFit, ...]
    reason_code: str
    reason: str
    cover_letter_draft: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "vacancy_id": self.vacancy_id,
            "scope": self.scope.value,
            "geography": self.geography.value,
            "work_from_russia": self.work_from_russia.value,
            "eligibility": self.eligibility.value,
            "fit": self.fit.value,
            "cv_adaptation": self.cv_adaptation.value,
            "requirements": [item.as_dict() for item in self.requirements],
            "reason_code": self.reason_code,
            "reason": self.reason,
            "cover_letter_draft": self.cover_letter_draft,
        }


@dataclass(frozen=True, slots=True)
class FinalVerifierDecision:
    verdict: FinalVerifierVerdict
    reason_code: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {
            "verdict": self.verdict.value,
            "reason_code": self.reason_code,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class VerificationDecisionRow:
    vacancy_id: str
    qualification_state: str
    state: VerificationCandidateState
    exact_url: str
    title: str
    company_name: str
    vacancy_status: str
    verified_at: str | None
    evidence_digest: str | None
    source_failure: str | None
    semantic_failure: str | None
    semantic_decision: FullJDSemanticDecision | None = None
    final_verifier: FinalVerifierDecision | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "vacancy_id": self.vacancy_id,
            "qualification_state": self.qualification_state,
            "state": self.state.value,
            "exact_url": self.exact_url,
            "title": self.title,
            "company_name": self.company_name,
            "vacancy_status": self.vacancy_status,
            "verified_at": self.verified_at,
            "evidence_digest": self.evidence_digest,
            "source_failure": self.source_failure,
            "semantic_failure": self.semantic_failure,
            "semantic_decision": (
                None if self.semantic_decision is None else self.semantic_decision.as_dict()
            ),
            "final_verifier": (
                None if self.final_verifier is None else self.final_verifier.as_dict()
            ),
        }


@dataclass(frozen=True, slots=True)
class VerificationResult:
    state: VerificationState
    verification_id: str | None
    source_qualification_id: str | None
    source_candidate_batch_digest: str | None
    counts: Mapping[str, int] = field(default_factory=dict)
    ready_ids: tuple[str, ...] = ()
    preparation_required_ids: tuple[str, ...] = ()
    hold_ids: tuple[str, ...] = ()
    artifact_ref: str | None = None
    output_digest: str | None = None
    pipeline_packet_ref: str | None = None
    pipeline_packet_digest: str | None = None
    reason_code: VerificationReasonCode = VerificationReasonCode.NONE

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "verification_id": self.verification_id,
            "source_qualification_id": self.source_qualification_id,
            "source_candidate_batch_digest": self.source_candidate_batch_digest,
            "counts": dict(self.counts),
            "ready_ids": list(self.ready_ids),
            "preparation_required_ids": list(self.preparation_required_ids),
            "hold_ids": list(self.hold_ids),
            "artifact_ref": self.artifact_ref,
            "output_digest": self.output_digest,
            "pipeline_packet_ref": self.pipeline_packet_ref,
            "pipeline_packet_digest": self.pipeline_packet_digest,
            "reason_code": self.reason_code.value,
        }
