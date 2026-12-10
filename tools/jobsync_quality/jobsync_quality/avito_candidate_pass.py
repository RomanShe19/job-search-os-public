from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.br_candidate import (
    CandidateValidationError,
    assert_candidate_event_idempotent,
    build_candidate_event,
    canonical_jcs_bytes,
    derive_candidate_basis_digest,
    jcs_sha256,
    replay_candidate_status,
    validate_candidate_event,
    validate_candidate_start,
)
from jobsync_quality.br_handoff import CandidateHandoffError, validate_contract
from jobsync_quality.br_handoff_v3 import validate_basis_for_handoff_v3

_V3_ID = "cv-avito-public-career-catalog-20260918-v3"
_SHADOW_POLICY_ID = "avito-candidate-shadow-policy-v1"
_REVALIDATION_POLICY_ID = "avito-candidate-revalidation-policy-v1"
_REASON_CODE = "CURRENT_BASIS_GATE_BR_CANDIDATE_PREREQUISITES_PASS"


class AvitoCandidatePassError(RuntimeError):
    """Raised when Avito candidate VALIDATION_PASS prerequisites are not current."""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AvitoCandidatePassError(f"cannot load JSON: {path}") from exc
    if not isinstance(value, dict):
        raise AvitoCandidatePassError(f"expected JSON object: {path}")
    return value


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise AvitoCandidatePassError(f"cannot hash file: {path}") from exc


def _git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AvitoCandidatePassError(f"cannot read committed blob for {relative_path}")
    return result.stdout.strip()


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise AvitoCandidatePassError(f"{field} must be a non-empty timestamp")
    text = value.strip()
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise AvitoCandidatePassError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AvitoCandidatePassError(f"{field} must be timezone-aware")
    return parsed.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _validate_self_digest(payload: dict[str, Any], field: str = "payload_digest") -> None:
    observed = payload.get(field)
    if not isinstance(observed, str) or len(observed) != 64:
        raise AvitoCandidatePassError(f"{field} must be a SHA-256 digest")
    preimage = {key: value for key, value in payload.items() if key != field}
    if jcs_sha256(preimage) != observed:
        raise AvitoCandidatePassError(f"{field} mismatch")


def validate_validation_anchor(
    repo_root: Path,
    basis: dict[str, Any],
    contract: dict[str, Any],
    anchor: dict[str, Any],
) -> None:
    validate_basis_for_handoff_v3(repo_root, basis, contract)
    validate_contract(contract)
    if anchor.get("schema_version") != 1:
        raise AvitoCandidatePassError("validation-pass anchor schema_version must be 1")
    if anchor.get("candidate_validation_id") != _V3_ID:
        raise AvitoCandidatePassError("validation-pass anchor candidate ID mismatch")
    if basis.get("candidate_validation_id") != _V3_ID:
        raise AvitoCandidatePassError("candidate basis is not v3")
    basis_digest = derive_candidate_basis_digest(basis)
    if anchor.get("candidate_validation_basis_digest") != basis_digest:
        raise AvitoCandidatePassError("validation-pass anchor basis digest mismatch")

    blob_fields = (
        ("candidate_basis_ref", "candidate_basis_blob_sha"),
        ("handoff_contract_ref", "handoff_contract_blob_sha"),
        ("handoff_acceptance_ref", "handoff_acceptance_blob_sha"),
        ("shadow_window_1_acceptance_ref", "shadow_window_1_acceptance_blob_sha"),
        ("shadow_window_2_acceptance_ref", "shadow_window_2_acceptance_blob_sha"),
        ("value_evidence_ref", "value_evidence_blob_sha"),
    )
    for ref_field, sha_field in blob_fields:
        relative_path = anchor.get(ref_field)
        expected_blob = anchor.get(sha_field)
        if not isinstance(relative_path, str) or not relative_path:
            raise AvitoCandidatePassError(f"{ref_field} must be a non-empty path")
        if not isinstance(expected_blob, str) or len(expected_blob) != 40:
            raise AvitoCandidatePassError(f"{sha_field} must be a Git blob SHA")
        if _git_blob_sha(repo_root, relative_path) != expected_blob:
            raise AvitoCandidatePassError(f"repo binding drifted for {relative_path}")

    if anchor.get("candidate_basis_ref") != (
        "tools/jobsync_quality/fixtures/avito_br_candidate_basis_v3.json"
    ):
        raise AvitoCandidatePassError("candidate basis ref drifted")
    if anchor.get("handoff_contract_ref") != (
        "tools/jobsync_quality/fixtures/avito_candidate_handoff_contract.json"
    ):
        raise AvitoCandidatePassError("handoff contract ref drifted")
    if anchor.get("value_evidence_ref") != basis.get("pilot_verdict_ref"):
        raise AvitoCandidatePassError("value evidence is not the basis-pinned pilot verdict")
    if anchor.get("value_evidence_blob_sha") != basis.get("pilot_verdict_blob_sha"):
        raise AvitoCandidatePassError("value evidence blob is not basis-pinned")

    value_text = (repo_root / str(anchor["value_evidence_ref"])).read_text(encoding="utf-8")
    if "PILOT_PASS_CANDIDATE_FOR_PRODUCTION" not in value_text:
        raise AvitoCandidatePassError("value evidence does not contain the accepted pilot verdict")
    if "required_full_user_source_sweep_count_per_pilot = 0" not in value_text:
        raise AvitoCandidatePassError(
            "value evidence does not contain the accepted zero-touch value"
        )

    if anchor.get("required_shadow_window_count") != 2:
        raise AvitoCandidatePassError("candidate pass requires exactly two accepted shadow windows")
    if anchor.get("minimum_start_separation_seconds") != 1800:
        raise AvitoCandidatePassError("candidate pass shadow separation must remain 1800 seconds")
    if anchor.get("expected_target_authority_generation") != 0:
        raise AvitoCandidatePassError("candidate pass anchor generation must remain 0")
    if anchor.get("expected_coverage_authority") is not False:
        raise AvitoCandidatePassError("candidate pass anchor cannot grant coverage authority")
    if anchor.get("expected_external_write_count") != 0:
        raise AvitoCandidatePassError("candidate pass anchor external writes must remain zero")


def validate_shadow_pair(
    first: dict[str, Any],
    second: dict[str, Any],
    anchor: dict[str, Any],
) -> None:
    expected_ids = (anchor["shadow_window_1_id"], anchor["shadow_window_2_id"])
    windows = zip((first, second), expected_ids, strict=True)
    for index, (window, expected_id) in enumerate(windows, 1):
        if window.get("state") != "SHADOW_WINDOW_PASS":
            raise AvitoCandidatePassError(f"shadow window {index} is not SHADOW_WINDOW_PASS")
        if window.get("counted") is not True:
            raise AvitoCandidatePassError(f"shadow window {index} is not counted")
        if window.get("shadow_window_id") != expected_id:
            raise AvitoCandidatePassError(f"shadow window {index} ID mismatch")
        if window.get("shadow_policy_id") != _SHADOW_POLICY_ID:
            raise AvitoCandidatePassError(f"shadow window {index} policy mismatch")
        if window.get("candidate_validation_id") != _V3_ID:
            raise AvitoCandidatePassError(f"shadow window {index} candidate ID mismatch")
        if window.get("candidate_validation_basis_digest") != anchor[
            "candidate_validation_basis_digest"
        ]:
            raise AvitoCandidatePassError(f"shadow window {index} basis digest mismatch")
        if window.get("required_shadow_window_count") != anchor["required_shadow_window_count"]:
            raise AvitoCandidatePassError(f"shadow window {index} required count mismatch")
        if window.get("handoff_manifest_digest") != anchor["handoff_manifest_digest"]:
            raise AvitoCandidatePassError(f"shadow window {index} handoff digest drifted")
        if window.get("candidate_baseline_digest") != anchor["candidate_baseline_digest"]:
            raise AvitoCandidatePassError(f"shadow window {index} baseline digest drifted")
        if window.get("added_identity_count") != 0:
            raise AvitoCandidatePassError(f"shadow window {index} has added identities")
        if window.get("missing_identity_count") != 0:
            raise AvitoCandidatePassError(f"shadow window {index} has missing identities")
        if window.get("material_changed_identity_count") != 0:
            raise AvitoCandidatePassError(f"shadow window {index} has material changes")
        if window.get("baseline_rebase_required") is not False:
            raise AvitoCandidatePassError(f"shadow window {index} requires baseline rebase")
        if window.get("no_downstream_mutation") is not True:
            raise AvitoCandidatePassError(f"shadow window {index} downstream mutation flag drifted")
        if window.get("target_authority_generation") != 0:
            raise AvitoCandidatePassError(f"shadow window {index} generation drifted")
        if window.get("coverage_authority") is not False:
            raise AvitoCandidatePassError(f"shadow window {index} granted coverage authority")
        if window.get("external_write_count") != 0:
            raise AvitoCandidatePassError(f"shadow window {index} external writes are non-zero")

    if first.get("successful_shadow_window_count") != 1:
        raise AvitoCandidatePassError("shadow window 1 count must be exactly 1")
    if first.get("candidate_status") != "UNVALIDATED_SHADOW_PENDING":
        raise AvitoCandidatePassError("shadow window 1 candidate status drifted")
    if second.get("successful_shadow_window_count") != 2:
        raise AvitoCandidatePassError("shadow window 2 count must be exactly 2")
    if second.get("candidate_status") != "SHADOW_COMPLETE_REVALIDATION_FRESH":
        raise AvitoCandidatePassError("shadow window 2 candidate status is not complete/fresh")

    first_started = _parse_timestamp(first.get("window_started_at"), "window1.window_started_at")
    second_started = _parse_timestamp(second.get("window_started_at"), "window2.window_started_at")
    separation_seconds = int((second_started - first_started).total_seconds())
    if separation_seconds < anchor["minimum_start_separation_seconds"]:
        raise AvitoCandidatePassError("counted shadow windows violate start-time separation")
    if second.get("separation_from_previous_counted_window_seconds") != separation_seconds:
        raise AvitoCandidatePassError("shadow window 2 separation readback mismatch")


def validate_revalidation(
    revalidation: dict[str, Any],
    second_window: dict[str, Any],
    anchor: dict[str, Any],
    contract: dict[str, Any],
    now: datetime,
) -> tuple[datetime, datetime]:
    _validate_self_digest(revalidation)
    if revalidation.get("state") != "REVALIDATION_PASS":
        raise AvitoCandidatePassError("latest revalidation is not REVALIDATION_PASS")
    if revalidation.get("policy_id") != _REVALIDATION_POLICY_ID:
        raise AvitoCandidatePassError("latest revalidation policy mismatch")
    if revalidation.get("candidate_validation_id") != _V3_ID:
        raise AvitoCandidatePassError("latest revalidation candidate ID mismatch")
    if revalidation.get("candidate_validation_basis_digest") != anchor[
        "candidate_validation_basis_digest"
    ]:
        raise AvitoCandidatePassError("latest revalidation basis digest mismatch")
    if revalidation.get("reconciliation_id") != anchor["latest_coverage_reconciliation_id"]:
        raise AvitoCandidatePassError("latest revalidation reconciliation ID mismatch")
    if revalidation.get("payload_digest") != anchor["latest_revalidation_digest"]:
        raise AvitoCandidatePassError("latest revalidation digest mismatch")
    if second_window.get("latest_revalidation_digest") != revalidation.get("payload_digest"):
        raise AvitoCandidatePassError("shadow window latest revalidation digest mismatch")
    if revalidation.get("missing_count") != 0 or revalidation.get("extra_count") != 0:
        raise AvitoCandidatePassError("latest revalidation is not exact")
    if revalidation.get("external_write_count") != 0:
        raise AvitoCandidatePassError("latest revalidation external writes are non-zero")

    policy = contract.get("revalidation_policy")
    if not isinstance(policy, dict):
        raise AvitoCandidatePassError("revalidation policy missing")
    if revalidation.get("max_successful_sweeps_after_anchor") != policy.get(
        "max_successful_sweeps_after_anchor"
    ):
        raise AvitoCandidatePassError("revalidation sweep limit drifted")
    sweeps_after = revalidation.get("successful_source_local_sweeps_after_anchor")
    if not isinstance(sweeps_after, int) or isinstance(sweeps_after, bool):
        raise AvitoCandidatePassError("revalidation sweep count is invalid")
    if sweeps_after < 0 or sweeps_after > int(policy["max_successful_sweeps_after_anchor"]):
        raise AvitoCandidatePassError("revalidation sweep limit exceeded")

    revalidated_at = _parse_timestamp(revalidation.get("revalidated_at"), "revalidated_at")
    expires_at = _parse_timestamp(revalidation.get("expires_at"), "expires_at")
    if expires_at <= revalidated_at:
        raise AvitoCandidatePassError("revalidation expiry is not after revalidation time")
    if now.tzinfo is None or now.utcoffset() is None:
        raise AvitoCandidatePassError("current time must be timezone-aware")
    current = now.astimezone(UTC)
    if current < revalidated_at:
        raise AvitoCandidatePassError("current time precedes latest revalidation")
    if current >= expires_at:
        raise AvitoCandidatePassError("latest revalidation has expired")
    return revalidated_at, expires_at


def validate_coverage_reconciliation(
    reconciliation: dict[str, Any],
    second_window: dict[str, Any],
    anchor: dict[str, Any],
) -> None:
    if reconciliation.get("state") != "RECONCILED_EXACT":
        raise AvitoCandidatePassError("latest coverage reconciliation is not exact")
    expected = {
        "pilot_run_id": anchor["latest_pilot_run_id"],
        "reconciliation_id": anchor["latest_coverage_reconciliation_id"],
        "candidate_packet_sha256": second_window["candidate_packet_sha256"],
        "exact_url_count": second_window["exact_identity_count"],
        "exact_id_count": second_window["exact_identity_count"],
        "missing_count": 0,
        "extra_count": 0,
        "external_write_count": 0,
    }
    for field, value in expected.items():
        if reconciliation.get(field) != value:
            raise AvitoCandidatePassError(f"coverage reconciliation {field} mismatch")


def validate_empty_blocker_namespace(root: Path, relative_namespace: str) -> dict[str, Any]:
    namespace = root / relative_namespace
    if namespace.exists():
        if not namespace.is_dir():
            raise AvitoCandidatePassError(f"blocker namespace is not a directory: {namespace}")
        entries = list(namespace.iterdir())
        if entries:
            raise AvitoCandidatePassError(
                f"blocker namespace is not empty and requires blocker replay: {relative_namespace}"
            )
    return {
        "namespace": relative_namespace,
        "head_event_id_or_NONE": None,
        "head_sequence": 0,
        "active_blocker_count": 0,
        "proof_mode": "VERIFIED_EMPTY_EVENT_NAMESPACE",
    }


def _count_successful_sweeps_after(pilot_runtime_root: Path, after: datetime) -> int:
    if not pilot_runtime_root.exists():
        return 0
    count = 0
    for run_dir in pilot_runtime_root.iterdir():
        if not run_dir.is_dir() or not run_dir.name.startswith("AVITO-"):
            continue
        terminal_path = run_dir / "terminal_receipt.json"
        if not terminal_path.is_file():
            continue
        terminal = _load_json(terminal_path)
        if terminal.get("terminal_state") != "COMPLETED_BOUNDED":
            continue
        ended_at = _parse_timestamp(terminal.get("ended_at"), f"{run_dir.name}.ended_at")
        if ended_at > after:
            count += 1
    return count


def _relative_runtime_ref(repo_root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError as exc:
        raise AvitoCandidatePassError(f"runtime artifact is outside repo root: {path}") from exc


def _safe_epoch_ref(epoch_dir: Path, relative_ref: str) -> Path:
    candidate = (epoch_dir / relative_ref).resolve()
    if not candidate.is_relative_to(epoch_dir.resolve()):
        raise AvitoCandidatePassError("runtime evidence ref escapes candidate epoch directory")
    return candidate


def _load_seed(
    epoch_dir: Path,
    basis: dict[str, Any],
    anchor: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], Path, Path]:
    seed_dir = epoch_dir / "handoff_baseline_seed"
    start_path = seed_dir / "candidate_start.json"
    baseline_path = seed_dir / "candidate_baseline.json"
    handoff_receipt_path = seed_dir / "handoff_validation_receipt.json"
    for path in (start_path, baseline_path, handoff_receipt_path):
        if not path.is_file():
            raise AvitoCandidatePassError(f"required v3 seed artifact missing: {path}")

    start = _load_json(start_path)
    baseline = _load_json(baseline_path)
    handoff_receipt = _load_json(handoff_receipt_path)
    validate_candidate_start(start, basis)
    if start.get("start_payload_digest") != anchor["candidate_start_digest"]:
        raise AvitoCandidatePassError("candidate start digest drifted")
    if jcs_sha256(baseline) != anchor["candidate_baseline_digest"]:
        raise AvitoCandidatePassError("candidate baseline digest drifted")
    _validate_self_digest(handoff_receipt)
    required_handoff = {
        "state": "PASS_NON_MUTATING_HANDOFF_BASELINE_SEED",
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": anchor["candidate_validation_basis_digest"],
        "candidate_start_digest": anchor["candidate_start_digest"],
        "candidate_baseline_digest": anchor["candidate_baseline_digest"],
        "handoff_manifest_digest": anchor["handoff_manifest_digest"],
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
    }
    for field, value in required_handoff.items():
        if handoff_receipt.get(field) != value:
            raise AvitoCandidatePassError(f"handoff validation receipt {field} drifted")
    return start, baseline, baseline_path, handoff_receipt_path


def _materialize_exact(path: Path, payload: dict[str, Any]) -> None:
    if path.exists():
        existing = _load_json(path)
        if canonical_jcs_bytes(existing) != canonical_jcs_bytes(payload):
            raise AvitoCandidatePassError(f"existing candidate artifact drifted: {path}")
        return
    _write_json_exclusive(path, payload)


def evaluate_and_materialize(
    repo_root: Path,
    basis_path: Path,
    contract_path: Path,
    anchor_path: Path,
    pilot_runtime_root: Path,
    br_runtime_root: Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    basis = _load_json(basis_path)
    contract = _load_json(contract_path)
    anchor = _load_json(anchor_path)
    validate_validation_anchor(repo_root, basis, contract, anchor)

    epoch_dir = br_runtime_root / _V3_ID
    start, _baseline, baseline_path, handoff_receipt_path = _load_seed(
        epoch_dir,
        basis,
        anchor,
    )

    window1_path = epoch_dir / "shadow_windows" / f"{anchor['shadow_window_1_id']}.json"
    window2_path = epoch_dir / "shadow_windows" / f"{anchor['shadow_window_2_id']}.json"
    for path, digest in (
        (window1_path, anchor["shadow_window_1_receipt_sha256"]),
        (window2_path, anchor["shadow_window_2_receipt_sha256"]),
    ):
        if not path.is_file():
            raise AvitoCandidatePassError(f"accepted shadow receipt missing: {path}")
        if _sha256(path) != digest:
            raise AvitoCandidatePassError(f"accepted shadow receipt file digest drifted: {path}")
    first = _load_json(window1_path)
    second = _load_json(window2_path)
    _validate_self_digest(first)
    _validate_self_digest(second)
    validate_shadow_pair(first, second, anchor)

    revalidation_ref = second.get("latest_revalidation_ref")
    if not isinstance(revalidation_ref, str) or not revalidation_ref:
        raise AvitoCandidatePassError("shadow window 2 latest revalidation ref missing")
    revalidation_path = _safe_epoch_ref(epoch_dir, revalidation_ref)
    if not revalidation_path.is_file():
        raise AvitoCandidatePassError("latest revalidation receipt is missing")
    if _sha256(revalidation_path) != anchor["latest_revalidation_receipt_sha256"]:
        raise AvitoCandidatePassError("latest revalidation receipt file digest drifted")
    revalidation = _load_json(revalidation_path)
    current = now or datetime.now(UTC)
    revalidated_at, expires_at = validate_revalidation(
        revalidation,
        second,
        anchor,
        contract,
        current,
    )

    reconciliation_path = (
        pilot_runtime_root
        / str(anchor["latest_pilot_run_id"])
        / f"{anchor['latest_coverage_reconciliation_id']}.json"
    )
    if not reconciliation_path.is_file():
        raise AvitoCandidatePassError("latest coverage reconciliation receipt is missing")
    if _sha256(reconciliation_path) != anchor[
        "latest_coverage_reconciliation_receipt_sha256"
    ]:
        raise AvitoCandidatePassError("coverage reconciliation receipt file digest drifted")
    reconciliation = _load_json(reconciliation_path)
    validate_coverage_reconciliation(reconciliation, second, anchor)

    sweeps_after = _count_successful_sweeps_after(pilot_runtime_root, revalidated_at)
    max_sweeps = int(contract["revalidation_policy"]["max_successful_sweeps_after_anchor"])
    if sweeps_after > max_sweeps:
        raise AvitoCandidatePassError(
            f"revalidation sweep limit exceeded after anchor: {sweeps_after}>{max_sweeps}"
        )

    source_global = validate_empty_blocker_namespace(
        br_runtime_root,
        str(anchor["source_global_blocker_namespace"]),
    )
    lineage = validate_empty_blocker_namespace(
        br_runtime_root,
        str(anchor["lineage_blocker_namespace"]),
    )

    output_dir = epoch_dir / "candidate_validation_pass"
    evidence_path = output_dir / "candidate_validation_pass_evidence.json"
    event_dir = epoch_dir / "candidate_events"
    event_path = event_dir / f"{_V3_ID}-event-0001.json"

    if evidence_path.exists():
        evaluated_at = _parse_timestamp(
            _load_json(evidence_path).get("evaluated_at"),
            "existing evidence evaluated_at",
        )
    elif event_path.exists():
        evaluated_at = _parse_timestamp(
            _load_json(event_path).get("created_at"),
            "existing event created_at",
        )
    else:
        evaluated_at = current.astimezone(UTC)
    if evaluated_at < revalidated_at or evaluated_at >= expires_at:
        raise AvitoCandidatePassError(
            "candidate pass evaluation time is outside revalidation freshness"
        )

    baseline_ref = _relative_runtime_ref(repo_root, baseline_path)
    handoff_ref = _relative_runtime_ref(repo_root, handoff_receipt_path)
    shadow_refs = [
        _relative_runtime_ref(repo_root, window1_path),
        _relative_runtime_ref(repo_root, window2_path),
    ]
    revalidation_runtime_ref = _relative_runtime_ref(repo_root, revalidation_path)
    reconciliation_ref = _relative_runtime_ref(repo_root, reconciliation_path)

    evidence: dict[str, Any] = {
        "schema_version": 1,
        "state": "PASS_CANDIDATE_VALIDATION_PREREQUISITES",
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": anchor["candidate_validation_basis_digest"],
        "candidate_start_digest": anchor["candidate_start_digest"],
        "candidate_baseline_ref": baseline_ref,
        "candidate_baseline_digest": anchor["candidate_baseline_digest"],
        "candidate_handoff_validation_ref": handoff_ref,
        "handoff_manifest_digest": anchor["handoff_manifest_digest"],
        "candidate_shadow_evidence_refs": shadow_refs,
        "successful_shadow_window_count": 2,
        "required_shadow_window_count": 2,
        "candidate_revalidation_ref": revalidation_runtime_ref,
        "candidate_revalidation_digest": anchor["latest_revalidation_digest"],
        "candidate_revalidation_expires_at": _iso(expires_at),
        "successful_source_local_sweeps_after_revalidation": sweeps_after,
        "max_successful_sweeps_after_revalidation": max_sweeps,
        "value_evidence_ref": anchor["value_evidence_ref"],
        "coverage_reconciliation_ref": reconciliation_ref,
        "coverage_reconciliation_id": anchor["latest_coverage_reconciliation_id"],
        "coverage_missing_count": 0,
        "coverage_extra_count": 0,
        "source_global_blocker_head": source_global,
        "lineage_blocker_head": lineage,
        "baseline_rebase_required": False,
        "no_downstream_mutation": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
        "evaluated_at": _iso(evaluated_at),
    }
    evidence["payload_digest"] = jcs_sha256(evidence)
    _materialize_exact(evidence_path, evidence)

    event = build_candidate_event(
        start,
        None,
        "VALIDATION_PASS",
        _iso(evaluated_at),
        _REASON_CODE,
        candidate_baseline_ref_or_NONE=baseline_ref,
        candidate_baseline_digest_or_NONE=anchor["candidate_baseline_digest"],
        candidate_revalidation_ref_or_NONE=revalidation_runtime_ref,
        candidate_shadow_evidence_refs=shadow_refs,
        candidate_handoff_validation_ref_or_NONE=handoff_ref,
        value_evidence_ref_or_NONE=str(anchor["value_evidence_ref"]),
        coverage_reconciliation_ref_or_NONE=reconciliation_ref,
    )

    # Recheck blocker heads immediately before the append boundary.
    validate_empty_blocker_namespace(
        br_runtime_root,
        str(anchor["source_global_blocker_namespace"]),
    )
    validate_empty_blocker_namespace(
        br_runtime_root,
        str(anchor["lineage_blocker_namespace"]),
    )

    existing_events = []
    if event_dir.exists():
        existing_events = sorted(path for path in event_dir.iterdir() if path.is_file())
    unexpected = [path for path in existing_events if path != event_path]
    if unexpected:
        raise AvitoCandidatePassError(f"unexpected candidate events already exist: {unexpected}")
    if event_path.exists():
        existing_event = _load_json(event_path)
        validate_candidate_event(start, existing_event, None)
        assert_candidate_event_idempotent(existing_event, event)
    else:
        _write_json_exclusive(event_path, event)

    status = replay_candidate_status(start, [event])
    if status != "CANDIDATE_VALIDATED_NO_AUTHORITY":
        raise AvitoCandidatePassError("candidate replay did not reach validated/no-authority state")
    if event.get("coverage_authority") is not False:
        raise AvitoCandidatePassError("candidate event unexpectedly granted coverage authority")
    if event.get("target_authority_generation") != 0:
        raise AvitoCandidatePassError("candidate event unexpectedly changed authority generation")

    return {
        "state": "PASS_CANDIDATE_VALIDATION_EVENT",
        "candidate_status": status,
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": anchor["candidate_validation_basis_digest"],
        "candidate_event_id": event["candidate_event_id"],
        "candidate_event_digest": event["payload_digest"],
        "candidate_pass_evidence_digest": evidence["payload_digest"],
        "successful_shadow_window_count": 2,
        "required_shadow_window_count": 2,
        "latest_revalidation_expires_at": _iso(expires_at),
        "successful_source_local_sweeps_after_revalidation": sweeps_after,
        "source_global_blocker_head_event_id_or_NONE": None,
        "lineage_blocker_head_event_id_or_NONE": None,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
        "event_path": str(event_path),
        "evidence_path": str(evidence_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--anchor", required=True, type=Path)
    parser.add_argument("--pilot-runtime-root", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = evaluate_and_materialize(
            args.repo_root.resolve(),
            args.basis.resolve(),
            args.contract.resolve(),
            args.anchor.resolve(),
            args.pilot_runtime_root.resolve(),
            args.br_runtime_root.resolve(),
        )
    except (
        AvitoCandidatePassError,
        CandidateHandoffError,
        CandidateValidationError,
        OSError,
    ) as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
