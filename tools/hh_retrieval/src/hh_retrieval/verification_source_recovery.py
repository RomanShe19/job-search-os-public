from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Mapping

from .qualification_inputs import CandidateBatchSource
from .verification_models import (
    FinalVerifierVerdict,
    VerificationCandidateState,
    VerificationDecisionRow,
    VerificationReasonCode,
    VerificationResult,
    VerificationState,
)
from .verification_state import (
    VerificationStateError,
    read_pipeline_bytes,
    read_results_bytes,
    read_verification_manifest,
)


@dataclass(frozen=True, slots=True)
class RecoveryParent:
    verification_id: str
    output_digest: str
    rows: tuple[VerificationDecisionRow, ...]
    result: VerificationResult


def load_recovery_parent(
    *,
    vroot: Path,
    verification_id: str,
    qualification_id: str,
    source: CandidateBatchSource,
    qualification_manifest: Mapping[str, object],
    pipeline_digest: str,
    profile_digest: str,
    policy_digest: str,
    sourcing_only: bool = False,
) -> RecoveryParent:
    try:
        manifest = read_verification_manifest(vroot, verification_id)
        raw = read_results_bytes(vroot, verification_id)
    except VerificationStateError as exc:
        raise ValueError("Recovery parent artifact is missing or invalid.") from exc
    manifest_path = vroot / "runs" / verification_id / "verification.json"
    output_digest = _digest(manifest_path.read_bytes())
    expected = {
        "state": "COMPLETE",
        "source_qualification_id": qualification_id,
        "source_operation_id": source.operation_id,
        "source_retrieval_run_id": source.retrieval_run_id,
        "source_candidate_batch_digest": source.candidate_batch_digest,
        "source_operational_contract_ref": source.operational_contract_ref,
        "pipeline_snapshot_digest": pipeline_digest,
        "profile_digest": profile_digest,
        "policy_digest": policy_digest,
        "qualification_adapter_ref": qualification_manifest.get("adapter_ref"),
        "qualification_model_ref": qualification_manifest.get("model_ref"),
        "qualification_contract_digest": _qualification_contract(qualification_manifest),
    }
    for field, value in expected.items():
        if manifest.get(field) != value:
            raise ValueError(f"Recovery parent source/context mismatch: {field}.")
    _validate_current_verification_identity(manifest, sourcing_only=sourcing_only)
    rows = _decode_rows(raw, sourcing_only=sourcing_only)
    _validate_targets(rows, source)
    counts = manifest.get("counts")
    if not isinstance(counts, dict) or counts.get("targets") != len(rows):
        raise ValueError("Recovery parent result accounting is invalid.")
    if manifest.get("results_digest") != _digest(raw):
        raise ValueError("Recovery parent results digest mismatch.")
    _validate_counts(rows, counts)
    parent_result = _result_from_parent(verification_id, manifest, rows, vroot)
    return RecoveryParent(
        verification_id=verification_id,
        output_digest=output_digest,
        rows=rows,
        result=VerificationResult(
            state=parent_result.state,
            verification_id=parent_result.verification_id,
            source_qualification_id=parent_result.source_qualification_id,
            source_candidate_batch_digest=parent_result.source_candidate_batch_digest,
            counts=parent_result.counts,
            ready_ids=parent_result.ready_ids,
            preparation_required_ids=parent_result.preparation_required_ids,
            hold_ids=parent_result.hold_ids,
            artifact_ref=parent_result.artifact_ref,
            output_digest=output_digest,
            pipeline_packet_ref=parent_result.pipeline_packet_ref,
            pipeline_packet_digest=parent_result.pipeline_packet_digest,
            reason_code=parent_result.reason_code,
        ),
    )


def _qualification_contract(manifest: Mapping[str, object]) -> object:
    runtime = manifest.get("runtime_metadata")
    return runtime.get("contract_digest") if isinstance(runtime, dict) else None


def _validate_targets(rows: tuple[VerificationDecisionRow, ...], source: CandidateBatchSource) -> None:
    # Exact qualification states and target membership are validated by the service against its
    # canonical accepted qualification rows before any fetch or persistence.
    candidates = {candidate.vacancy_id: candidate for candidate in source.candidates}
    if any(row.vacancy_id not in candidates or row.exact_url != candidates[row.vacancy_id].exact_url for row in rows):
        raise ValueError("Recovery parent target URL/identity mismatch.")


def _validate_current_verification_identity(
    manifest: Mapping[str, object], *, sourcing_only: bool = False
) -> None:
    from .preparation_verifier import ADAPTER_REF as FINAL_ADAPTER_REF
    from .preparation_verifier import CONTRACT_DIGEST as FINAL_CONTRACT_DIGEST
    from .verification_codex import (
        ADAPTER_REF,
        CONTRACT_DIGEST,
        MODEL,
        SOURCING_ONLY_ADAPTER_REF,
        SOURCING_ONLY_CONTRACT_DIGEST,
    )

    required = {
        "verification_adapter_ref": SOURCING_ONLY_ADAPTER_REF if sourcing_only else ADAPTER_REF,
        "verification_contract_digest": (
            SOURCING_ONLY_CONTRACT_DIGEST if sourcing_only else CONTRACT_DIGEST
        ),
        "verification_model_ref": MODEL,
        "final_verifier_adapter_ref": None if sourcing_only else FINAL_ADAPTER_REF,
        "final_verifier_contract_digest": None if sourcing_only else FINAL_CONTRACT_DIGEST,
        "exact_reuse_ttl_hours": 24,
    }
    for field, value in required.items():
        if manifest.get(field) != value:
            raise ValueError(f"Recovery parent model/policy identity mismatch: {field}.")


def _decode_rows(
    raw: bytes, *, sourcing_only: bool = False
) -> tuple[VerificationDecisionRow, ...]:
    result: list[VerificationDecisionRow] = []
    seen: set[str] = set()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Recovery parent rows are not valid UTF-8.") from exc
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
            row = _decode_row(payload, sourcing_only=sourcing_only)
        except Exception as exc:
            from .preparation_verifier import FinalVerifierError
            from .verification_codex import VerificationSemanticError

            if not isinstance(exc, (TypeError, ValueError, KeyError, VerificationSemanticError, FinalVerifierError)):
                raise
            raise ValueError("Recovery parent contains a malformed canonical result row.") from exc
        if row.vacancy_id in seen:
            raise ValueError("Recovery parent contains duplicate result identities.")
        seen.add(row.vacancy_id)
        result.append(row)
    return tuple(result)


def _decode_row(
    payload: object, *, sourcing_only: bool = False
) -> VerificationDecisionRow:
    if not isinstance(payload, dict):
        raise ValueError("row must be an object")
    state = VerificationCandidateState(payload["state"])
    semantic_payload = payload.get("semantic_decision")
    semantic = None
    if semantic_payload is not None:
        from .verification_codex import validate_response

        semantic = validate_response(
            semantic_payload,
            expected_id=_str(payload["vacancy_id"]),
            sourcing_only=sourcing_only,
        )
    final_payload = payload.get("final_verifier")
    final = None
    if final_payload is not None:
        if not isinstance(final_payload, dict):
            raise ValueError("final verifier must be an object")
        from .preparation_verifier import validate_response

        final = validate_response(final_payload)
    row = VerificationDecisionRow(
        vacancy_id=_str(payload["vacancy_id"]),
        qualification_state=_str(payload["qualification_state"]),
        state=state,
        exact_url=_str(payload["exact_url"]),
        title=_str(payload["title"]),
        company_name=_str(payload["company_name"]),
        vacancy_status=_str(payload["vacancy_status"]),
        verified_at=_optional_str(payload.get("verified_at")),
        evidence_digest=_optional_str(payload.get("evidence_digest")),
        source_failure=_optional_str(payload.get("source_failure")),
        semantic_failure=_optional_str(payload.get("semantic_failure")),
        semantic_decision=semantic,
        final_verifier=final,
    )
    _validate_row_semantics(row, sourcing_only=sourcing_only)
    return row


def _validate_row_semantics(
    row: VerificationDecisionRow, *, sourcing_only: bool = False
) -> None:
    from .verification_service import _derived_state

    if row.state is VerificationCandidateState.SOURCE_UNRESOLVED:
        from .contracts import FailureKind

        if row.source_failure not in {item.value for item in FailureKind} or row.vacancy_status != "UNRESOLVED" or row.semantic_failure is not None or row.semantic_decision is not None or row.final_verifier is not None or row.verified_at is not None or row.evidence_digest is not None:
            raise ValueError("unresolved row semantic mismatch")
        return
    if row.source_failure is not None:
        raise ValueError("source failure on non-unresolved row")
    if row.semantic_decision is None:
        native_semantic_hold = row.state is VerificationCandidateState.HOLD_VERIFY and row.semantic_failure in {"JD_BUDGET_EXCEEDED", "INPUT_BUDGET_EXCEEDED"}
        if row.state in {VerificationCandidateState.READY, VerificationCandidateState.PREPARATION_REQUIRED, VerificationCandidateState.SKIP_SCOPE, VerificationCandidateState.SKIP_GEO, VerificationCandidateState.SKIP_OBJECTIVE_BLOCKER, VerificationCandidateState.SKIP_FIT} or (row.state is VerificationCandidateState.HOLD_VERIFY and not native_semantic_hold):
            raise ValueError("semantic decision missing")
        if row.semantic_failure is not None and not native_semantic_hold:
            raise ValueError("unexpected semantic failure")
    else:
        derived = _derived_state(row.semantic_decision, sourcing_only=sourcing_only)
        if derived is VerificationCandidateState.READY:
            if row.final_verifier is None:
                raise ValueError("ready semantic row missing final verification")
            expected = VerificationCandidateState.PREPARATION_REQUIRED if row.final_verifier.verdict is FinalVerifierVerdict.FAIL else VerificationCandidateState.READY
            if row.state is not expected:
                raise ValueError("semantic/final state mismatch")
        elif row.state is not derived or row.final_verifier is not None:
            raise ValueError("semantic state mismatch")
    if row.state in {VerificationCandidateState.READY, VerificationCandidateState.PREPARATION_REQUIRED, VerificationCandidateState.HOLD_VERIFY, VerificationCandidateState.SKIP_SCOPE, VerificationCandidateState.SKIP_GEO, VerificationCandidateState.SKIP_OBJECTIVE_BLOCKER, VerificationCandidateState.SKIP_FIT}:
        if row.verified_at is None or row.evidence_digest is None or row.vacancy_status != "LIVE":
            raise ValueError("semantic row evidence mismatch")
        timestamp = datetime.fromisoformat(row.verified_at)
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("naive verification timestamp")
    if row.state is VerificationCandidateState.SKIP_CLOSED and row.vacancy_status not in {"CLOSED", "ARCHIVED"}:
        raise ValueError("closed row status mismatch")


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("expected string")
    return value


def _optional_str(value: object) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError("expected optional string")
    return value


def _validate_counts(rows: tuple[VerificationDecisionRow, ...], counts: Mapping[str, object]) -> None:
    from collections import Counter

    found = Counter(row.state.value for row in rows)
    fields = {
        "ready": VerificationCandidateState.READY,
        "preparation_required": VerificationCandidateState.PREPARATION_REQUIRED,
        "hold_verify": VerificationCandidateState.HOLD_VERIFY,
        "source_unresolved": VerificationCandidateState.SOURCE_UNRESOLVED,
        "skip_closed": VerificationCandidateState.SKIP_CLOSED,
        "skip_geo": VerificationCandidateState.SKIP_GEO,
        "skip_scope": VerificationCandidateState.SKIP_SCOPE,
        "skip_objective_blocker": VerificationCandidateState.SKIP_OBJECTIVE_BLOCKER,
        "skip_fit": VerificationCandidateState.SKIP_FIT,
    }
    if any(counts.get(key) != found.get(state.value, 0) for key, state in fields.items()):
        raise ValueError("Recovery parent state counts do not match canonical result rows.")


def _result_from_parent(verification_id: str, manifest: Mapping[str, object], rows: tuple[VerificationDecisionRow, ...], vroot: Path) -> VerificationResult:
    counts = manifest["counts"]
    if not isinstance(counts, dict):
        raise ValueError("Recovery parent counts are invalid.")
    ready = manifest.get("ready_ids", [])
    preparation = manifest.get("preparation_required_ids", [])
    hold = manifest.get("hold_ids", [])
    if not all(isinstance(value, list) and all(isinstance(item, str) for item in value)
               for value in (ready, preparation, hold)):
        raise ValueError("Recovery parent ID summaries are invalid.")
    expected_ready = [row.vacancy_id for row in rows if row.state is VerificationCandidateState.READY]
    expected_preparation = [row.vacancy_id for row in rows if row.state is VerificationCandidateState.PREPARATION_REQUIRED]
    expected_hold = [row.vacancy_id for row in rows if row.state in {VerificationCandidateState.HOLD_VERIFY, VerificationCandidateState.SOURCE_UNRESOLVED}]
    if (ready, preparation, hold) != (expected_ready, expected_preparation, expected_hold):
        raise ValueError("Recovery parent ID summaries disagree with canonical result rows.")
    pipeline_ref = manifest.get("pipeline_handoff_ref")
    pipeline_digest = manifest.get("pipeline_handoff_digest")
    if pipeline_ref is not None and not isinstance(pipeline_ref, str):
        raise ValueError("Recovery parent handoff reference is invalid.")
    if pipeline_digest is not None and not isinstance(pipeline_digest, str):
        raise ValueError("Recovery parent handoff digest is invalid.")
    ready_rows = [row for row in rows if row.state is VerificationCandidateState.READY]
    if bool(ready_rows) != bool(pipeline_ref) or (ready_rows and not pipeline_digest):
        raise ValueError("Recovery parent handoff does not match READY rows.")
    if manifest.get("pipeline_handoff_count") != len(ready_rows):
        raise ValueError("Recovery parent handoff count mismatch.")
    if ready_rows:
        raw = read_pipeline_bytes(vroot, verification_id)
        try:
            handoff = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Recovery parent handoff is malformed.") from exc
        if len(handoff) != len(ready_rows):
            raise ValueError("Recovery parent handoff row count mismatch.")
        from .verification_service import _pipeline_handoff_row

        expected = [_pipeline_handoff_row(candidate=row, decision=row.semantic_decision, verification_id=verification_id) for row in ready_rows if row.semantic_decision is not None]
        if handoff != expected:
            raise ValueError("Recovery parent handoff content mismatch.")
    elif manifest.get("pipeline_handoff_count") != 0 or pipeline_ref is not None or pipeline_digest is not None:
        raise ValueError("Unexpected handoff for parent without READY rows.")
    return VerificationResult(
        state=VerificationState.RESULTS_READY,
        verification_id=verification_id,
        source_qualification_id=str(manifest["source_qualification_id"]),
        source_candidate_batch_digest=str(manifest["source_candidate_batch_digest"]),
        counts=counts,
        ready_ids=tuple(ready),
        preparation_required_ids=tuple(preparation),
        hold_ids=tuple(hold),
        artifact_ref=f"runs/{verification_id}/verification.json",
        output_digest="",
        pipeline_packet_ref=pipeline_ref,
        pipeline_packet_digest=pipeline_digest,
        reason_code=VerificationReasonCode.NONE,
    )


def _digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()
