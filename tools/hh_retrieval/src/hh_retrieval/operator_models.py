from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping


class OperationMode(str, Enum):
    ROUTINE = "ROUTINE"
    FULL_RECOVERY = "FULL_RECOVERY"
    STATUS = "STATUS"


class OperationState(str, Enum):
    BOOTSTRAP_REQUIRED = "BOOTSTRAP_REQUIRED"
    READY = "READY"
    RUNNING = "RUNNING"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
    RECOVERY_RUNNING = "RECOVERY_RUNNING"
    BASELINE_ESTABLISHED = "BASELINE_ESTABLISHED"
    RESULTS_READY = "RESULTS_READY"
    NO_CHANGES = "NO_CHANGES"
    STOPPED_SAFE = "STOPPED_SAFE"


class ReasonCode(str, Enum):
    NONE = "NONE"
    NO_ACTIVE_EPOCH = "NO_ACTIVE_EPOCH"
    CONTRACT_DRIFT = "CONTRACT_DRIFT"
    LOOKBACK_EXCEEDED = "LOOKBACK_EXCEEDED"
    LOCAL_STATE_INVALID = "LOCAL_STATE_INVALID"
    ACTIVE_EPOCH_MISSING = "ACTIVE_EPOCH_MISSING"
    OPERATOR_BUSY = "OPERATOR_BUSY"
    TRANSIENT_HTTP_EXHAUSTED = "TRANSIENT_HTTP_EXHAUSTED"
    SESSION_UNAVAILABLE = "SESSION_UNAVAILABLE"
    SESSION_CHALLENGED = "SESSION_CHALLENGED"
    RATE_LIMITED = "RATE_LIMITED"
    BROWSER_UNAVAILABLE = "BROWSER_UNAVAILABLE"
    SOURCE_INTEGRITY_UNCERTAIN = "SOURCE_INTEGRITY_UNCERTAIN"
    PARSER_FAILURE = "PARSER_FAILURE"
    RETRIEVAL_FAILED_CLOSED = "RETRIEVAL_FAILED_CLOSED"
    CANDIDATE_SET_MISMATCH = "CANDIDATE_SET_MISMATCH"
    ARTIFACT_INTEGRITY_FAILED = "ARTIFACT_INTEGRITY_FAILED"
    UNEXPECTED_LOCAL_ERROR = "UNEXPECTED_LOCAL_ERROR"


@dataclass(frozen=True, slots=True)
class OperationPlan:
    mode: OperationMode
    state: OperationState
    reason: str
    reason_code: ReasonCode
    active_epoch_id: str | None
    lookback_days: int | None
    resume_run_id: str | None
    operational_contract_ref: str

    def as_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "state": self.state.value,
            "reason": self.reason,
            "reason_code": self.reason_code.value,
            "active_epoch_id": self.active_epoch_id,
            "lookback_days": self.lookback_days,
            "resume_run_id": self.resume_run_id,
            "operational_contract_ref": self.operational_contract_ref,
        }


@dataclass(frozen=True, slots=True)
class OperationResult:
    operation_id: str | None
    mode: OperationMode
    state: OperationState
    retrieval_run_id: str | None
    counts: Mapping[str, int] = field(default_factory=dict)
    candidate_batch_ref: str | None = None
    output_digest: str | None = None
    reason_code: ReasonCode = ReasonCode.NONE
    lookback_days: int | None = None
    active_epoch_id: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "operation_id": self.operation_id,
            "mode": self.mode.value,
            "state": self.state.value,
            "retrieval_run_id": self.retrieval_run_id,
            "counts": dict(self.counts),
            "candidate_batch_ref": self.candidate_batch_ref,
            "output_digest": self.output_digest,
            "reason_code": self.reason_code.value,
            "lookback_days": self.lookback_days,
            "active_epoch_id": self.active_epoch_id,
        }


@dataclass(frozen=True, slots=True)
class CandidateBatchItem:
    operator_batch_schema_version: int
    operation_id: str
    retrieval_run_id: str
    operational_contract_ref: str
    disposition: str
    current_fingerprint: str
    previous_fingerprint: str | None
    candidate: Mapping[str, object]

    def as_dict(self) -> dict[str, object]:
        return {
            "operator_batch_schema_version": self.operator_batch_schema_version,
            "operation_id": self.operation_id,
            "retrieval_run_id": self.retrieval_run_id,
            "operational_contract_ref": self.operational_contract_ref,
            "disposition": self.disposition,
            "current_fingerprint": self.current_fingerprint,
            "previous_fingerprint": self.previous_fingerprint,
            "candidate": dict(self.candidate),
        }


@dataclass(frozen=True, slots=True)
class CandidateBatch:
    operation_id: str
    retrieval_run_id: str
    items: tuple[CandidateBatchItem, ...]
    output_digest: str
    artifact_ref: str


@dataclass(frozen=True, slots=True)
class OperationEvent:
    event: str
    operation_id: str | None
    state: OperationState
    detail: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "event": self.event,
            "operation_id": self.operation_id,
            "state": self.state.value,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class EpochManifest:
    schema_version: int
    epoch_id: str
    state: str
    operational_contract_ref: str
    created_at: str
    activated_at: str | None
    baseline_run_id: str | None
    baseline_output_digest: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "epoch_id": self.epoch_id,
            "state": self.state,
            "operational_contract_ref": self.operational_contract_ref,
            "created_at": self.created_at,
            "activated_at": self.activated_at,
            "baseline_run_id": self.baseline_run_id,
            "baseline_output_digest": self.baseline_output_digest,
        }
