from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.br_candidate import (
    CandidateValidationError,
    derive_candidate_basis_digest,
    validate_candidate_basis,
    validate_candidate_basis_repo_bindings,
)
from jobsync_quality.br_handoff import (
    CandidateHandoffError,
    build_bundle,
    materialize_bundle,
    validate_binding,
    validate_contract,
)

_V3_VALIDATION_ID = "cv-avito-public-career-catalog-20260918-v3"


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CandidateHandoffError(f"cannot load JSON: {path}") from exc
    if not isinstance(value, dict):
        raise CandidateHandoffError(f"expected JSON object: {path}")
    return value


def validate_basis_for_handoff_v3(
    repo_root: Path,
    basis: dict[str, Any],
    contract: dict[str, Any],
) -> None:
    try:
        validate_candidate_basis(basis)
        validate_candidate_basis_repo_bindings(repo_root, basis)
    except CandidateValidationError as exc:
        raise CandidateHandoffError(str(exc)) from exc

    fingerprint = validate_contract(contract)
    if basis.get("candidate_validation_id") != _V3_VALIDATION_ID:
        raise CandidateHandoffError("candidate handoff requires the v3 candidate epoch")

    handoff = basis.get("handoff")
    if not isinstance(handoff, dict):
        raise CandidateHandoffError("basis handoff must be an object")
    if handoff.get("handoff_fingerprint") != fingerprint:
        raise CandidateHandoffError("candidate basis handoff fingerprint mismatch")
    if handoff.get("identity_basis") != "PROVEN_CANONICAL_EXACT_URL":
        raise CandidateHandoffError("candidate basis identity basis mismatch")
    if handoff.get("explicitly_excluded_observation_count") != 0:
        raise CandidateHandoffError("candidate basis cannot exclude observations")


def _created_at_for_output(output_dir: Path) -> str:
    receipt_path = output_dir / "handoff_validation_receipt.json"
    if not receipt_path.exists():
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")
    receipt = _load_json(receipt_path)
    created_at = receipt.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip():
        raise CandidateHandoffError("existing receipt created_at must be a non-empty string")
    return created_at.strip()


def verify_and_materialize_v3(
    repo_root: Path,
    basis_path: Path,
    contract_path: Path,
    binding_path: Path,
    packet_path: Path,
    reconciliation_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    basis = _load_json(basis_path)
    contract = _load_json(contract_path)
    binding = _load_json(binding_path)
    packet = _load_json(packet_path)
    reconciliation = _load_json(reconciliation_path)

    validate_basis_for_handoff_v3(repo_root, basis, contract)
    validate_binding(binding, packet_path, reconciliation_path)

    bundle = build_bundle(
        basis,
        contract,
        binding,
        packet,
        reconciliation,
        _created_at_for_output(output_dir),
    )
    materialize_bundle(output_dir, bundle)

    receipt = bundle["validation_receipt"]
    return {
        "state": receipt["state"],
        "candidate_status": receipt["candidate_status"],
        "candidate_validation_id": receipt["candidate_validation_id"],
        "candidate_validation_basis_digest": derive_candidate_basis_digest(basis),
        "candidate_start_digest": receipt["candidate_start_digest"],
        "identity_basis": receipt["identity_basis"],
        "received_exact_id_count": receipt["received_exact_id_count"],
        "manifest_count": receipt["manifest_count"],
        "stable_identity_count": receipt["stable_identity_count"],
        "candidate_baseline_digest": receipt["candidate_baseline_digest"],
        "handoff_manifest_digest": receipt["handoff_manifest_digest"],
        "shadow_successful_window_count": receipt["shadow_successful_window_count"],
        "required_shadow_window_count": receipt["required_shadow_window_count"],
        "no_downstream_mutation": receipt["no_downstream_mutation"],
        "target_authority_generation": receipt["target_authority_generation"],
        "coverage_authority": receipt["coverage_authority"],
        "external_write_count": receipt["external_write_count"],
        "output_dir": str(output_dir),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--binding", required=True, type=Path)
    parser.add_argument("--candidate-packet", required=True, type=Path)
    parser.add_argument("--reconciliation-receipt", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()

    try:
        result = verify_and_materialize_v3(
            args.repo_root.resolve(),
            args.basis.resolve(),
            args.contract.resolve(),
            args.binding.resolve(),
            args.candidate_packet.resolve(),
            args.reconciliation_receipt.resolve(),
            args.output_dir.resolve(),
        )
    except (CandidateHandoffError, CandidateValidationError) as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2

    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
