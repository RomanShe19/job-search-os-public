from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.avito_candidate_pass import (
    AvitoCandidatePassError,
    validate_empty_blocker_namespace,
)
from jobsync_quality.avito_candidate_pass import (
    evaluate_and_materialize as evaluate_candidate_pass,
)
from jobsync_quality.br_candidate import (
    CandidateValidationError,
    canonical_jcs_bytes,
    derive_candidate_basis_digest,
    derive_candidate_target_digest,
    derive_execution_plan_digest,
    jcs_sha256,
)
from jobsync_quality.br_handoff import CandidateHandoffError

_V3_ID = "cv-avito-public-career-catalog-20260918-v3"
_SOURCE_ID = "corp-avito"
_LINEAGE_ID = "avito-public-career-catalog"


class AvitoTargetAcceptReadinessError(RuntimeError):
    """Raised when genesis TARGET_ACCEPT is not currently ready."""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AvitoTargetAcceptReadinessError(f"cannot load JSON: {path}") from exc
    if not isinstance(value, dict):
        raise AvitoTargetAcceptReadinessError(f"expected JSON object: {path}")
    return value


def _git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AvitoTargetAcceptReadinessError(
            f"cannot read committed blob for {relative_path}"
        )
    return result.stdout.strip()


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise AvitoTargetAcceptReadinessError(f"{field} must be a non-empty timestamp")
    text = value.strip()
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise AvitoTargetAcceptReadinessError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AvitoTargetAcceptReadinessError(f"{field} must be timezone-aware")
    return parsed.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _materialize_exact(path: Path, payload: dict[str, Any]) -> None:
    if path.exists():
        existing = _load_json(path)
        if canonical_jcs_bytes(existing) != canonical_jcs_bytes(payload):
            raise AvitoTargetAcceptReadinessError(
                f"existing readiness artifact drifted: {path}"
            )
        return
    _write_json_exclusive(path, payload)


def _relative_runtime_ref(repo_root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError as exc:
        raise AvitoTargetAcceptReadinessError(
            f"runtime artifact is outside repo root: {path}"
        ) from exc


def validate_readiness_anchor(
    repo_root: Path,
    basis: dict[str, Any],
    pass_anchor: dict[str, Any],
    anchor: dict[str, Any],
) -> None:
    if anchor.get("schema_version") != 1:
        raise AvitoTargetAcceptReadinessError("readiness anchor schema_version must be 1")
    if anchor.get("source_id") != _SOURCE_ID or basis.get("source_id") != _SOURCE_ID:
        raise AvitoTargetAcceptReadinessError("readiness source_id mismatch")
    if anchor.get("coverage_target_lineage_id") != _LINEAGE_ID:
        raise AvitoTargetAcceptReadinessError("readiness lineage mismatch")
    if basis.get("coverage_target_lineage_id") != _LINEAGE_ID:
        raise AvitoTargetAcceptReadinessError("candidate basis lineage mismatch")
    if anchor.get("candidate_validation_id") != _V3_ID:
        raise AvitoTargetAcceptReadinessError("readiness candidate ID mismatch")
    if basis.get("candidate_validation_id") != _V3_ID:
        raise AvitoTargetAcceptReadinessError("candidate basis is not v3")

    basis_digest = derive_candidate_basis_digest(basis)
    if anchor.get("candidate_validation_basis_digest") != basis_digest:
        raise AvitoTargetAcceptReadinessError("readiness basis digest mismatch")
    if pass_anchor.get("candidate_validation_basis_digest") != basis_digest:
        raise AvitoTargetAcceptReadinessError("candidate-pass anchor basis mismatch")

    bindings = (
        ("candidate_basis_ref", "candidate_basis_blob_sha"),
        ("candidate_pass_anchor_ref", "candidate_pass_anchor_blob_sha"),
        ("candidate_pass_acceptance_ref", "candidate_pass_acceptance_blob_sha"),
        ("handoff_contract_ref", "handoff_contract_blob_sha"),
    )
    for ref_field, sha_field in bindings:
        relative_path = anchor.get(ref_field)
        expected_blob = anchor.get(sha_field)
        if not isinstance(relative_path, str) or not relative_path:
            raise AvitoTargetAcceptReadinessError(f"{ref_field} must be a path")
        if not isinstance(expected_blob, str) or len(expected_blob) != 40:
            raise AvitoTargetAcceptReadinessError(f"{sha_field} must be a Git blob SHA")
        if _git_blob_sha(repo_root, relative_path) != expected_blob:
            raise AvitoTargetAcceptReadinessError(
                f"repo binding drifted for {relative_path}"
            )

    if anchor.get("candidate_basis_ref") != (
        "tools/jobsync_quality/fixtures/avito_br_candidate_basis_v3.json"
    ):
        raise AvitoTargetAcceptReadinessError("candidate basis ref drifted")
    if anchor.get("candidate_pass_anchor_ref") != (
        "tools/jobsync_quality/fixtures/avito_v3_validation_pass_anchor.json"
    ):
        raise AvitoTargetAcceptReadinessError("candidate pass anchor ref drifted")
    if anchor.get("handoff_contract_ref") != basis["handoff"]["handoff_contract_ref"]:
        raise AvitoTargetAcceptReadinessError("handoff contract ref drifted")

    if anchor.get("source_global_blocker_namespace") != pass_anchor.get(
        "source_global_blocker_namespace"
    ):
        raise AvitoTargetAcceptReadinessError("source-global namespace drifted")
    if anchor.get("target_transition_namespace") != pass_anchor.get(
        "lineage_blocker_namespace"
    ):
        raise AvitoTargetAcceptReadinessError("target-transition namespace drifted")
    if anchor.get("latest_revalidation_digest") != pass_anchor.get(
        "latest_revalidation_digest"
    ):
        raise AvitoTargetAcceptReadinessError("latest revalidation digest drifted")
    if anchor.get("seed_shadow_window_count") != pass_anchor.get(
        "required_shadow_window_count"
    ):
        raise AvitoTargetAcceptReadinessError("seed shadow count drifted")

    if basis.get("base_target_authority_generation") != 0:
        raise AvitoTargetAcceptReadinessError("genesis requires candidate base generation 0")
    if basis.get("base_current_target_ref_or_NONE") is not None:
        raise AvitoTargetAcceptReadinessError("genesis requires no current accepted target")
    if basis.get("base_current_baseline_ref_or_NONE") is not None:
        raise AvitoTargetAcceptReadinessError("genesis requires no current baseline ref")
    if basis.get("base_current_baseline_digest_or_NONE") is not None:
        raise AvitoTargetAcceptReadinessError("genesis requires no current baseline digest")

    expected_target = derive_candidate_target_digest(basis)
    expected_execution = derive_execution_plan_digest(basis)
    if anchor.get("accepted_target_digest") != expected_target:
        raise AvitoTargetAcceptReadinessError("accepted target digest drifted")
    if anchor.get("execution_plan_digest") != expected_execution:
        raise AvitoTargetAcceptReadinessError("execution plan digest drifted")
    if anchor.get("candidate_baseline_digest") != pass_anchor.get(
        "candidate_baseline_digest"
    ):
        raise AvitoTargetAcceptReadinessError("candidate baseline digest drifted")
    if anchor.get("handoff_manifest_digest") != pass_anchor.get(
        "handoff_manifest_digest"
    ):
        raise AvitoTargetAcceptReadinessError("handoff manifest digest drifted")

    if anchor.get("current_target_authority_generation") != 0:
        raise AvitoTargetAcceptReadinessError("current generation must remain 0")
    if anchor.get("intended_target_authority_generation") != 1:
        raise AvitoTargetAcceptReadinessError("genesis intended generation must be 1")
    if anchor.get("cutover_terminal_ref_or_GENESIS") != "GENESIS":
        raise AvitoTargetAcceptReadinessError("generation-0 path must use GENESIS")
    if anchor.get("lineage_mutation_fence_epoch_at_accept") != 0:
        raise AvitoTargetAcceptReadinessError("genesis mutation fence must be 0")
    if anchor.get("initial_baseline_source") != "CANDIDATE_BOOTSTRAP":
        raise AvitoTargetAcceptReadinessError("genesis baseline source must be bootstrap")
    if anchor.get("consumer_watermark_genesis") != 0:
        raise AvitoTargetAcceptReadinessError("consumer watermark genesis must be 0")
    if anchor.get("expected_source_global_head_event_id_or_NONE") is not None:
        raise AvitoTargetAcceptReadinessError("source-global genesis head must be NONE")
    if anchor.get("expected_target_transition_head_event_id_or_NONE") is not None:
        raise AvitoTargetAcceptReadinessError("target-transition genesis head must be NONE")
    if anchor.get("expected_coverage_authority_before_accept") is not False:
        raise AvitoTargetAcceptReadinessError("readiness cannot pre-grant coverage authority")
    if anchor.get("expected_external_write_count") != 0:
        raise AvitoTargetAcceptReadinessError("readiness external writes must remain zero")


def build_target_accept_semantic_key(anchor: dict[str, Any]) -> str:
    return "|".join(
        [
            str(anchor["source_id"]),
            str(anchor["coverage_target_lineage_id"]),
            str(anchor["candidate_validation_id"]),
            str(anchor["cutover_terminal_ref_or_GENESIS"]),
            str(anchor["intended_target_authority_generation"]),
        ]
    )


def build_proposed_target_accept(
    basis: dict[str, Any],
    anchor: dict[str, Any],
    event: dict[str, Any],
    pass_result: dict[str, Any],
    candidate_event_ref: str,
) -> dict[str, Any]:
    if not candidate_event_ref:
        raise AvitoTargetAcceptReadinessError("candidate event ref is required")
    shadow_refs = event.get("candidate_shadow_evidence_refs")
    if not isinstance(shadow_refs, list) or len(shadow_refs) != 2:
        raise AvitoTargetAcceptReadinessError("TARGET_ACCEPT seed requires two shadow refs")
    revalidation_ref = event.get("candidate_revalidation_ref_or_NONE")
    if not isinstance(revalidation_ref, str) or not revalidation_ref:
        raise AvitoTargetAcceptReadinessError("TARGET_ACCEPT seed revalidation ref missing")
    baseline_ref = event.get("candidate_baseline_ref_or_NONE")
    if not isinstance(baseline_ref, str) or not baseline_ref:
        raise AvitoTargetAcceptReadinessError("TARGET_ACCEPT candidate baseline ref missing")

    proposal: dict[str, Any] = {
        "schema_version": 1,
        "event_type": "TARGET_ACCEPT",
        "status": "PROPOSED_NOT_APPLIED",
        "target_accept_semantic_key": build_target_accept_semantic_key(anchor),
        "source_id": anchor["source_id"],
        "coverage_target_lineage_id": anchor["coverage_target_lineage_id"],
        "accepted_target_ref": basis["candidate_target_ref"],
        "accepted_target_digest": anchor["accepted_target_digest"],
        "target_authority_generation": anchor["intended_target_authority_generation"],
        "candidate_validation_ref": candidate_event_ref,
        "latest_validation_pass_ref": candidate_event_ref,
        "cutover_terminal_ref_or_GENESIS": "GENESIS",
        "lineage_mutation_fence_epoch_at_accept": 0,
        "initial_baseline_ref": baseline_ref,
        "initial_baseline_manifest_digest": anchor["candidate_baseline_digest"],
        "initial_baseline_source": "CANDIDATE_BOOTSTRAP",
        "execution_plan_ref": basis["candidate_execution_plan_ref"],
        "execution_plan_digest": anchor["execution_plan_digest"],
        "handoff_consumer_acceptance_ref": basis["handoff"][
            "handoff_consumer_acceptance_ref"
        ],
        "seed_candidate_revalidation_ref_or_NONE": revalidation_ref,
        "seed_shadow_evidence_refs": shadow_refs,
        "seed_validation_expires_at_or_NONE": pass_result[
            "latest_revalidation_expires_at"
        ],
        "seed_max_successful_sweeps_or_NONE": anchor[
            "seed_max_successful_sweeps_after_anchor"
        ],
        "value_evidence_ref": event["value_evidence_ref_or_NONE"],
        "coverage_reconciliation_ref": event["coverage_reconciliation_ref_or_NONE"],
        "consumer_watermark_genesis": 0,
        "source_global_head_event_id_or_NONE": None,
        "target_transition_head_event_id_or_NONE": None,
        "accepted_at_or_NONE": None,
        "coverage_authority": False,
        "external_write_count": 0,
    }
    proposal["payload_digest"] = jcs_sha256(proposal)
    return proposal


def evaluate_genesis_readiness(
    repo_root: Path,
    basis_path: Path,
    contract_path: Path,
    pass_anchor_path: Path,
    readiness_anchor_path: Path,
    pilot_runtime_root: Path,
    br_runtime_root: Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    basis = _load_json(basis_path)
    contract = _load_json(contract_path)
    pass_anchor = _load_json(pass_anchor_path)
    anchor = _load_json(readiness_anchor_path)
    validate_readiness_anchor(repo_root, basis, pass_anchor, anchor)

    shadow_policy = contract.get("shadow_policy")
    revalidation_policy = contract.get("revalidation_policy")
    if not isinstance(shadow_policy, dict) or not isinstance(revalidation_policy, dict):
        raise AvitoTargetAcceptReadinessError("handoff policy blocks are missing")
    if anchor["seed_shadow_window_count"] != shadow_policy.get(
        "required_successful_windows"
    ):
        raise AvitoTargetAcceptReadinessError("seed shadow policy count drifted")
    if anchor["seed_max_successful_sweeps_after_anchor"] != revalidation_policy.get(
        "max_successful_sweeps_after_anchor"
    ):
        raise AvitoTargetAcceptReadinessError("seed revalidation sweep policy drifted")

    current = now or datetime.now(UTC)
    pass_result = evaluate_candidate_pass(
        repo_root,
        basis_path,
        contract_path,
        pass_anchor_path,
        pilot_runtime_root,
        br_runtime_root,
        current,
    )
    if pass_result.get("state") != "PASS_CANDIDATE_VALIDATION_EVENT":
        raise AvitoTargetAcceptReadinessError("candidate read-time PASS is not current")
    if pass_result.get("candidate_status") != "CANDIDATE_VALIDATED_NO_AUTHORITY":
        raise AvitoTargetAcceptReadinessError("candidate status is not validated/no-authority")
    if pass_result.get("candidate_event_id") != anchor["candidate_event_id"]:
        raise AvitoTargetAcceptReadinessError("latest candidate event ID drifted")
    if pass_result.get("candidate_event_digest") != anchor["candidate_event_digest"]:
        raise AvitoTargetAcceptReadinessError("latest candidate event digest drifted")
    if pass_result.get("candidate_pass_evidence_digest") != anchor[
        "candidate_pass_evidence_digest"
    ]:
        raise AvitoTargetAcceptReadinessError("candidate PASS evidence digest drifted")
    if pass_result.get("target_authority_generation") != 0:
        raise AvitoTargetAcceptReadinessError("candidate generation changed before genesis")
    if pass_result.get("coverage_authority") is not False:
        raise AvitoTargetAcceptReadinessError("candidate unexpectedly has coverage authority")
    if pass_result.get("external_write_count") != 0:
        raise AvitoTargetAcceptReadinessError("candidate PASS has external writes")

    expiry = _parse_timestamp(
        pass_result.get("latest_revalidation_expires_at"),
        "latest_revalidation_expires_at",
    )
    if expiry != _parse_timestamp(
        anchor["latest_revalidation_expires_at"],
        "anchor.latest_revalidation_expires_at",
    ):
        raise AvitoTargetAcceptReadinessError("latest revalidation expiry drifted")
    if current.astimezone(UTC) >= expiry:
        raise AvitoTargetAcceptReadinessError("latest revalidation expired before readiness")
    sweeps_after = pass_result.get("successful_source_local_sweeps_after_revalidation")
    if not isinstance(sweeps_after, int) or isinstance(sweeps_after, bool):
        raise AvitoTargetAcceptReadinessError("successful sweep count is invalid")
    if sweeps_after > anchor["seed_max_successful_sweeps_after_anchor"]:
        raise AvitoTargetAcceptReadinessError("seed revalidation sweep limit exceeded")

    source_global = validate_empty_blocker_namespace(
        br_runtime_root,
        str(anchor["source_global_blocker_namespace"]),
    )
    target_head = validate_empty_blocker_namespace(
        br_runtime_root,
        str(anchor["target_transition_namespace"]),
    )
    if source_global["head_event_id_or_NONE"] is not None:
        raise AvitoTargetAcceptReadinessError("source-global head is not genesis NONE")
    if target_head["head_event_id_or_NONE"] is not None:
        raise AvitoTargetAcceptReadinessError("target-transition head is not genesis NONE")

    epoch_dir = br_runtime_root / _V3_ID
    event_path = epoch_dir / "candidate_events" / f"{anchor['candidate_event_id']}.json"
    evidence_path = (
        epoch_dir / "candidate_validation_pass" / "candidate_validation_pass_evidence.json"
    )
    if not event_path.is_file() or not evidence_path.is_file():
        raise AvitoTargetAcceptReadinessError("candidate PASS runtime evidence missing")
    event = _load_json(event_path)
    evidence = _load_json(evidence_path)
    if event.get("payload_digest") != anchor["candidate_event_digest"]:
        raise AvitoTargetAcceptReadinessError("candidate event runtime digest drifted")
    if evidence.get("payload_digest") != anchor["candidate_pass_evidence_digest"]:
        raise AvitoTargetAcceptReadinessError("candidate PASS evidence runtime digest drifted")
    event_runtime_ref = _relative_runtime_ref(repo_root, event_path)

    output_dir = epoch_dir / "genesis_target_accept_readiness"
    proposal_path = output_dir / "proposed_target_accept.json"
    receipt_path = output_dir / "readiness_receipt.json"
    if receipt_path.exists():
        evaluated_at = _parse_timestamp(
            _load_json(receipt_path).get("evaluated_at"),
            "existing readiness evaluated_at",
        )
    else:
        evaluated_at = current.astimezone(UTC)
    if evaluated_at >= expiry:
        raise AvitoTargetAcceptReadinessError(
            "readiness evaluation time is outside revalidation freshness"
        )

    proposal = build_proposed_target_accept(
        basis,
        anchor,
        event,
        pass_result,
        event_runtime_ref,
    )
    _materialize_exact(proposal_path, proposal)

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "state": "PASS_GENESIS_TARGET_ACCEPT_READINESS",
        "target_accept_status": "READY_NOT_APPLIED",
        "candidate_status": "CANDIDATE_VALIDATED_NO_AUTHORITY",
        "source_id": _SOURCE_ID,
        "coverage_target_lineage_id": _LINEAGE_ID,
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": anchor["candidate_validation_basis_digest"],
        "candidate_event_id": anchor["candidate_event_id"],
        "candidate_event_digest": anchor["candidate_event_digest"],
        "target_accept_semantic_key": proposal["target_accept_semantic_key"],
        "proposed_target_accept_digest": proposal["payload_digest"],
        "current_target_authority_generation": 0,
        "intended_target_authority_generation": 1,
        "cutover_terminal_ref_or_GENESIS": "GENESIS",
        "lineage_mutation_fence_epoch_at_accept": 0,
        "initial_baseline_source": "CANDIDATE_BOOTSTRAP",
        "seed_import_eligible": True,
        "seed_shadow_window_count": len(proposal["seed_shadow_evidence_refs"]),
        "seed_revalidation_expires_at": proposal["seed_validation_expires_at_or_NONE"],
        "successful_source_local_sweeps_after_revalidation": sweeps_after,
        "source_global_head_event_id_or_NONE": None,
        "target_transition_head_event_id_or_NONE": None,
        "consumer_watermark_genesis": 0,
        "coverage_authority": False,
        "external_write_count": 0,
        "evaluated_at": _iso(evaluated_at),
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    _materialize_exact(receipt_path, receipt)
    return {
        **receipt,
        "proposal_path": str(proposal_path),
        "readiness_receipt_path": str(receipt_path),
        "candidate_event_runtime_ref": event_runtime_ref,
        "candidate_pass_evidence_runtime_ref": _relative_runtime_ref(
            repo_root,
            evidence_path,
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--pass-anchor", required=True, type=Path)
    parser.add_argument("--readiness-anchor", required=True, type=Path)
    parser.add_argument("--pilot-runtime-root", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = evaluate_genesis_readiness(
            args.repo_root.resolve(),
            args.basis.resolve(),
            args.contract.resolve(),
            args.pass_anchor.resolve(),
            args.readiness_anchor.resolve(),
            args.pilot_runtime_root.resolve(),
            args.br_runtime_root.resolve(),
        )
    except (
        AvitoTargetAcceptReadinessError,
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
