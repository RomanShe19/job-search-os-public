from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from jobsync_quality.avito_production_handoff_acceptance import (
    AvitoProductionHandoffError,
    validate_candidate_handoff_packet,
    validate_contract,
    verify_and_materialize,
)
from jobsync_quality.br_candidate import jcs_sha256

_V3_ID = "cv-avito-public-career-catalog-20260918-v3"
_V3_BASIS_DIGEST = "d72b059930a87635283eb7e841f0ff1d9461f911f1017812435b51a53c5c88da"
_V3_OBSERVATION_COUNT = 135
_V3_HANDOFF_MANIFEST_DIGEST = (
    "da41f3ae4d21eabf5b26b63325cbd9e5492288df7586e9a73864547454249e7e"
)
_V3_BASELINE_DIGEST = "c4fa29808f5815273b833ed6e04f194ad2d8c5243743a4dbdce1df8a2501477d"
_CANDIDATE_HANDOFF_FINGERPRINT = (
    "c3abbe67707b110fd6172b7d84e7e9d78cf54127fbc492c4b2a1cea6425c154d"
)


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AvitoProductionHandoffError(f"cannot load JSON: {path}") from exc
    if not isinstance(value, dict):
        raise AvitoProductionHandoffError(f"expected JSON object: {path}")
    return value


def validate_v3_seed_binding(
    packet: dict[str, Any],
    seed_receipt: dict[str, Any],
    contract: dict[str, Any],
) -> None:
    observation_count, packet_digest = validate_candidate_handoff_packet(
        packet,
        contract,
    )
    if packet.get("candidate_validation_id") != _V3_ID:
        raise AvitoProductionHandoffError("production handoff packet is not v3")
    if packet.get("candidate_validation_basis_digest") != _V3_BASIS_DIGEST:
        raise AvitoProductionHandoffError("production handoff packet basis drifted")
    if observation_count != _V3_OBSERVATION_COUNT:
        raise AvitoProductionHandoffError("production handoff v3 cardinality drifted")

    expected_receipt = {
        "state": "PASS_NON_MUTATING_HANDOFF_BASELINE_SEED",
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": _V3_BASIS_DIGEST,
        "handoff_contract_fingerprint": _CANDIDATE_HANDOFF_FINGERPRINT,
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "handoff_packet_digest": packet_digest,
        "handoff_manifest_digest": _V3_HANDOFF_MANIFEST_DIGEST,
        "candidate_baseline_digest": _V3_BASELINE_DIGEST,
        "received_exact_id_count": _V3_OBSERVATION_COUNT,
        "manifest_count": _V3_OBSERVATION_COUNT,
        "stable_identity_count": _V3_OBSERVATION_COUNT,
        "explicitly_excluded_observation_count": 0,
        "no_downstream_mutation": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
    }
    for field, expected in expected_receipt.items():
        if seed_receipt.get(field) != expected:
            raise AvitoProductionHandoffError(
                f"accepted v3 seed receipt {field} drifted"
            )

    payload_digest = seed_receipt.get("payload_digest")
    if not isinstance(payload_digest, str) or len(payload_digest) != 64:
        raise AvitoProductionHandoffError("accepted v3 seed receipt digest missing")
    preimage = {
        key: value
        for key, value in seed_receipt.items()
        if key != "payload_digest"
    }
    if jcs_sha256(preimage) != payload_digest:
        raise AvitoProductionHandoffError("accepted v3 seed receipt self-digest mismatch")


def verify_gate(
    repo_root: Path,
    contract_path: Path,
    candidate_packet_path: Path,
    seed_receipt_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    contract = _load_json(contract_path)
    packet = _load_json(candidate_packet_path)
    seed_receipt = _load_json(seed_receipt_path)
    validate_contract(repo_root, contract)
    validate_v3_seed_binding(packet, seed_receipt, contract)
    return verify_and_materialize(
        repo_root,
        contract_path,
        candidate_packet_path,
        output_dir,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--candidate-packet", required=True, type=Path)
    parser.add_argument("--seed-receipt", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = verify_gate(
            args.repo_root.resolve(),
            args.contract.resolve(),
            args.candidate_packet.resolve(),
            args.seed_receipt.resolve(),
            args.output_dir.resolve(),
        )
    except (AvitoProductionHandoffError, OSError) as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
