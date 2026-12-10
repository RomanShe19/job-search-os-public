from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.avito_candidate_pass import (
    AvitoCandidatePassError,
    validate_coverage_reconciliation,
    validate_revalidation,
    validate_shadow_pair,
    validate_validation_anchor,
)
from jobsync_quality.avito_production_handoff_acceptance import AvitoProductionHandoffError
from jobsync_quality.avito_target_accept_apply import (
    AvitoTargetAcceptApplyError,
    validate_applied_event,
    validate_apply_anchor,
    validate_readiness_artifacts,
)
from jobsync_quality.avito_target_accept_readiness import (
    AvitoTargetAcceptReadinessError,
    _git_blob_sha,
    _iso,
    _load_json,
    _parse_timestamp,
)
from jobsync_quality.avito_target_accept_readiness_v2 import (
    AvitoTargetAcceptReadinessV2Error,
    validate_production_handoff_receipt,
    validate_readiness_anchor_v2,
)
from jobsync_quality.br_candidate import CandidateValidationError, jcs_sha256
from jobsync_quality.br_handoff import CandidateHandoffError
from jobsync_quality.br_handoff import (
    validate_contract as validate_candidate_handoff_contract,
)

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_CANDIDATE = "cv-avito-public-career-catalog-20260918-v3"
_EVENT_ID = "target-accept-g1-a0700a54160d656e"
_EVENT_DIGEST = "b279097ef491b513faa9f20c616f586c0f25144e1e947705492d52067f1395a1"
_APPLY_DIGEST = "974d802fcc79ba92c5b527fbad3cfbcc3cfe3e8284ea2f8308d147e512ebce24"
_ACCEPTED_AT = "2026-09-18T13:50:12.661310Z"
_SEED_EXPIRY = "2026-09-19T11:45:08.191549Z"
_REQUIRED_BINDINGS = {
    (
        "research/process/"
        "JOBSYNC_AVITO_V3_GENESIS_TARGET_ACCEPT_APPLY_ACCEPTANCE_2026-09-18.md"
    ),
    "tools/jobsync_quality/fixtures/avito_v3_genesis_target_accept_apply_anchor_v1.json",
    "tools/jobsync_quality/fixtures/avito_br_candidate_basis_v3.json",
    "tools/jobsync_quality/fixtures/avito_candidate_handoff_contract.json",
    "tools/jobsync_quality/fixtures/avito_v3_validation_pass_anchor.json",
    (
        "tools/jobsync_quality/fixtures/"
        "avito_v3_genesis_target_accept_readiness_anchor_v2.json"
    ),
    "tools/jobsync_quality/fixtures/avito_production_handoff_contract_v1.json",
}


class AvitoGenerationTrustError(RuntimeError):
    """Raised when generation-1 trust evidence is invalid."""


class AvitoGenerationTrustHold(RuntimeError):
    """Raised when current state must fail closed."""

    def __init__(self, status: str, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise AvitoGenerationTrustError(f"cannot hash runtime file: {path}") from exc


def _self_digest(payload: dict[str, Any]) -> None:
    digest = payload.get("payload_digest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise AvitoGenerationTrustError("payload_digest must be SHA-256")
    preimage = {key: value for key, value in payload.items() if key != "payload_digest"}
    if jcs_sha256(preimage) != digest:
        raise AvitoGenerationTrustError("payload_digest mismatch")


def _repo_path(repo_root: Path, relative_ref: str) -> Path:
    path = (repo_root / relative_ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise AvitoGenerationTrustError("runtime ref escapes repo root")
    return path


def validate_generation_trust_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "trust_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "target_authority_generation": 1,
        "target_accept_event_id": _EVENT_ID,
        "expected_target_accept_event_digest": _EVENT_DIGEST,
        "expected_apply_receipt_payload_digest": _APPLY_DIGEST,
        "expected_accepted_at": _ACCEPTED_AT,
        "expected_initial_baseline_authority": True,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_consumer_watermark": 0,
        "expected_seed_shadow_window_count": 2,
        "expected_seed_max_successful_sweeps": 1,
        "expected_seed_revalidation_expires_at": _SEED_EXPIRY,
        "expected_coverage_authority": True,
        "expected_production_mutation_authority": False,
        "expected_automated_source_sweep_log_authority": False,
        "expected_external_write_count": 0,
        "target_accept_event_ref": (
            "tools/jobsync_quality/.runtime/avito_br/target_transitions/"
            "corp-avito/avito-public-career-catalog/events/"
            "target-accept-g1-a0700a54160d656e.json"
        ),
        "apply_receipt_ref": (
            "tools/jobsync_quality/.runtime/avito_br/"
            "cv-avito-public-career-catalog-20260918-v3/"
            "genesis_target_accept_apply_v1/target_accept_apply_receipt.json"
        ),
        "expected_proposed_target_accept_digest": (
            "b19acf2feee12c3251004708da2f58005ffcd9a6bd4d0583062dfe3f7a0c894f"
        ),
        "expected_readiness_receipt_payload_digest": (
            "166ce99b2e9e5d1235effa5ebfaab65cfb7505810c8c6bf97506edcfd6904ea5"
        ),
        "source_global_blocker_namespace": "source_global/corp-avito/events",
        "target_transition_namespace": (
            "target_transitions/corp-avito/avito-public-career-catalog/events"
        ),
        "cutover_namespace": "cutovers/corp-avito/avito-public-career-catalog/events",
        "generation_runtime_namespace": (
            "accepted_generations/corp-avito/avito-public-career-catalog/1"
        ),
    }
    for field, value in expected.items():
        if anchor.get(field) != value:
            raise AvitoGenerationTrustError(f"generation trust anchor {field} drifted")

    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list) or len(bindings) != 7:
        raise AvitoGenerationTrustError("generation trust repo bindings drifted")
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AvitoGenerationTrustError("invalid generation trust repo binding")
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoGenerationTrustError("generation trust binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoGenerationTrustError("generation trust binding SHA invalid")
        if ref in seen:
            raise AvitoGenerationTrustError(f"duplicate generation trust binding: {ref}")
        seen.add(ref)
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoGenerationTrustError(f"repo binding drifted for {ref}")
    if seen != _REQUIRED_BINDINGS:
        raise AvitoGenerationTrustError("generation trust repo binding set drifted")


def validate_empty_runtime_namespace(
    root: Path,
    relative_namespace: str,
    status: str,
    reason: str,
) -> None:
    namespace = root / relative_namespace
    if not namespace.exists():
        return
    if not namespace.is_dir():
        raise AvitoGenerationTrustError(f"runtime namespace is not a directory: {namespace}")
    if any(namespace.iterdir()):
        raise AvitoGenerationTrustHold(status, reason)


def validate_seed_clock(
    event: dict[str, Any],
    now: datetime,
    successful_production_sweeps_since_accept: int,
) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise AvitoGenerationTrustError("current time must be timezone-aware")
    current = now.astimezone(UTC)
    if current < _parse_timestamp(event.get("accepted_at"), "target_accept.accepted_at"):
        raise AvitoGenerationTrustError("current time precedes TARGET_ACCEPT")
    expiry = _parse_timestamp(
        event.get("seed_validation_expires_at_or_NONE"),
        "target_accept.seed_validation_expires_at_or_NONE",
    )
    if current >= expiry:
        raise AvitoGenerationTrustHold("STALE_REVALIDATION", "seed revalidation expired")
    max_sweeps = event.get("seed_max_successful_sweeps_or_NONE")
    if not isinstance(max_sweeps, int) or isinstance(max_sweeps, bool):
        raise AvitoGenerationTrustError("seed successful-sweep limit is invalid")
    if successful_production_sweeps_since_accept > max_sweeps:
        raise AvitoGenerationTrustHold(
            "STALE_REVALIDATION",
            "seed successful-sweep limit exceeded",
        )
    return expiry


def validate_apply_receipt(
    anchor: dict[str, Any],
    receipt: dict[str, Any],
    event: dict[str, Any],
) -> None:
    _self_digest(receipt)
    expected = {
        "state": "PASS_GENESIS_TARGET_ACCEPT_APPLY",
        "target_accept_status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "target_accept_event_id": _EVENT_ID,
        "target_accept_event_ref": anchor["target_accept_event_ref"],
        "target_accept_event_digest": _EVENT_DIGEST,
        "target_authority_generation": 1,
        "initial_baseline_authority": True,
        "lineage_mutation_fence_epoch": 0,
        "consumer_watermark": 0,
        "effective_trust_status_at_apply": "TRUSTED_FOR_COVERAGE",
        "coverage_authority": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "accepted_at": _ACCEPTED_AT,
        "readback_confirmed": True,
    }
    for field, value in expected.items():
        if receipt.get(field) != value:
            raise AvitoGenerationTrustError(f"apply receipt {field} drifted")
    if receipt.get("payload_digest") != _APPLY_DIGEST:
        raise AvitoGenerationTrustError("apply receipt payload digest drifted")
    if receipt.get("target_accept_event_digest") != event.get("payload_digest"):
        raise AvitoGenerationTrustError("apply receipt readback digest drifted")


def _validate_seed_evidence(
    repo_root: Path,
    contract: dict[str, Any],
    pass_anchor: dict[str, Any],
    event: dict[str, Any],
    now: datetime,
) -> datetime:
    refs = event.get("seed_shadow_evidence_refs")
    if not isinstance(refs, list) or len(refs) != 2:
        raise AvitoGenerationTrustHold("SHADOW_ONLY", "seed shadow evidence incomplete")

    paths = [_repo_path(repo_root, ref) for ref in refs if isinstance(ref, str)]
    if len(paths) != 2:
        raise AvitoGenerationTrustError("seed shadow refs are invalid")
    hashes = [
        pass_anchor["shadow_window_1_receipt_sha256"],
        pass_anchor["shadow_window_2_receipt_sha256"],
    ]
    shadows: list[dict[str, Any]] = []
    for path, expected_hash in zip(paths, hashes, strict=True):
        if not path.is_file() or _sha256(path) != expected_hash:
            raise AvitoGenerationTrustError("accepted seed shadow receipt drifted")
        shadow = _load_json(path)
        _self_digest(shadow)
        shadows.append(shadow)
    validate_shadow_pair(shadows[0], shadows[1], pass_anchor)

    revalidation_ref = event.get("seed_candidate_revalidation_ref_or_NONE")
    if not isinstance(revalidation_ref, str) or not revalidation_ref:
        raise AvitoGenerationTrustHold("STALE_REVALIDATION", "seed revalidation missing")
    revalidation_path = _repo_path(repo_root, revalidation_ref)
    if (
        not revalidation_path.is_file()
        or _sha256(revalidation_path) != pass_anchor["latest_revalidation_receipt_sha256"]
    ):
        raise AvitoGenerationTrustError("accepted seed revalidation receipt drifted")
    revalidation = _load_json(revalidation_path)
    _revalidated_at, expiry = validate_revalidation(
        revalidation,
        shadows[1],
        pass_anchor,
        contract,
        now,
    )

    coverage_ref = event.get("coverage_reconciliation_ref")
    if not isinstance(coverage_ref, str) or not coverage_ref:
        raise AvitoGenerationTrustError("coverage reconciliation ref missing")
    coverage_path = _repo_path(repo_root, coverage_ref)
    if (
        not coverage_path.is_file()
        or _sha256(coverage_path)
        != pass_anchor["latest_coverage_reconciliation_receipt_sha256"]
    ):
        raise AvitoGenerationTrustError("coverage reconciliation receipt drifted")
    validate_coverage_reconciliation(_load_json(coverage_path), shadows[1], pass_anchor)

    if _iso(expiry) != event.get("seed_validation_expires_at_or_NONE"):
        raise AvitoGenerationTrustError("seed revalidation expiry drifted")
    return expiry


def evaluate_generation_trust(
    repo_root: Path,
    trust_anchor_path: Path,
    apply_anchor_path: Path,
    basis_path: Path,
    candidate_contract_path: Path,
    pass_anchor_path: Path,
    readiness_anchor_path: Path,
    br_runtime_root: Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    trust_anchor = _load_json(trust_anchor_path)
    apply_anchor = _load_json(apply_anchor_path)
    basis = _load_json(basis_path)
    contract = _load_json(candidate_contract_path)
    pass_anchor = _load_json(pass_anchor_path)
    readiness_anchor = _load_json(readiness_anchor_path)

    validate_generation_trust_anchor(repo_root, trust_anchor)
    validate_apply_anchor(repo_root, apply_anchor)
    validate_candidate_handoff_contract(contract)
    validate_validation_anchor(repo_root, basis, contract, pass_anchor)
    validate_readiness_anchor_v2(repo_root, basis, pass_anchor, readiness_anchor)

    readiness_receipt = _load_json(
        _repo_path(repo_root, str(apply_anchor["readiness_receipt_ref"]))
    )
    proposal = _load_json(
        _repo_path(repo_root, str(apply_anchor["proposed_target_accept_ref"]))
    )
    validate_readiness_artifacts(apply_anchor, readiness_receipt, proposal)

    event_path = _repo_path(repo_root, str(trust_anchor["target_accept_event_ref"]))
    event_dir = br_runtime_root / str(trust_anchor["target_transition_namespace"])
    if not event_dir.is_dir() or sorted(event_dir.iterdir()) != [event_path]:
        raise AvitoGenerationTrustHold(
            "HOLD_STATE_DIVERGENCE",
            "target transition stream changed after genesis acceptance",
        )
    event = _load_json(event_path)
    validate_applied_event(apply_anchor, proposal, event)
    if event.get("payload_digest") != _EVENT_DIGEST:
        raise AvitoGenerationTrustError("TARGET_ACCEPT event digest drifted")

    validate_empty_runtime_namespace(
        br_runtime_root,
        str(trust_anchor["source_global_blocker_namespace"]),
        "HOLD_STATE_DIVERGENCE",
        "source-global stream requires blocker replay",
    )
    validate_empty_runtime_namespace(
        br_runtime_root,
        str(trust_anchor["cutover_namespace"]),
        "HOLD_CUTOVER",
        "cutover stream is non-empty",
    )
    validate_empty_runtime_namespace(
        br_runtime_root,
        str(trust_anchor["generation_runtime_namespace"]),
        "HOLD_STATE_DIVERGENCE",
        "post-accept generation runtime state requires a newer trust reader",
    )

    receipt = _load_json(_repo_path(repo_root, str(trust_anchor["apply_receipt_ref"])))
    validate_apply_receipt(trust_anchor, receipt, event)

    production_receipt = _load_json(
        _repo_path(
            repo_root,
            str(readiness_anchor["production_handoff_acceptance_receipt_ref"]),
        )
    )
    validate_production_handoff_receipt(readiness_anchor, production_receipt)

    current = now or datetime.now(UTC)
    seed_expiry = validate_seed_clock(event, current, 0)
    if seed_expiry != _validate_seed_evidence(
        repo_root,
        contract,
        pass_anchor,
        event,
        current,
    ):
        raise AvitoGenerationTrustError("seed expiry checks disagree")

    result: dict[str, Any] = {
        "schema_version": 1,
        "trust_version": 1,
        "state": "PASS_GENERATION_EFFECTIVE_TRUST",
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "target_authority_generation": 1,
        "target_accept_event_id": _EVENT_ID,
        "target_accept_event_digest": _EVENT_DIGEST,
        "initial_baseline_ref": event["initial_baseline_ref"],
        "initial_baseline_manifest_digest": event["initial_baseline_manifest_digest"],
        "initial_baseline_authority": True,
        "lineage_mutation_fence_epoch": 0,
        "consumer_watermark": 0,
        "seed_revalidation_expires_at": _iso(seed_expiry),
        "seed_shadow_window_count": len(event["seed_shadow_evidence_refs"]),
        "successful_production_sweeps_since_accept": 0,
        "seed_max_successful_sweeps": event["seed_max_successful_sweeps_or_NONE"],
        "source_global_head_event_id_or_NONE": None,
        "target_transition_head_event_id_or_NONE": _EVENT_ID,
        "cutover_head_event_id_or_NONE": None,
        "coverage_authority": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "external_write_count": 0,
        "evaluated_at": _iso(current),
    }
    result["payload_digest"] = jcs_sha256(result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--trust-anchor", required=True, type=Path)
    parser.add_argument("--apply-anchor", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--candidate-contract", required=True, type=Path)
    parser.add_argument("--pass-anchor", required=True, type=Path)
    parser.add_argument("--readiness-anchor", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = evaluate_generation_trust(
            args.repo_root.resolve(),
            args.trust_anchor.resolve(),
            args.apply_anchor.resolve(),
            args.basis.resolve(),
            args.candidate_contract.resolve(),
            args.pass_anchor.resolve(),
            args.readiness_anchor.resolve(),
            args.br_runtime_root.resolve(),
        )
    except AvitoGenerationTrustHold as exc:
        print(
            json.dumps(
                {
                    "state": "HOLD_GENERATION_EFFECTIVE_TRUST",
                    "effective_trust_status": exc.status,
                    "reason": exc.reason,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 2
    except (
        AvitoGenerationTrustError,
        AvitoTargetAcceptApplyError,
        AvitoTargetAcceptReadinessError,
        AvitoTargetAcceptReadinessV2Error,
        AvitoCandidatePassError,
        AvitoProductionHandoffError,
        CandidateHandoffError,
        CandidateValidationError,
        OSError,
    ) as exc:
        print(
            json.dumps(
                {"state": "FAILED_SAFE", "error": str(exc)},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
