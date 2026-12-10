from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jobsync_quality.avito_generation_trust import (
    AvitoGenerationTrustHold,
    evaluate_generation_trust,
)
from jobsync_quality.avito_target_accept_readiness import (
    _git_blob_sha,
    _load_json,
)
from jobsync_quality.br_candidate import jcs_sha256

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_CANDIDATE = "cv-avito-public-career-catalog-20260918-v3"
_GENERATION = 1
_TARGET_EVENT_ID = "target-accept-g1-a0700a54160d656e"
_TARGET_EVENT_DIGEST = "b279097ef491b513faa9f20c616f586c0f25144e1e947705492d52067f1395a1"
_BASELINE_DIGEST = "c4fa29808f5815273b833ed6e04f194ad2d8c5243743a4dbdce1df8a2501477d"
_TARGET_DIGEST = "eb14714831fda9c8e2323913e5d61750bdb68f216a086220e3aef1de5016d805"
_EXECUTION_DIGEST = "2c03f57025a2294aaad9c14f7abfcbca3e742d8c315bda9feec8af057c6e0425"
_HANDOFF_FINGERPRINT = "c265a6eaaf656b4ec1062c1aa4ac42a3ac03ee266cc95cbdbcc008e4290e9453"
_COMPOSITE_SEMANTIC_KEY = (
    "corp-avito|avito-public-career-catalog|1|"
    "target-accept-g1-a0700a54160d656e|sweep-1"
)
_COMPOSITE_ID = "composite-sweep-g1-468543a3e4c53e94"


class AvitoGenerationSweepStartReadinessError(RuntimeError):
    """Raised when generation-1 production sweep start is not ready."""


def _repo_path(repo_root: Path, relative_ref: str) -> Path:
    path = (repo_root / relative_ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise AvitoGenerationSweepStartReadinessError("runtime ref escapes repo root")
    return path


def _self_digest(payload: dict[str, Any]) -> None:
    digest = payload.get("payload_digest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise AvitoGenerationSweepStartReadinessError(
            "runtime payload_digest must be SHA-256"
        )
    preimage = {key: value for key, value in payload.items() if key != "payload_digest"}
    if jcs_sha256(preimage) != digest:
        raise AvitoGenerationSweepStartReadinessError("runtime payload digest mismatch")


def validate_readiness_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "readiness_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "authority_mode": "ACCEPTED_GENERATION",
        "target_authority_generation": _GENERATION,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "accepted_target_digest": _TARGET_DIGEST,
        "execution_plan_digest": _EXECUTION_DIGEST,
        "initial_baseline_manifest_digest": _BASELINE_DIGEST,
        "production_handoff_contract_fingerprint": _HANDOFF_FINGERPRINT,
        "lineage_mutation_fence_epoch": 0,
        "consumer_watermark": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "composite_sweep_sequence": 1,
        "previous_composite_sweep_id_or_NONE": None,
        "composite_sweep_semantic_key": _COMPOSITE_SEMANTIC_KEY,
        "proposed_composite_sweep_id": _COMPOSITE_ID,
        "required_route_composition": "ROOT_PLUS_OBSERVED_CATEGORY_ROUTES",
        "required_category_count": 19,
        "required_route_count": 20,
        "network_method": "GET",
        "max_requests": 20,
        "max_traversal_steps": 20,
        "timeout_seconds": 20,
        "max_retries": 0,
        "max_redirects": 0,
        "max_response_bytes": 2_000_000,
        "allowed_content_types": ["text/html"],
        "requires_credentials": False,
        "requires_session": False,
        "detail_page_traversal": False,
    }
    for field, value in expected.items():
        if anchor.get(field) != value:
            raise AvitoGenerationSweepStartReadinessError(
                f"sweep start readiness anchor {field} drifted"
            )

    expected_id = (
        "composite-sweep-g1-"
        + hashlib.sha256(_COMPOSITE_SEMANTIC_KEY.encode("utf-8")).hexdigest()[:16]
    )
    if anchor.get("proposed_composite_sweep_id") != expected_id:
        raise AvitoGenerationSweepStartReadinessError(
            "proposed composite sweep ID drifted"
        )

    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list) or not bindings:
        raise AvitoGenerationSweepStartReadinessError(
            "sweep start readiness repo bindings missing"
        )
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AvitoGenerationSweepStartReadinessError(
                "invalid sweep start readiness repo binding"
            )
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoGenerationSweepStartReadinessError(
                "sweep start readiness binding ref missing"
            )
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoGenerationSweepStartReadinessError(
                "sweep start readiness binding blob invalid"
            )
        if ref in seen:
            raise AvitoGenerationSweepStartReadinessError(
                f"duplicate sweep start readiness binding: {ref}"
            )
        seen.add(ref)
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoGenerationSweepStartReadinessError(
                f"repo binding drifted for {ref}"
            )


def validate_route_plan(
    basis: dict[str, Any],
    refresh_intent: dict[str, Any],
    anchor: dict[str, Any],
) -> list[str]:
    plan = basis.get("candidate_execution_plan")
    if not isinstance(plan, dict):
        raise AvitoGenerationSweepStartReadinessError(
            "accepted execution plan is missing"
        )
    expected_plan = {
        "root_url": anchor["root_url"],
        "required_route_composition": anchor["required_route_composition"],
        "required_category_count": anchor["required_category_count"],
        "method": anchor["network_method"],
        "allowed_hosts": anchor["allowed_hosts"],
        "max_requests": anchor["max_requests"],
        "max_traversal_steps": anchor["max_traversal_steps"],
        "timeout_seconds": anchor["timeout_seconds"],
        "max_retries": anchor["max_retries"],
        "max_redirects": anchor["max_redirects"],
        "max_response_bytes": anchor["max_response_bytes"],
        "allowed_content_types": anchor["allowed_content_types"],
        "requires_credentials": anchor["requires_credentials"],
        "requires_session": anchor["requires_session"],
        "detail_page_traversal": anchor["detail_page_traversal"],
    }
    for field, value in expected_plan.items():
        if plan.get(field) != value:
            raise AvitoGenerationSweepStartReadinessError(
                f"accepted execution plan {field} drifted"
            )
    if basis.get("expected_candidate_target_digest") != _TARGET_DIGEST:
        raise AvitoGenerationSweepStartReadinessError(
            "accepted target digest drifted"
        )
    if basis.get("expected_execution_plan_digest") != _EXECUTION_DIGEST:
        raise AvitoGenerationSweepStartReadinessError(
            "accepted execution plan digest drifted"
        )

    categories = refresh_intent.get("categories")
    if not isinstance(categories, list) or len(categories) != 19:
        raise AvitoGenerationSweepStartReadinessError(
            "declared category route count drifted"
        )
    category_urls: set[str] = set()
    for item in categories:
        if not isinstance(item, dict):
            raise AvitoGenerationSweepStartReadinessError(
                "declared category route is invalid"
            )
        url = item.get("url")
        if not isinstance(url, str) or not url:
            raise AvitoGenerationSweepStartReadinessError(
                "declared category URL is invalid"
            )
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "career.avito.com"
            or not parsed.path.startswith("/vacancies/")
            or parsed.path == "/vacancies/"
            or parsed.query
            or parsed.fragment
        ):
            raise AvitoGenerationSweepStartReadinessError(
                f"declared category URL is outside accepted scope: {url}"
            )
        category_urls.add(url)
    if len(category_urls) != 19:
        raise AvitoGenerationSweepStartReadinessError(
            "declared category routes are not unique"
        )

    root_url = anchor["root_url"]
    routes = [root_url, *sorted(category_urls)]
    if len(routes) != anchor["required_route_count"]:
        raise AvitoGenerationSweepStartReadinessError(
            "declared route cardinality drifted"
        )
    return routes


def validate_initial_baseline(
    repo_root: Path,
    event: dict[str, Any],
    anchor: dict[str, Any],
) -> None:
    baseline_ref = event.get("initial_baseline_ref")
    if baseline_ref != anchor.get("initial_baseline_ref"):
        raise AvitoGenerationSweepStartReadinessError(
            "initial baseline ref drifted"
        )
    if event.get("initial_baseline_manifest_digest") != _BASELINE_DIGEST:
        raise AvitoGenerationSweepStartReadinessError(
            "initial baseline manifest digest drifted"
        )
    baseline_path = _repo_path(repo_root, str(baseline_ref))
    if not baseline_path.is_file():
        raise AvitoGenerationSweepStartReadinessError(
            "initial baseline artifact is missing"
        )
    baseline = _load_json(baseline_path)
    if jcs_sha256(baseline) != anchor.get("initial_baseline_digest"):
        raise AvitoGenerationSweepStartReadinessError(
            "initial baseline artifact digest drifted"
        )


def build_proposed_composite_start(
    anchor: dict[str, Any],
    trust: dict[str, Any],
    routes: list[str],
) -> dict[str, Any]:
    start: dict[str, Any] = {
        "schema_version": 1,
        "start_schema_ref": "jobsync-composite-sweep-start-v1",
        "status": "PROPOSED_NOT_STARTED",
        "authority_mode": "ACCEPTED_GENERATION",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_sweep_semantic_key": _COMPOSITE_SEMANTIC_KEY,
        "composite_sweep_sequence": 1,
        "previous_composite_sweep_id_or_NONE": None,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "accepted_target_digest": _TARGET_DIGEST,
        "execution_plan_digest": _EXECUTION_DIGEST,
        "baseline_input_ref": anchor["initial_baseline_ref"],
        "baseline_input_digest": anchor["initial_baseline_digest"],
        "baseline_manifest_digest": _BASELINE_DIGEST,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "handoff_consumer_acceptance_ref": anchor[
            "production_handoff_acceptance_owner_ref"
        ],
        "production_handoff_contract_fingerprint": _HANDOFF_FINGERPRINT,
        "fresh_effective_trust_status": trust["effective_trust_status"],
        "fresh_trust_payload_digest": trust["payload_digest"],
        "required_routes": routes,
        "required_route_count": len(routes),
        "network": {
            "method": anchor["network_method"],
            "allowed_hosts": anchor["allowed_hosts"],
            "max_requests": anchor["max_requests"],
            "max_traversal_steps": anchor["max_traversal_steps"],
            "timeout_seconds": anchor["timeout_seconds"],
            "max_retries": anchor["max_retries"],
            "max_redirects": anchor["max_redirects"],
            "max_response_bytes": anchor["max_response_bytes"],
            "allowed_content_types": anchor["allowed_content_types"],
            "requires_credentials": anchor["requires_credentials"],
            "requires_session": anchor["requires_session"],
            "detail_page_traversal": anchor["detail_page_traversal"],
        },
        "started_at_or_NONE": None,
        "network_request_count": 0,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    start["payload_digest"] = jcs_sha256(start)
    return start


def evaluate_sweep_start_readiness(
    repo_root: Path,
    readiness_anchor_path: Path,
    trust_anchor_path: Path,
    apply_anchor_path: Path,
    basis_path: Path,
    candidate_contract_path: Path,
    pass_anchor_path: Path,
    target_readiness_anchor_path: Path,
    refresh_intent_path: Path,
    br_runtime_root: Path,
) -> dict[str, Any]:
    anchor = _load_json(readiness_anchor_path)
    trust_anchor = _load_json(trust_anchor_path)
    basis = _load_json(basis_path)
    refresh_intent = _load_json(refresh_intent_path)

    validate_readiness_anchor(repo_root, anchor)
    routes = validate_route_plan(basis, refresh_intent, anchor)

    trust = evaluate_generation_trust(
        repo_root,
        trust_anchor_path,
        apply_anchor_path,
        basis_path,
        candidate_contract_path,
        pass_anchor_path,
        target_readiness_anchor_path,
        br_runtime_root,
    )
    if (
        trust.get("state") != "PASS_GENERATION_EFFECTIVE_TRUST"
        or trust.get("effective_trust_status") != "TRUSTED_FOR_COVERAGE"
        or trust.get("target_authority_generation") != 1
        or trust.get("lineage_mutation_fence_epoch") != 0
    ):
        raise AvitoGenerationSweepStartReadinessError(
            "fresh generation trust is not ready for production start"
        )

    event_path = _repo_path(repo_root, str(trust_anchor["target_accept_event_ref"]))
    event = _load_json(event_path)
    _self_digest(event)
    event_expected = {
        "event_id": _TARGET_EVENT_ID,
        "payload_digest": _TARGET_EVENT_DIGEST,
        "target_authority_generation": 1,
        "accepted_target_digest": _TARGET_DIGEST,
        "execution_plan_digest": _EXECUTION_DIGEST,
        "initial_baseline_manifest_digest": _BASELINE_DIGEST,
        "lineage_mutation_fence_epoch_at_accept": 0,
        "source_global_head_event_id_or_NONE": None,
        "handoff_consumer_acceptance_ref": anchor[
            "production_handoff_acceptance_owner_ref"
        ],
    }
    for field, value in event_expected.items():
        if event.get(field) != value:
            raise AvitoGenerationSweepStartReadinessError(
                f"accepted TARGET_ACCEPT {field} drifted"
            )
    validate_initial_baseline(repo_root, event, anchor)

    proposed = build_proposed_composite_start(anchor, trust, routes)
    return {
        "schema_version": 1,
        "readiness_version": 1,
        "state": "PASS_GENERATION_SWEEP_START_READINESS",
        "sweep_start_status": "READY_NOT_STARTED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "lineage_mutation_fence_epoch": 0,
        "initial_baseline_ref": anchor["initial_baseline_ref"],
        "initial_baseline_digest": anchor["initial_baseline_digest"],
        "required_route_count": len(routes),
        "proposed_composite_sweep_id": _COMPOSITE_ID,
        "proposed_composite_sweep_digest": proposed["payload_digest"],
        "fresh_trust_payload_digest": trust["payload_digest"],
        "seed_revalidation_expires_at": trust["seed_revalidation_expires_at"],
        "successful_production_sweeps_since_accept": trust[
            "successful_production_sweeps_since_accept"
        ],
        "seed_max_successful_sweeps": trust["seed_max_successful_sweeps"],
        "network_request_count": 0,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "evaluated_at": trust["evaluated_at"],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--readiness-anchor", required=True, type=Path)
    parser.add_argument("--trust-anchor", required=True, type=Path)
    parser.add_argument("--apply-anchor", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--candidate-contract", required=True, type=Path)
    parser.add_argument("--pass-anchor", required=True, type=Path)
    parser.add_argument("--target-readiness-anchor", required=True, type=Path)
    parser.add_argument("--refresh-intent", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = evaluate_sweep_start_readiness(
            args.repo_root.resolve(),
            args.readiness_anchor.resolve(),
            args.trust_anchor.resolve(),
            args.apply_anchor.resolve(),
            args.basis.resolve(),
            args.candidate_contract.resolve(),
            args.pass_anchor.resolve(),
            args.target_readiness_anchor.resolve(),
            args.refresh_intent.resolve(),
            args.br_runtime_root.resolve(),
        )
    except AvitoGenerationTrustHold as exc:
        print(
            json.dumps(
                {
                    "state": "HOLD_GENERATION_SWEEP_START_READINESS",
                    "effective_trust_status": exc.status,
                    "reason": exc.reason,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 2
    except (RuntimeError, OSError) as exc:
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
