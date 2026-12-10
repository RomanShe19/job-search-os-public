from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

_DIGEST_CONTRACT_ID = "rfc8785-jcs-sha256-v1"
_MAX_SAFE_INTEGER = 9_007_199_254_740_991
_GIT_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EVENT_TYPES = {"VALIDATION_PASS", "VALIDATION_FAIL", "STALE_BASE", "CANCELLED"}
_TERMINAL_EPOCH_EVENTS = {"STALE_BASE", "CANCELLED"}
_REQUIRED_WRITE_FLAGS = {"pipeline", "application_log", "source_sweep_log", "employer_site"}
_BASIS_PREIMAGE_FIELDS = (
    "source_registry_blob_sha",
    "basis_document_blob_sha",
    "pilot_verdict_blob_sha",
    "source_id",
    "coverage_target_lineage_id",
    "base_target_authority_generation",
    "base_current_target_ref_or_NONE",
    "base_current_baseline_ref_or_NONE",
    "base_current_baseline_digest_or_NONE",
    "candidate_target",
    "candidate_execution_plan",
    "contracts",
    "handoff",
    "shadow_validation_policy_ref",
    "revalidation_policy_ref",
    "relevant_policy_digests",
    "authority",
    "writes",
)
_PASS_REQUIRED_REFERENCE_FIELDS = (
    "candidate_baseline_ref_or_NONE",
    "candidate_revalidation_ref_or_NONE",
    "candidate_handoff_validation_ref_or_NONE",
    "value_evidence_ref_or_NONE",
    "coverage_reconciliation_ref_or_NONE",
)


class CandidateValidationError(ValueError):
    """Raised when Gate BR candidate evidence violates the offline contract."""


def _require_non_empty_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CandidateValidationError(f"{field} must be a non-empty string")
    return value.strip()


def _require_sha1(value: Any, field: str) -> str:
    text = _require_non_empty_string(value, field)
    if _GIT_SHA1_RE.fullmatch(text) is None:
        raise CandidateValidationError(f"{field} must be a Git SHA-1")
    return text


def _require_sha256(value: Any, field: str) -> str:
    text = _require_non_empty_string(value, field)
    if _SHA256_RE.fullmatch(text) is None:
        raise CandidateValidationError(f"{field} must be a SHA-256 digest")
    return text


def _parse_aware_timestamp(value: Any, field: str) -> datetime:
    text = _require_non_empty_string(value, field)
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise CandidateValidationError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise CandidateValidationError(f"{field} must include an explicit offset or Z")
    return parsed


def _validate_unicode_scalar_string(value: str, field: str) -> None:
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise CandidateValidationError(f"{field} contains a lone Unicode surrogate") from exc


def _validate_jcs_subset(value: Any, field: str = "$") -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        _validate_unicode_scalar_string(value, field)
        return
    if isinstance(value, int):
        if abs(value) > _MAX_SAFE_INTEGER:
            raise CandidateValidationError(
                f"{field} integer exceeds interoperable JSON safe range"
            )
        return
    if isinstance(value, float):
        raise CandidateValidationError(f"{field} floats are forbidden in BR candidate artifacts")
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_jcs_subset(item, f"{field}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CandidateValidationError(f"{field} object keys must be strings")
            _validate_unicode_scalar_string(key, f"{field}.<key>")
            _validate_jcs_subset(item, f"{field}.{key}")
        return
    raise CandidateValidationError(f"{field} contains unsupported JSON value type")


def _utf16_sort_key(value: str) -> bytes:
    return value.encode("utf-16be", errors="strict")


def _order_for_jcs(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _order_for_jcs(value[key])
            for key in sorted(value, key=_utf16_sort_key)
        }
    if isinstance(value, list):
        return [_order_for_jcs(item) for item in value]
    return value


def canonical_jcs_bytes(value: Any) -> bytes:
    """Canonicalize the fail-closed JCS-compatible subset used by BR artifacts."""
    _validate_jcs_subset(value)
    ordered = _order_for_jcs(value)
    text = json.dumps(
        ordered,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    return text.encode("utf-8", errors="strict")


def jcs_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_jcs_bytes(value)).hexdigest()


def validate_jcs_vectors(payload: dict[str, Any]) -> None:
    if payload.get("schema_version") != 1:
        raise CandidateValidationError("JCS vector schema_version must be 1")
    if payload.get("digest_contract_id") != _DIGEST_CONTRACT_ID:
        raise CandidateValidationError("unexpected JCS digest contract")
    vectors = payload.get("vectors")
    if not isinstance(vectors, list) or not vectors:
        raise CandidateValidationError("JCS vectors must be a non-empty list")
    for vector in vectors:
        if not isinstance(vector, dict):
            raise CandidateValidationError("JCS vector must be an object")
        name = _require_non_empty_string(vector.get("name"), "vector.name")
        expected_text = _require_non_empty_string(
            vector.get("canonical_utf8"),
            f"vector[{name}].canonical_utf8",
        )
        expected_digest = _require_sha256(
            vector.get("sha256"),
            f"vector[{name}].sha256",
        )
        actual_bytes = canonical_jcs_bytes(vector.get("value"))
        if actual_bytes != expected_text.encode("utf-8"):
            raise CandidateValidationError(f"JCS canonical bytes drifted for {name}")
        if hashlib.sha256(actual_bytes).hexdigest() != expected_digest:
            raise CandidateValidationError(f"JCS SHA-256 drifted for {name}")


def candidate_basis_preimage(basis: dict[str, Any]) -> dict[str, Any]:
    missing = [field for field in _BASIS_PREIMAGE_FIELDS if field not in basis]
    if missing:
        raise CandidateValidationError(f"candidate basis missing fields: {missing}")
    return {field: basis[field] for field in _BASIS_PREIMAGE_FIELDS}


def derive_candidate_basis_digest(basis: dict[str, Any]) -> str:
    return jcs_sha256(candidate_basis_preimage(basis))


def derive_candidate_target_digest(basis: dict[str, Any]) -> str:
    target = basis.get("candidate_target")
    if not isinstance(target, dict):
        raise CandidateValidationError("candidate_target must be an object")
    return jcs_sha256(target)


def derive_execution_plan_digest(basis: dict[str, Any]) -> str:
    plan = basis.get("candidate_execution_plan")
    if not isinstance(plan, dict):
        raise CandidateValidationError("candidate_execution_plan must be an object")
    return jcs_sha256(plan)


def _validate_zero_write_flags(value: Any) -> None:
    if not isinstance(value, dict):
        raise CandidateValidationError("writes must be an object")
    if set(value) != _REQUIRED_WRITE_FLAGS:
        raise CandidateValidationError("writes must contain exactly the required flags")
    if any(value[field] is not False for field in _REQUIRED_WRITE_FLAGS):
        raise CandidateValidationError("all candidate write flags must be false")


def validate_candidate_basis(basis: dict[str, Any]) -> None:
    if basis.get("schema_version") != 1:
        raise CandidateValidationError("candidate basis schema_version must be 1")
    if basis.get("digest_contract_id") != _DIGEST_CONTRACT_ID:
        raise CandidateValidationError("unexpected candidate digest contract")

    for ref_field in ("source_registry_ref", "basis_document_ref", "pilot_verdict_ref"):
        _require_non_empty_string(basis.get(ref_field), ref_field)
    for blob_field in (
        "source_registry_blob_sha",
        "basis_document_blob_sha",
        "pilot_verdict_blob_sha",
    ):
        _require_sha1(basis.get(blob_field), blob_field)

    source_id = _require_non_empty_string(basis.get("source_id"), "source_id")
    lineage_id = _require_non_empty_string(
        basis.get("coverage_target_lineage_id"),
        "coverage_target_lineage_id",
    )
    _require_non_empty_string(basis.get("candidate_validation_id"), "candidate_validation_id")
    for field in (
        "candidate_target_ref",
        "candidate_execution_plan_ref",
        "shadow_validation_policy_ref",
        "revalidation_policy_ref",
    ):
        _require_non_empty_string(basis.get(field), field)

    base_generation = basis.get("base_target_authority_generation")
    if not isinstance(base_generation, int) or isinstance(base_generation, bool):
        raise CandidateValidationError("base_target_authority_generation must be an integer")
    if base_generation < 0:
        raise CandidateValidationError("base_target_authority_generation cannot be negative")

    baseline_ref = basis.get("base_current_baseline_ref_or_NONE")
    baseline_digest = basis.get("base_current_baseline_digest_or_NONE")
    if (baseline_ref is None) != (baseline_digest is None):
        raise CandidateValidationError("baseline ref/digest nullability must match")
    if baseline_ref is not None:
        _require_non_empty_string(baseline_ref, "base_current_baseline_ref_or_NONE")
        _require_sha256(baseline_digest, "base_current_baseline_digest_or_NONE")

    target = basis.get("candidate_target")
    if not isinstance(target, dict):
        raise CandidateValidationError("candidate_target must be an object")
    if target.get("source_id") != source_id:
        raise CandidateValidationError("candidate_target source_id mismatch")
    if target.get("coverage_target_lineage_id") != lineage_id:
        raise CandidateValidationError("candidate_target lineage mismatch")

    plan = basis.get("candidate_execution_plan")
    if not isinstance(plan, dict):
        raise CandidateValidationError("candidate_execution_plan must be an object")
    if plan.get("method") != "GET":
        raise CandidateValidationError("candidate execution plan must remain GET-only")
    if plan.get("requires_credentials") is not False:
        raise CandidateValidationError("candidate execution plan cannot require credentials")
    if plan.get("requires_session") is not False:
        raise CandidateValidationError("candidate execution plan cannot require a session")

    contracts = basis.get("contracts")
    if not isinstance(contracts, dict) or not contracts:
        raise CandidateValidationError("contracts must be a non-empty object")
    for name, ref in contracts.items():
        _require_non_empty_string(ref, f"contracts.{name}")

    handoff = basis.get("handoff")
    if not isinstance(handoff, dict):
        raise CandidateValidationError("handoff must be an object")
    _require_non_empty_string(
        handoff.get("handoff_consumer_acceptance_ref"),
        "handoff.handoff_consumer_acceptance_ref",
    )
    _require_non_empty_string(
        handoff.get("handoff_fingerprint"),
        "handoff.handoff_fingerprint",
    )
    _require_non_empty_string(handoff.get("packet_schema_ref"), "handoff.packet_schema_ref")
    if handoff.get("explicitly_excluded_observation_count") != 0:
        raise CandidateValidationError("candidate handoff cannot exclude observations")

    policies = basis.get("relevant_policy_digests")
    if not isinstance(policies, list) or not policies:
        raise CandidateValidationError("relevant_policy_digests must be non-empty")
    seen_refs: set[str] = set()
    for policy in policies:
        if not isinstance(policy, dict):
            raise CandidateValidationError("policy digest entry must be an object")
        ref = _require_non_empty_string(policy.get("ref"), "policy.ref")
        if ref in seen_refs:
            raise CandidateValidationError("policy refs must be unique")
        seen_refs.add(ref)
        _require_sha1(policy.get("blob_sha"), f"policy[{ref}].blob_sha")

    authority = basis.get("authority")
    if not isinstance(authority, dict):
        raise CandidateValidationError("authority must be an object")
    if authority.get("authority_mode") != "CANDIDATE_VALIDATION":
        raise CandidateValidationError("authority_mode must be CANDIDATE_VALIDATION")
    if authority.get("coverage_authority") is not False:
        raise CandidateValidationError("candidate basis cannot grant coverage authority")
    if authority.get("target_authority_generation") != base_generation:
        raise CandidateValidationError("candidate authority generation must equal base generation")

    _validate_zero_write_flags(basis.get("writes"))

    expected_basis = _require_sha256(
        basis.get("expected_candidate_basis_digest"),
        "expected_candidate_basis_digest",
    )
    expected_target = _require_sha256(
        basis.get("expected_candidate_target_digest"),
        "expected_candidate_target_digest",
    )
    expected_plan = _require_sha256(
        basis.get("expected_execution_plan_digest"),
        "expected_execution_plan_digest",
    )
    if derive_candidate_basis_digest(basis) != expected_basis:
        raise CandidateValidationError("candidate basis digest drifted")
    if derive_candidate_target_digest(basis) != expected_target:
        raise CandidateValidationError("candidate target digest drifted")
    if derive_execution_plan_digest(basis) != expected_plan:
        raise CandidateValidationError("candidate execution plan digest drifted")


def _git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise CandidateValidationError(f"cannot read committed blob for {relative_path}")
    return result.stdout.strip()


def validate_candidate_basis_repo_bindings(repo_root: Path, basis: dict[str, Any]) -> None:
    bindings = [
        (basis["source_registry_ref"], basis["source_registry_blob_sha"]),
        (basis["basis_document_ref"], basis["basis_document_blob_sha"]),
        (basis["pilot_verdict_ref"], basis["pilot_verdict_blob_sha"]),
    ]
    bindings.extend(
        (policy["ref"], policy["blob_sha"])
        for policy in basis["relevant_policy_digests"]
    )
    for relative_path, expected_blob in bindings:
        observed_blob = _git_blob_sha(repo_root, relative_path)
        if observed_blob != expected_blob:
            raise CandidateValidationError(
                f"repo binding drifted for {relative_path}: "
                f"expected={expected_blob} observed={observed_blob}"
            )


def _self_digest(payload: dict[str, Any], digest_field: str) -> str:
    preimage = {key: value for key, value in payload.items() if key != digest_field}
    return jcs_sha256(preimage)


def _validate_start_self_digest(start: dict[str, Any]) -> None:
    observed = _require_sha256(
        start.get("start_payload_digest"),
        "start.start_payload_digest",
    )
    if _self_digest(start, "start_payload_digest") != observed:
        raise CandidateValidationError("candidate start payload digest mismatch")
    if start.get("coverage_authority") is not False:
        raise CandidateValidationError("candidate start cannot grant coverage authority")
    if start.get("external_write_count") != 0:
        raise CandidateValidationError("candidate start external_write_count must be 0")


def _validate_event_self_digest(event: dict[str, Any]) -> None:
    observed = _require_sha256(event.get("payload_digest"), "event.payload_digest")
    if _self_digest(event, "payload_digest") != observed:
        raise CandidateValidationError("candidate event payload digest mismatch")


def build_candidate_start(basis: dict[str, Any], created_at: str) -> dict[str, Any]:
    validate_candidate_basis(basis)
    _parse_aware_timestamp(created_at, "created_at")
    basis_digest = derive_candidate_basis_digest(basis)
    contracts = basis["contracts"]
    handoff = basis["handoff"]
    start: dict[str, Any] = {
        "candidate_validation_schema_version": 1,
        "candidate_validation_id": basis["candidate_validation_id"],
        "candidate_validation_basis_digest": basis_digest,
        "semantic_key": (
            f"{basis['source_id']}|{basis['coverage_target_lineage_id']}|{basis_digest}"
        ),
        "source_id": basis["source_id"],
        "coverage_target_lineage_id": basis["coverage_target_lineage_id"],
        "candidate_target_ref": basis["candidate_target_ref"],
        "candidate_target_digest": derive_candidate_target_digest(basis),
        "base_target_authority_generation": basis["base_target_authority_generation"],
        "base_current_target_ref_or_NONE": basis["base_current_target_ref_or_NONE"],
        "base_current_baseline_ref_or_NONE": basis["base_current_baseline_ref_or_NONE"],
        "base_current_baseline_digest_or_NONE": basis[
            "base_current_baseline_digest_or_NONE"
        ],
        "candidate_execution_plan_ref": basis["candidate_execution_plan_ref"],
        "candidate_execution_plan_digest": derive_execution_plan_digest(basis),
        "observation_schema_ref": contracts["observation_schema_ref"],
        "identity_contract_ref": contracts["identity_contract_ref"],
        "change_detection_contract_ref": contracts["change_detection_contract_ref"],
        "material_projection_schema_ref": contracts["material_projection_schema_ref"],
        "handoff_consumer_acceptance_ref": handoff["handoff_consumer_acceptance_ref"],
        "handoff_fingerprint": handoff["handoff_fingerprint"],
        "shadow_validation_policy_ref": basis["shadow_validation_policy_ref"],
        "revalidation_policy_ref": basis["revalidation_policy_ref"],
        "relevant_policy_digests": basis["relevant_policy_digests"],
        "authority_mode": "CANDIDATE_VALIDATION",
        "target_authority_generation": basis["base_target_authority_generation"],
        "coverage_authority": False,
        "external_write_count": 0,
        "created_at": created_at,
    }
    start["start_payload_digest"] = _self_digest(start, "start_payload_digest")
    return start


def validate_candidate_start(start: dict[str, Any], basis: dict[str, Any]) -> None:
    created_at = _require_non_empty_string(start.get("created_at"), "created_at")
    expected = build_candidate_start(basis, created_at)
    if start != expected:
        raise CandidateValidationError("candidate start payload differs from immutable basis")
    _validate_start_self_digest(start)


def assert_candidate_start_idempotent(
    existing: dict[str, Any],
    proposed: dict[str, Any],
) -> None:
    _validate_start_self_digest(existing)
    _validate_start_self_digest(proposed)
    existing_id = existing.get("candidate_validation_id")
    proposed_id = proposed.get("candidate_validation_id")
    if existing_id != proposed_id:
        raise CandidateValidationError("candidate start IDs differ")
    existing_digest = _require_sha256(
        existing.get("start_payload_digest"),
        "existing.start_payload_digest",
    )
    proposed_digest = _require_sha256(
        proposed.get("start_payload_digest"),
        "proposed.start_payload_digest",
    )
    if existing_digest != proposed_digest:
        raise CandidateValidationError("same candidate ID has different start digest")
    if canonical_jcs_bytes(existing) != canonical_jcs_bytes(proposed):
        raise CandidateValidationError("same candidate ID has different start payload")


def _validate_event_evidence(event: dict[str, Any]) -> None:
    baseline_ref = event.get("candidate_baseline_ref_or_NONE")
    baseline_digest = event.get("candidate_baseline_digest_or_NONE")
    if (baseline_ref is None) != (baseline_digest is None):
        raise CandidateValidationError("candidate event baseline ref/digest must align")
    if baseline_ref is not None:
        _require_non_empty_string(baseline_ref, "candidate_baseline_ref_or_NONE")
        _require_sha256(baseline_digest, "candidate_baseline_digest_or_NONE")

    shadow_refs = event.get("candidate_shadow_evidence_refs")
    if not isinstance(shadow_refs, list):
        raise CandidateValidationError("candidate_shadow_evidence_refs must be a list")
    for index, ref in enumerate(shadow_refs):
        _require_non_empty_string(ref, f"candidate_shadow_evidence_refs[{index}]")

    if event.get("event_type") == "VALIDATION_PASS":
        for field in _PASS_REQUIRED_REFERENCE_FIELDS:
            value = event.get(field)
            if not isinstance(value, str) or not value.strip():
                raise CandidateValidationError(f"VALIDATION_PASS requires {field}")
        if baseline_digest is None:
            raise CandidateValidationError("VALIDATION_PASS requires candidate baseline digest")
        if not shadow_refs:
            raise CandidateValidationError("VALIDATION_PASS requires shadow evidence")


def build_candidate_event(
    start: dict[str, Any],
    previous_event: dict[str, Any] | None,
    event_type: str,
    created_at: str,
    reason_code: str,
    *,
    candidate_baseline_ref_or_NONE: str | None = None,
    candidate_baseline_digest_or_NONE: str | None = None,
    candidate_revalidation_ref_or_NONE: str | None = None,
    candidate_shadow_evidence_refs: list[str] | None = None,
    candidate_handoff_validation_ref_or_NONE: str | None = None,
    value_evidence_ref_or_NONE: str | None = None,
    coverage_reconciliation_ref_or_NONE: str | None = None,
) -> dict[str, Any]:
    _validate_start_self_digest(start)
    start_created = _parse_aware_timestamp(start.get("created_at"), "start.created_at")
    event_created = _parse_aware_timestamp(created_at, "event.created_at")
    if event_created < start_created:
        raise CandidateValidationError("candidate event precedes candidate start")
    if event_type not in _EVENT_TYPES:
        raise CandidateValidationError("candidate event_type is invalid")
    _require_non_empty_string(reason_code, "reason_code")

    if previous_event is None:
        sequence = 1
        previous_id = None
        previous_digest = None
    else:
        _validate_event_self_digest(previous_event)
        previous_sequence = previous_event.get("candidate_event_sequence")
        if not isinstance(previous_sequence, int) or isinstance(previous_sequence, bool):
            raise CandidateValidationError("previous candidate event sequence is invalid")
        if previous_event.get("event_type") in _TERMINAL_EPOCH_EVENTS:
            raise CandidateValidationError("candidate epoch is terminal and cannot append events")
        sequence = previous_sequence + 1
        previous_id = _require_non_empty_string(
            previous_event.get("candidate_event_id"),
            "previous.candidate_event_id",
        )
        previous_digest = _require_sha256(
            previous_event.get("payload_digest"),
            "previous.payload_digest",
        )

    event: dict[str, Any] = {
        "candidate_event_schema_version": 1,
        "candidate_event_id": f"{start['candidate_validation_id']}-event-{sequence:04d}",
        "candidate_event_sequence": sequence,
        "previous_candidate_event_id_or_NONE": previous_id,
        "expected_previous_candidate_event_digest_or_NONE": previous_digest,
        "candidate_validation_id": start["candidate_validation_id"],
        "event_type": event_type,
        "candidate_baseline_ref_or_NONE": candidate_baseline_ref_or_NONE,
        "candidate_baseline_digest_or_NONE": candidate_baseline_digest_or_NONE,
        "candidate_revalidation_ref_or_NONE": candidate_revalidation_ref_or_NONE,
        "candidate_shadow_evidence_refs": candidate_shadow_evidence_refs or [],
        "candidate_handoff_validation_ref_or_NONE": (
            candidate_handoff_validation_ref_or_NONE
        ),
        "value_evidence_ref_or_NONE": value_evidence_ref_or_NONE,
        "coverage_reconciliation_ref_or_NONE": coverage_reconciliation_ref_or_NONE,
        "reason_code": reason_code,
        "created_at": created_at,
        "coverage_authority": False,
        "target_authority_generation": start["target_authority_generation"],
        "external_write_count": 0,
    }
    event["payload_digest"] = _self_digest(event, "payload_digest")
    validate_candidate_event(start, event, previous_event)
    return event


def validate_candidate_event(
    start: dict[str, Any],
    event: dict[str, Any],
    previous_event: dict[str, Any] | None,
) -> None:
    _validate_start_self_digest(start)
    if event.get("candidate_event_schema_version") != 1:
        raise CandidateValidationError("candidate event schema_version must be 1")
    if event.get("candidate_validation_id") != start.get("candidate_validation_id"):
        raise CandidateValidationError("candidate event validation ID mismatch")
    if event.get("event_type") not in _EVENT_TYPES:
        raise CandidateValidationError("candidate event_type is invalid")
    if event.get("coverage_authority") is not False:
        raise CandidateValidationError("candidate event cannot grant coverage authority")
    if event.get("target_authority_generation") != start.get("target_authority_generation"):
        raise CandidateValidationError("candidate event authority generation mismatch")
    if event.get("external_write_count") != 0:
        raise CandidateValidationError("candidate event external_write_count must be 0")

    start_created = _parse_aware_timestamp(start.get("created_at"), "start.created_at")
    event_created = _parse_aware_timestamp(event.get("created_at"), "event.created_at")
    if event_created < start_created:
        raise CandidateValidationError("candidate event precedes candidate start")

    if previous_event is None:
        expected_sequence = 1
        expected_previous_id = None
        expected_previous_digest = None
    else:
        _validate_event_self_digest(previous_event)
        if previous_event.get("event_type") in _TERMINAL_EPOCH_EVENTS:
            raise CandidateValidationError("candidate epoch is terminal and cannot append events")
        previous_sequence = previous_event.get("candidate_event_sequence")
        if not isinstance(previous_sequence, int) or isinstance(previous_sequence, bool):
            raise CandidateValidationError("previous candidate event sequence is invalid")
        expected_sequence = previous_sequence + 1
        expected_previous_id = previous_event.get("candidate_event_id")
        expected_previous_digest = previous_event.get("payload_digest")

    if event.get("candidate_event_sequence") != expected_sequence:
        raise CandidateValidationError("candidate event sequence is not contiguous")
    expected_event_id = (
        f"{start['candidate_validation_id']}-event-{expected_sequence:04d}"
    )
    if event.get("candidate_event_id") != expected_event_id:
        raise CandidateValidationError("candidate event ID is not deterministic")
    if event.get("previous_candidate_event_id_or_NONE") != expected_previous_id:
        raise CandidateValidationError("candidate event previous ID mismatch")
    if (
        event.get("expected_previous_candidate_event_digest_or_NONE")
        != expected_previous_digest
    ):
        raise CandidateValidationError("candidate event previous digest mismatch")

    _require_non_empty_string(event.get("reason_code"), "reason_code")
    _validate_event_evidence(event)
    _validate_event_self_digest(event)


def assert_candidate_event_idempotent(
    existing: dict[str, Any],
    proposed: dict[str, Any],
) -> None:
    _validate_event_self_digest(existing)
    _validate_event_self_digest(proposed)
    if existing.get("candidate_event_id") != proposed.get("candidate_event_id"):
        raise CandidateValidationError("candidate event IDs differ")
    existing_digest = _require_sha256(
        existing.get("payload_digest"),
        "existing.payload_digest",
    )
    proposed_digest = _require_sha256(
        proposed.get("payload_digest"),
        "proposed.payload_digest",
    )
    if existing_digest != proposed_digest:
        raise CandidateValidationError("same candidate event ID has different digest")
    if canonical_jcs_bytes(existing) != canonical_jcs_bytes(proposed):
        raise CandidateValidationError("same candidate event ID has different payload")


def replay_candidate_status(
    start: dict[str, Any],
    events: list[dict[str, Any]],
) -> str:
    _validate_start_self_digest(start)
    previous: dict[str, Any] | None = None
    for event in events:
        validate_candidate_event(start, event, previous)
        previous = event
    if previous is None:
        return "UNVALIDATED"
    mapping = {
        "VALIDATION_PASS": "CANDIDATE_VALIDATED_NO_AUTHORITY",
        "VALIDATION_FAIL": "VALIDATION_FAILED",
        "STALE_BASE": "STALE_BASE",
        "CANCELLED": "CANCELLED",
    }
    return mapping[str(previous["event_type"])]


def _load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise CandidateValidationError(f"{path} must contain a JSON object")
    return data


def verify_offline_foundation(
    repo_root: Path,
    basis_path: Path,
    vectors_path: Path,
) -> dict[str, Any]:
    basis = _load_json(basis_path)
    vectors = _load_json(vectors_path)
    validate_jcs_vectors(vectors)
    validate_candidate_basis(basis)
    validate_candidate_basis_repo_bindings(repo_root, basis)
    start = build_candidate_start(basis, "2026-09-18T00:00:00Z")
    validate_candidate_start(start, basis)
    state = replay_candidate_status(start, [])
    if state != "UNVALIDATED":
        raise CandidateValidationError("new candidate epoch must start UNVALIDATED")
    return {
        "state": "PASS_OFFLINE_CANDIDATE_FOUNDATION",
        "candidate_status": state,
        "candidate_validation_id": start["candidate_validation_id"],
        "candidate_validation_basis_digest": start["candidate_validation_basis_digest"],
        "candidate_start_digest": start["start_payload_digest"],
        "source_id": start["source_id"],
        "coverage_target_lineage_id": start["coverage_target_lineage_id"],
        "target_authority_generation": start["target_authority_generation"],
        "coverage_authority": start["coverage_authority"],
        "external_write_count": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--jcs-vectors", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = verify_offline_foundation(
            args.repo_root.resolve(),
            args.basis.resolve(),
            args.jcs_vectors.resolve(),
        )
    except CandidateValidationError as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
