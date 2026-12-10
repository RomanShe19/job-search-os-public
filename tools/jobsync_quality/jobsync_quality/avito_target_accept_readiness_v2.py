from __future__ import annotations

import argparse
import json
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
from jobsync_quality.avito_production_handoff_acceptance import (
    AvitoProductionHandoffError,
    validate_contract,
)
from jobsync_quality.avito_target_accept_readiness import (
    AvitoTargetAcceptReadinessError,
    _git_blob_sha,
    _iso,
    _load_json,
    _materialize_exact,
    _parse_timestamp,
    _relative_runtime_ref,
    build_proposed_target_accept,
    validate_readiness_anchor,
)
from jobsync_quality.br_candidate import CandidateValidationError, jcs_sha256
from jobsync_quality.br_handoff import CandidateHandoffError

_V3_ID = "cv-avito-public-career-catalog-20260918-v3"
_SOURCE_ID = "corp-avito"
_LINEAGE_ID = "avito-public-career-catalog"
_RUNTIME_NAMESPACE = "genesis_target_accept_readiness_v2"
_PRODUCTION_ACCEPTANCE_OWNER = (
    "research/process/JOBSYNC_AVITO_V3_PRODUCTION_HANDOFF_ACCEPTANCE_2026-09-18.md"
)
_PRODUCTION_CONTRACT_REF = (
    "tools/jobsync_quality/fixtures/avito_production_handoff_contract_v1.json"
)
_PRODUCTION_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "production_handoff_acceptance_v1/production_handoff_acceptance_receipt.json"
)


class AvitoTargetAcceptReadinessV2Error(AvitoTargetAcceptReadinessError):
    """Raised when corrected genesis TARGET_ACCEPT readiness is not valid."""


def validate_readiness_anchor_v2(
    repo_root: Path,
    basis: dict[str, Any],
    pass_anchor: dict[str, Any],
    anchor: dict[str, Any],
) -> None:
    validate_readiness_anchor(repo_root, basis, pass_anchor, anchor)
    if anchor.get("readiness_version") != 2:
        raise AvitoTargetAcceptReadinessV2Error("readiness_version must be 2")
    if anchor.get("runtime_namespace") != _RUNTIME_NAMESPACE:
        raise AvitoTargetAcceptReadinessV2Error("readiness v2 runtime namespace drifted")

    bindings = (
        ("production_handoff_contract_ref", "production_handoff_contract_blob_sha"),
        (
            "production_handoff_acceptance_owner_ref",
            "production_handoff_acceptance_owner_blob_sha",
        ),
    )
    for ref_field, sha_field in bindings:
        relative_path = anchor.get(ref_field)
        expected_blob = anchor.get(sha_field)
        if not isinstance(relative_path, str) or not relative_path:
            raise AvitoTargetAcceptReadinessV2Error(f"{ref_field} must be a path")
        if not isinstance(expected_blob, str) or len(expected_blob) != 40:
            raise AvitoTargetAcceptReadinessV2Error(
                f"{sha_field} must be a Git blob SHA"
            )
        if _git_blob_sha(repo_root, relative_path) != expected_blob:
            raise AvitoTargetAcceptReadinessV2Error(
                f"repo binding drifted for {relative_path}"
            )

    if anchor.get("production_handoff_contract_ref") != _PRODUCTION_CONTRACT_REF:
        raise AvitoTargetAcceptReadinessV2Error("production handoff contract ref drifted")
    if anchor.get("production_handoff_acceptance_owner_ref") != (
        _PRODUCTION_ACCEPTANCE_OWNER
    ):
        raise AvitoTargetAcceptReadinessV2Error("production handoff owner ref drifted")
    if anchor.get("production_handoff_acceptance_receipt_ref") != (
        _PRODUCTION_RECEIPT_REF
    ):
        raise AvitoTargetAcceptReadinessV2Error("production handoff receipt ref drifted")

    contract_path = repo_root / _PRODUCTION_CONTRACT_REF
    contract = _load_json(contract_path)
    fingerprint = validate_contract(repo_root, contract)
    if contract.get("contract_id") != anchor.get("production_handoff_contract_id"):
        raise AvitoTargetAcceptReadinessV2Error("production handoff contract ID drifted")
    if fingerprint != anchor.get("production_handoff_contract_fingerprint"):
        raise AvitoTargetAcceptReadinessV2Error(
            "production handoff contract fingerprint drifted"
        )


def validate_production_handoff_receipt(
    anchor: dict[str, Any],
    receipt: dict[str, Any],
) -> None:
    expected = {
        "schema_version": 1,
        "state": "PASS_PRODUCTION_HANDOFF_ACCEPTANCE_PROOF",
        "handoff_acceptance_status": anchor["production_handoff_acceptance_status"],
        "contract_id": anchor["production_handoff_contract_id"],
        "contract_fingerprint": anchor["production_handoff_contract_fingerprint"],
        "source_id": _SOURCE_ID,
        "coverage_target_lineage_id": _LINEAGE_ID,
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": anchor["candidate_validation_basis_digest"],
        "candidate_handoff_packet_digest": anchor[
            "production_handoff_candidate_packet_digest"
        ],
        "production_delivery_packet_digest": anchor[
            "production_handoff_delivery_packet_digest"
        ],
        "observation_count": anchor["production_handoff_observation_count"],
        "explicitly_excluded_observation_count": 0,
        "minimization_and_secret_scan": "PASS",
        "proof_generation": 1,
        "proof_delivery_sequence": 1,
        "downstream_mutation_key": anchor[
            "production_handoff_downstream_mutation_key"
        ],
        "unknown_outcome_recovery": "READBACK_CONFIRMED_SAME_MUTATION_KEY",
        "same_key_same_payload_result": "REPLAY_NOOP",
        "same_key_different_payload_result": "HOLD_CONFLICT",
        "logical_downstream_mutation_count": 1,
        "delivery_exact_next_result": "ACCEPT_NEXT",
        "delivery_gap_result": "HOLD_GAP",
        "delivery_stale_result": "HOLD_STALE",
        "consumer_watermark_before": 0,
        "consumer_watermark_after_consume": 1,
        "consumer_replay_result": "REPLAY_NOOP",
        "consumer_watermark_after_replay": 1,
        "consumer_replay_repeated_downstream_mutation": False,
        "mock_sink_type": "LOCAL_DISPOSABLE_MOCK_ONLY",
        "no_production_authority": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "production_mutation_authority": False,
        "external_write_count": 0,
        "accepted_at": anchor["production_handoff_acceptance_accepted_at"],
    }
    for field, value in expected.items():
        if receipt.get(field) != value:
            raise AvitoTargetAcceptReadinessV2Error(
                f"production handoff receipt {field} drifted"
            )

    payload_digest = receipt.get("payload_digest")
    if payload_digest != anchor.get(
        "production_handoff_acceptance_receipt_payload_digest"
    ):
        raise AvitoTargetAcceptReadinessV2Error(
            "production handoff receipt payload digest drifted"
        )
    digest_preimage = {
        key: value for key, value in receipt.items() if key != "payload_digest"
    }
    if jcs_sha256(digest_preimage) != payload_digest:
        raise AvitoTargetAcceptReadinessV2Error(
            "production handoff receipt self-digest is invalid"
        )


def build_proposed_target_accept_v2(
    basis: dict[str, Any],
    anchor: dict[str, Any],
    event: dict[str, Any],
    pass_result: dict[str, Any],
    candidate_event_ref: str,
) -> dict[str, Any]:
    proposal = build_proposed_target_accept(
        basis,
        anchor,
        event,
        pass_result,
        candidate_event_ref,
    )
    proposal["handoff_consumer_acceptance_ref"] = anchor[
        "production_handoff_acceptance_owner_ref"
    ]
    proposal["payload_digest"] = jcs_sha256(
        {key: value for key, value in proposal.items() if key != "payload_digest"}
    )
    return proposal


def evaluate_genesis_readiness_v2(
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
    validate_readiness_anchor_v2(repo_root, basis, pass_anchor, anchor)

    production_receipt_path = repo_root / str(
        anchor["production_handoff_acceptance_receipt_ref"]
    )
    if not production_receipt_path.is_file():
        raise AvitoTargetAcceptReadinessV2Error(
            "accepted production handoff receipt is missing"
        )
    production_receipt = _load_json(production_receipt_path)
    validate_production_handoff_receipt(anchor, production_receipt)

    shadow_policy = contract.get("shadow_policy")
    revalidation_policy = contract.get("revalidation_policy")
    if not isinstance(shadow_policy, dict) or not isinstance(revalidation_policy, dict):
        raise AvitoTargetAcceptReadinessV2Error("handoff policy blocks are missing")
    if anchor["seed_shadow_window_count"] != shadow_policy.get(
        "required_successful_windows"
    ):
        raise AvitoTargetAcceptReadinessV2Error("seed shadow policy count drifted")
    if anchor["seed_max_successful_sweeps_after_anchor"] != revalidation_policy.get(
        "max_successful_sweeps_after_anchor"
    ):
        raise AvitoTargetAcceptReadinessV2Error("seed revalidation sweep policy drifted")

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
        raise AvitoTargetAcceptReadinessV2Error("candidate read-time PASS is not current")
    if pass_result.get("candidate_status") != "CANDIDATE_VALIDATED_NO_AUTHORITY":
        raise AvitoTargetAcceptReadinessV2Error(
            "candidate status is not validated/no-authority"
        )
    if pass_result.get("candidate_event_id") != anchor["candidate_event_id"]:
        raise AvitoTargetAcceptReadinessV2Error("latest candidate event ID drifted")
    if pass_result.get("candidate_event_digest") != anchor["candidate_event_digest"]:
        raise AvitoTargetAcceptReadinessV2Error("latest candidate event digest drifted")
    if pass_result.get("candidate_pass_evidence_digest") != anchor[
        "candidate_pass_evidence_digest"
    ]:
        raise AvitoTargetAcceptReadinessV2Error("candidate PASS evidence digest drifted")
    if pass_result.get("target_authority_generation") != 0:
        raise AvitoTargetAcceptReadinessV2Error(
            "candidate generation changed before genesis"
        )
    if pass_result.get("coverage_authority") is not False:
        raise AvitoTargetAcceptReadinessV2Error(
            "candidate unexpectedly has coverage authority"
        )
    if pass_result.get("external_write_count") != 0:
        raise AvitoTargetAcceptReadinessV2Error("candidate PASS has external writes")

    expiry = _parse_timestamp(
        pass_result.get("latest_revalidation_expires_at"),
        "latest_revalidation_expires_at",
    )
    if expiry != _parse_timestamp(
        anchor["latest_revalidation_expires_at"],
        "anchor.latest_revalidation_expires_at",
    ):
        raise AvitoTargetAcceptReadinessV2Error("latest revalidation expiry drifted")
    if current.astimezone(UTC) >= expiry:
        raise AvitoTargetAcceptReadinessV2Error(
            "latest revalidation expired before readiness"
        )
    sweeps_after = pass_result.get("successful_source_local_sweeps_after_revalidation")
    if not isinstance(sweeps_after, int) or isinstance(sweeps_after, bool):
        raise AvitoTargetAcceptReadinessV2Error("successful sweep count is invalid")
    if sweeps_after > anchor["seed_max_successful_sweeps_after_anchor"]:
        raise AvitoTargetAcceptReadinessV2Error("seed revalidation sweep limit exceeded")

    source_global = validate_empty_blocker_namespace(
        br_runtime_root,
        str(anchor["source_global_blocker_namespace"]),
    )
    target_head = validate_empty_blocker_namespace(
        br_runtime_root,
        str(anchor["target_transition_namespace"]),
    )
    if source_global["head_event_id_or_NONE"] is not None:
        raise AvitoTargetAcceptReadinessV2Error("source-global head is not genesis NONE")
    if target_head["head_event_id_or_NONE"] is not None:
        raise AvitoTargetAcceptReadinessV2Error(
            "target-transition head is not genesis NONE"
        )

    epoch_dir = br_runtime_root / _V3_ID
    event_path = epoch_dir / "candidate_events" / f"{anchor['candidate_event_id']}.json"
    evidence_path = (
        epoch_dir / "candidate_validation_pass" / "candidate_validation_pass_evidence.json"
    )
    if not event_path.is_file() or not evidence_path.is_file():
        raise AvitoTargetAcceptReadinessV2Error("candidate PASS runtime evidence missing")
    event = _load_json(event_path)
    evidence = _load_json(evidence_path)
    if event.get("payload_digest") != anchor["candidate_event_digest"]:
        raise AvitoTargetAcceptReadinessV2Error("candidate event runtime digest drifted")
    if evidence.get("payload_digest") != anchor["candidate_pass_evidence_digest"]:
        raise AvitoTargetAcceptReadinessV2Error(
            "candidate PASS evidence runtime digest drifted"
        )
    event_runtime_ref = _relative_runtime_ref(repo_root, event_path)

    output_dir = epoch_dir / str(anchor["runtime_namespace"])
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
        raise AvitoTargetAcceptReadinessV2Error(
            "readiness evaluation time is outside revalidation freshness"
        )

    proposal = build_proposed_target_accept_v2(
        basis,
        anchor,
        event,
        pass_result,
        event_runtime_ref,
    )
    _materialize_exact(proposal_path, proposal)

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "readiness_version": 2,
        "state": "PASS_GENESIS_TARGET_ACCEPT_READINESS",
        "target_accept_status": "READY_NOT_APPLIED",
        "candidate_status": "CANDIDATE_VALIDATED_NO_AUTHORITY",
        "source_id": _SOURCE_ID,
        "coverage_target_lineage_id": _LINEAGE_ID,
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": anchor["candidate_validation_basis_digest"],
        "candidate_event_id": anchor["candidate_event_id"],
        "candidate_event_digest": anchor["candidate_event_digest"],
        "handoff_consumer_acceptance_ref": anchor[
            "production_handoff_acceptance_owner_ref"
        ],
        "production_handoff_contract_id": anchor["production_handoff_contract_id"],
        "production_handoff_contract_fingerprint": anchor[
            "production_handoff_contract_fingerprint"
        ],
        "production_handoff_acceptance_status": anchor[
            "production_handoff_acceptance_status"
        ],
        "production_handoff_acceptance_receipt_ref": anchor[
            "production_handoff_acceptance_receipt_ref"
        ],
        "production_handoff_acceptance_receipt_payload_digest": anchor[
            "production_handoff_acceptance_receipt_payload_digest"
        ],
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
        "production_handoff_acceptance_runtime_ref": _relative_runtime_ref(
            repo_root,
            production_receipt_path,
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
        result = evaluate_genesis_readiness_v2(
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
        AvitoProductionHandoffError,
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
