from __future__ import annotations

import argparse
import json
import os
import tempfile
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.avito_generation_sweep_start_readiness import (
    evaluate_sweep_start_readiness,
    validate_readiness_anchor,
    validate_route_plan,
)
from jobsync_quality.avito_generation_trust import AvitoGenerationTrustHold
from jobsync_quality.avito_target_accept_apply import (
    _materialize_exact,
    source_authority_lock,
)
from jobsync_quality.avito_target_accept_readiness import (
    _git_blob_sha,
    _iso,
    _load_json,
    _parse_timestamp,
    _relative_runtime_ref,
)
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_CANDIDATE = "cv-avito-public-career-catalog-20260918-v3"
_GENERATION = 1
_TARGET_EVENT_ID = "target-accept-g1-a0700a54160d656e"
_TARGET_EVENT_DIGEST = "b279097ef491b513faa9f20c616f586c0f25144e1e947705492d52067f1395a1"
_TARGET_DIGEST = "eb14714831fda9c8e2323913e5d61750bdb68f216a086220e3aef1de5016d805"
_EXECUTION_DIGEST = "2c03f57025a2294aaad9c14f7abfcbca3e742d8c315bda9feec8af057c6e0425"
_BASELINE_DIGEST = "c4fa29808f5815273b833ed6e04f194ad2d8c5243743a4dbdce1df8a2501477d"
_HANDOFF_FINGERPRINT = "c265a6eaaf656b4ec1062c1aa4ac42a3ac03ee266cc95cbdbcc008e4290e9453"
_COMPOSITE_KEY = (
    "corp-avito|avito-public-career-catalog|1|"
    "target-accept-g1-a0700a54160d656e|sweep-1"
)
_COMPOSITE_ID = "composite-sweep-g1-468543a3e4c53e94"
_LOCK_CONTRACT = "SOURCE_AUTHORITY_FILE_LOCK_V1"
_READINESS_ACCEPTANCE = (
    "research/process/"
    "JOBSYNC_AVITO_V3_GENERATION1_SWEEP_START_READINESS_ACCEPTANCE_2026-09-18.md"
)
_READINESS_ANCHOR_REF = (
    "tools/jobsync_quality/fixtures/"
    "avito_v3_generation1_sweep_start_readiness_anchor_v1.json"
)
_READINESS_MODULE_REF = (
    "tools/jobsync_quality/jobsync_quality/avito_generation_sweep_start_readiness.py"
)
_INITIAL_BASELINE_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "handoff_baseline_seed/candidate_baseline.json"
)
_HANDOFF_OWNER = (
    "research/process/JOBSYNC_AVITO_V3_PRODUCTION_HANDOFF_ACCEPTANCE_2026-09-18.md"
)
_COMPOSITE_EVENT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/starts/"
    "composite-sweep-g1-468543a3e4c53e94.json"
)
_APPLY_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "generation1_composite_start_apply_v1/composite_start_apply_receipt.json"
)
_REQUIRED_BINDINGS = {
    _READINESS_ACCEPTANCE,
    "research/process/JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md",
    _READINESS_ANCHOR_REF,
    _READINESS_MODULE_REF,
    "tools/jobsync_quality/fixtures/avito_v3_generation1_trust_anchor_v1.json",
    "tools/jobsync_quality/fixtures/avito_br_candidate_basis_v3.json",
    "tools/jobsync_quality/fixtures/avito_candidate_refresh_intent.json",
}


class AvitoGenerationCompositeStartApplyError(RuntimeError):
    """Raised when a generation-1 composite start cannot be safely appended."""


def _self_digest(payload: dict[str, Any]) -> None:
    digest = payload.get("payload_digest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise AvitoGenerationCompositeStartApplyError("payload_digest must be SHA-256")
    preimage = {key: value for key, value in payload.items() if key != "payload_digest"}
    if jcs_sha256(preimage) != digest:
        raise AvitoGenerationCompositeStartApplyError("payload_digest mismatch")


def _network_contract(readiness_anchor: dict[str, Any]) -> dict[str, Any]:
    return {
        "method": readiness_anchor["network_method"],
        "allowed_hosts": readiness_anchor["allowed_hosts"],
        "max_requests": readiness_anchor["max_requests"],
        "max_traversal_steps": readiness_anchor["max_traversal_steps"],
        "timeout_seconds": readiness_anchor["timeout_seconds"],
        "max_retries": readiness_anchor["max_retries"],
        "max_redirects": readiness_anchor["max_redirects"],
        "max_response_bytes": readiness_anchor["max_response_bytes"],
        "allowed_content_types": readiness_anchor["allowed_content_types"],
        "requires_credentials": readiness_anchor["requires_credentials"],
        "requires_session": readiness_anchor["requires_session"],
        "detail_page_traversal": readiness_anchor["detail_page_traversal"],
    }


def validate_apply_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "apply_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "authority_mode": "ACCEPTED_GENERATION",
        "target_authority_generation": _GENERATION,
        "readiness_acceptance_ref": _READINESS_ACCEPTANCE,
        "readiness_acceptance_blob_sha": "a6cf39f2442d79e8555be2b2b683973cae7665e8",
        "readiness_anchor_ref": _READINESS_ANCHOR_REF,
        "readiness_anchor_blob_sha": "110c63146475dd3768ee638f8b0ff086a84149a1",
        "readiness_module_ref": _READINESS_MODULE_REF,
        "readiness_module_blob_sha": "8b6804b42ae568eb093796e3fc71ae2714b568bc",
        "accepted_readiness_tested_head": "19a6d9763200c47e8d624618f545094680f26c1e",
        "accepted_readiness_state": "PASS_GENERATION_SWEEP_START_READINESS",
        "accepted_sweep_start_status": "READY_NOT_STARTED",
        "accepted_readiness_proposed_composite_digest": (
            "4625c8d8f4d4d63dc73272c1a03c3cb54871d65d81518a65b5dfdb524a77453c"
        ),
        "accepted_readiness_fresh_trust_digest": (
            "2142855af046ec1fcc5b32bd36ba7e3ad4299aab199be413d1f71c6892aa4f9d"
        ),
        "accepted_readiness_evaluated_at": "2026-09-18T14:40:18.229419Z",
        "composite_sweep_semantic_key": _COMPOSITE_KEY,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_sweep_sequence": 1,
        "previous_composite_sweep_id_or_NONE": None,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "accepted_target_digest": _TARGET_DIGEST,
        "execution_plan_digest": _EXECUTION_DIGEST,
        "initial_baseline_ref": _INITIAL_BASELINE_REF,
        "initial_baseline_digest": _BASELINE_DIGEST,
        "production_handoff_acceptance_owner_ref": _HANDOFF_OWNER,
        "production_handoff_contract_fingerprint": _HANDOFF_FINGERPRINT,
        "lineage_mutation_fence_epoch": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "generation_runtime_namespace": (
            "accepted_generations/corp-avito/avito-public-career-catalog/1"
        ),
        "composite_start_namespace": (
            "accepted_generations/corp-avito/avito-public-career-catalog/1/"
            "composite_sweeps/starts"
        ),
        "composite_start_event_ref": _COMPOSITE_EVENT_REF,
        "apply_receipt_ref": _APPLY_RECEIPT_REF,
        "serialization_contract": _LOCK_CONTRACT,
        "expected_network_request_count_at_start": 0,
        "expected_production_delivery_mutation_count": 0,
        "expected_consumer_mutation_count": 0,
        "expected_source_sweep_log_mutation_count": 0,
        "expected_external_write_count": 0,
    }
    for field, value in expected.items():
        if anchor.get(field) != value:
            raise AvitoGenerationCompositeStartApplyError(
                f"composite start apply anchor {field} drifted"
            )

    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list):
        raise AvitoGenerationCompositeStartApplyError("apply anchor repo bindings missing")
    refs = {item.get("ref") for item in bindings if isinstance(item, dict)}
    if refs != _REQUIRED_BINDINGS:
        raise AvitoGenerationCompositeStartApplyError(
            "apply anchor repo binding set drifted"
        )
    for item in bindings:
        if not isinstance(item, dict):
            raise AvitoGenerationCompositeStartApplyError("invalid apply anchor repo binding")
        ref = item.get("ref")
        blob = item.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoGenerationCompositeStartApplyError("apply anchor binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoGenerationCompositeStartApplyError(
                "apply anchor binding blob SHA invalid"
            )
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoGenerationCompositeStartApplyError(
                f"repo binding drifted for {ref}"
            )


def validate_fresh_readiness(anchor: dict[str, Any], fresh: dict[str, Any]) -> None:
    expected = {
        "state": "PASS_GENERATION_SWEEP_START_READINESS",
        "sweep_start_status": "READY_NOT_STARTED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "lineage_mutation_fence_epoch": 0,
        "initial_baseline_ref": anchor["initial_baseline_ref"],
        "initial_baseline_digest": _BASELINE_DIGEST,
        "required_route_count": 20,
        "proposed_composite_sweep_id": _COMPOSITE_ID,
        "successful_production_sweeps_since_accept": 0,
        "seed_max_successful_sweeps": 1,
        "network_request_count": 0,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    for field, value in expected.items():
        if fresh.get(field) != value:
            raise AvitoGenerationCompositeStartApplyError(
                f"fresh sweep-start readiness {field} drifted"
            )
    for field in ("proposed_composite_sweep_digest", "fresh_trust_payload_digest"):
        value = fresh.get(field)
        if not isinstance(value, str) or len(value) != 64:
            raise AvitoGenerationCompositeStartApplyError(
                f"fresh sweep-start readiness {field} is invalid"
            )
    evaluated_at = _parse_timestamp(
        fresh.get("evaluated_at"),
        "sweep_start_readiness.evaluated_at",
    )
    expires_at = _parse_timestamp(
        fresh.get("seed_revalidation_expires_at"),
        "sweep_start_readiness.seed_revalidation_expires_at",
    )
    if evaluated_at >= expires_at:
        raise AvitoGenerationCompositeStartApplyError(
            "fresh sweep-start readiness is already expired"
        )


def build_started_event(
    anchor: dict[str, Any],
    readiness_anchor: dict[str, Any],
    fresh: dict[str, Any],
    routes: list[str],
    started_at: datetime,
) -> dict[str, Any]:
    if started_at.tzinfo is None or started_at.utcoffset() is None:
        raise AvitoGenerationCompositeStartApplyError("started_at must be timezone-aware")
    validate_fresh_readiness(anchor, fresh)
    event: dict[str, Any] = {
        "schema_version": 1,
        "start_schema_ref": "jobsync-composite-sweep-start-v1",
        "status": "STARTED",
        "authority_mode": "ACCEPTED_GENERATION",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_sweep_semantic_key": _COMPOSITE_KEY,
        "composite_sweep_sequence": 1,
        "previous_composite_sweep_id_or_NONE": None,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "accepted_target_digest": _TARGET_DIGEST,
        "execution_plan_digest": _EXECUTION_DIGEST,
        "baseline_input_ref": _INITIAL_BASELINE_REF,
        "baseline_input_digest": _BASELINE_DIGEST,
        "baseline_manifest_digest": _BASELINE_DIGEST,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "handoff_consumer_acceptance_ref": _HANDOFF_OWNER,
        "production_handoff_contract_fingerprint": _HANDOFF_FINGERPRINT,
        "readiness_acceptance_ref": _READINESS_ACCEPTANCE,
        "start_proposal_payload_digest": fresh["proposed_composite_sweep_digest"],
        "fresh_trust_payload_digest": fresh["fresh_trust_payload_digest"],
        "fresh_readiness_evaluated_at": fresh["evaluated_at"],
        "seed_revalidation_expires_at": fresh["seed_revalidation_expires_at"],
        "successful_production_sweeps_since_accept": 0,
        "seed_max_successful_sweeps": 1,
        "required_routes": routes,
        "required_route_count": len(routes),
        "network": _network_contract(readiness_anchor),
        "coverage_authority_at_start": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "started_at": _iso(started_at),
        "network_request_count": 0,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "serialization_contract": _LOCK_CONTRACT,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def validate_started_event(
    anchor: dict[str, Any],
    readiness_anchor: dict[str, Any],
    event: dict[str, Any],
    routes: list[str],
) -> None:
    _self_digest(event)
    expected = {
        "schema_version": 1,
        "start_schema_ref": "jobsync-composite-sweep-start-v1",
        "status": "STARTED",
        "authority_mode": "ACCEPTED_GENERATION",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_sweep_semantic_key": _COMPOSITE_KEY,
        "composite_sweep_sequence": 1,
        "previous_composite_sweep_id_or_NONE": None,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "accepted_target_digest": _TARGET_DIGEST,
        "execution_plan_digest": _EXECUTION_DIGEST,
        "baseline_input_ref": _INITIAL_BASELINE_REF,
        "baseline_input_digest": _BASELINE_DIGEST,
        "baseline_manifest_digest": _BASELINE_DIGEST,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "handoff_consumer_acceptance_ref": _HANDOFF_OWNER,
        "production_handoff_contract_fingerprint": _HANDOFF_FINGERPRINT,
        "readiness_acceptance_ref": _READINESS_ACCEPTANCE,
        "successful_production_sweeps_since_accept": 0,
        "seed_max_successful_sweeps": 1,
        "required_routes": routes,
        "required_route_count": 20,
        "network": _network_contract(readiness_anchor),
        "coverage_authority_at_start": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "network_request_count": 0,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "serialization_contract": _LOCK_CONTRACT,
    }
    for field, value in expected.items():
        if event.get(field) != value:
            raise AvitoGenerationCompositeStartApplyError(
                f"APPLIED composite start {field} drifted"
            )
    for field in ("start_proposal_payload_digest", "fresh_trust_payload_digest"):
        value = event.get(field)
        if not isinstance(value, str) or len(value) != 64:
            raise AvitoGenerationCompositeStartApplyError(
                f"APPLIED composite start {field} is invalid"
            )
    evaluated_at = _parse_timestamp(
        event.get("fresh_readiness_evaluated_at"),
        "composite_start.fresh_readiness_evaluated_at",
    )
    started_at = _parse_timestamp(event.get("started_at"), "composite_start.started_at")
    expires_at = _parse_timestamp(
        event.get("seed_revalidation_expires_at"),
        "composite_start.seed_revalidation_expires_at",
    )
    if started_at < evaluated_at:
        raise AvitoGenerationCompositeStartApplyError(
            "composite start precedes fresh readiness evaluation"
        )
    if started_at >= expires_at:
        raise AvitoGenerationCompositeStartApplyError(
            "composite start occurred after seed revalidation expiry"
        )


def _assert_empty_namespace(path: Path, label: str) -> None:
    if not path.exists():
        return
    if not path.is_dir():
        raise AvitoGenerationCompositeStartApplyError(f"{label} is not a directory")
    if any(path.iterdir()):
        raise AvitoGenerationCompositeStartApplyError(f"{label} is not empty")


def _validate_commit_heads(br_runtime_root: Path, anchor: dict[str, Any]) -> None:
    source_global = br_runtime_root / "source_global" / _SOURCE / "events"
    _assert_empty_namespace(source_global, "source-global blocker namespace")

    cutover = br_runtime_root / "cutovers" / _SOURCE / _LINEAGE / "events"
    _assert_empty_namespace(cutover, "cutover namespace")

    target_dir = br_runtime_root / "target_transitions" / _SOURCE / _LINEAGE / "events"
    target_path = target_dir / f"{_TARGET_EVENT_ID}.json"
    if not target_dir.is_dir() or sorted(target_dir.iterdir()) != [target_path]:
        raise AvitoGenerationCompositeStartApplyError(
            "target-transition head changed before composite start commit"
        )
    target_event = _load_json(target_path)
    _self_digest(target_event)
    if target_event.get("payload_digest") != _TARGET_EVENT_DIGEST:
        raise AvitoGenerationCompositeStartApplyError(
            "TARGET_ACCEPT digest changed before composite start commit"
        )

    generation_root = br_runtime_root / str(anchor["generation_runtime_namespace"])
    _assert_empty_namespace(generation_root, "generation runtime namespace")


def _validate_start_namespace(start_dir: Path, event_path: Path) -> None:
    if not start_dir.is_dir() or sorted(start_dir.iterdir()) != [event_path]:
        raise AvitoGenerationCompositeStartApplyError(
            "composite start namespace contains divergent state"
        )


def commit_start(start_dir: Path, event: dict[str, Any]) -> str:
    event_path = start_dir / f"{event['composite_sweep_id']}.json"
    if start_dir.exists() and not start_dir.is_dir():
        raise AvitoGenerationCompositeStartApplyError(
            "composite start namespace is not a directory"
        )
    if start_dir.exists():
        entries = list(start_dir.iterdir())
        if entries:
            if len(entries) != 1 or entries[0] != event_path or not event_path.is_file():
                raise AvitoGenerationCompositeStartApplyError(
                    "composite start namespace is not sequence-1 clean"
                )
            if canonical_jcs_bytes(_load_json(event_path)) != canonical_jcs_bytes(event):
                raise AvitoGenerationCompositeStartApplyError(
                    "same composite start ID has conflicting payload"
                )
            return "REPLAY_NOOP"

    staging_dir = start_dir.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    staged: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f"{event['composite_sweep_id']}.",
            suffix=".tmp",
            dir=staging_dir,
            delete=False,
        ) as handle:
            staged = Path(handle.name)
            json.dump(event, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        start_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.link(staged, event_path)
        except FileExistsError:
            if canonical_jcs_bytes(_load_json(event_path)) != canonical_jcs_bytes(event):
                raise AvitoGenerationCompositeStartApplyError(
                    "same composite start ID has conflicting payload"
                ) from None
            return "REPLAY_NOOP"
        if canonical_jcs_bytes(_load_json(event_path)) != canonical_jcs_bytes(event):
            raise AvitoGenerationCompositeStartApplyError(
                "composite start exact read-back failed"
            )
        return "APPLIED"
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
        with suppress(OSError):
            staging_dir.rmdir()


def _apply_receipt(
    anchor: dict[str, Any],
    event: dict[str, Any],
    event_ref: str,
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "apply_version": 1,
        "state": "PASS_GENERATION_COMPOSITE_START_APPLY",
        "composite_start_status": "STARTED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_sweep_semantic_key": _COMPOSITE_KEY,
        "composite_start_event_ref": event_ref,
        "composite_start_event_digest": event["payload_digest"],
        "start_proposal_payload_digest": event["start_proposal_payload_digest"],
        "fresh_trust_payload_digest": event["fresh_trust_payload_digest"],
        "fresh_readiness_evaluated_at": event["fresh_readiness_evaluated_at"],
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "lineage_mutation_fence_epoch": 0,
        "coverage_authority": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "network_request_count": 0,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "local_generation_ledger_append_count": 1,
        "started_at": event["started_at"],
        "readback_confirmed": True,
        "readiness_acceptance_ref": _READINESS_ACCEPTANCE,
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    return receipt


def evaluate_and_apply(
    repo_root: Path,
    apply_anchor_path: Path,
    readiness_anchor_path: Path,
    trust_anchor_path: Path,
    target_apply_anchor_path: Path,
    basis_path: Path,
    candidate_contract_path: Path,
    pass_anchor_path: Path,
    target_readiness_anchor_path: Path,
    refresh_intent_path: Path,
    br_runtime_root: Path,
    apply: bool,
) -> dict[str, Any]:
    anchor = _load_json(apply_anchor_path)
    readiness_anchor = _load_json(readiness_anchor_path)
    basis = _load_json(basis_path)
    refresh_intent = _load_json(refresh_intent_path)
    validate_apply_anchor(repo_root, anchor)
    validate_readiness_anchor(repo_root, readiness_anchor)
    routes = validate_route_plan(basis, refresh_intent, readiness_anchor)

    event_path = repo_root / _COMPOSITE_EVENT_REF
    start_dir = br_runtime_root / str(anchor["composite_start_namespace"])
    receipt_path = repo_root / _APPLY_RECEIPT_REF

    if event_path.is_file():
        with source_authority_lock(br_runtime_root):
            event = _load_json(event_path)
            _validate_start_namespace(start_dir, event_path)
            validate_started_event(anchor, readiness_anchor, event, routes)
            receipt = _apply_receipt(
                anchor,
                event,
                _relative_runtime_ref(repo_root, event_path),
            )
            _materialize_exact(receipt_path, receipt)
        return {
            **receipt,
            "execution_result": "REPLAY_NOOP",
            "apply_receipt_path": str(receipt_path),
        }

    if not apply:
        return {
            "schema_version": 1,
            "state": "READY_TO_APPLY_NOT_APPLIED",
            "composite_start_status": "READY_NOT_STARTED",
            "composite_sweep_id": _COMPOSITE_ID,
            "target_authority_generation": _GENERATION,
            "network_request_count": 0,
            "external_write_count": 0,
        }

    with source_authority_lock(br_runtime_root):
        if event_path.is_file():
            event = _load_json(event_path)
            _validate_start_namespace(start_dir, event_path)
            validate_started_event(anchor, readiness_anchor, event, routes)
            result = "REPLAY_NOOP"
        else:
            fresh = evaluate_sweep_start_readiness(
                repo_root,
                readiness_anchor_path,
                trust_anchor_path,
                target_apply_anchor_path,
                basis_path,
                candidate_contract_path,
                pass_anchor_path,
                target_readiness_anchor_path,
                refresh_intent_path,
                br_runtime_root,
            )
            validate_fresh_readiness(anchor, fresh)
            started_at = datetime.now(UTC)
            expiry = _parse_timestamp(
                fresh["seed_revalidation_expires_at"],
                "sweep_start_readiness.seed_revalidation_expires_at",
            )
            if started_at >= expiry:
                raise AvitoGenerationCompositeStartApplyError(
                    "seed revalidation expired before composite start commit"
                )
            _validate_commit_heads(br_runtime_root, anchor)
            event = build_started_event(
                anchor,
                readiness_anchor,
                fresh,
                routes,
                started_at,
            )
            validate_started_event(anchor, readiness_anchor, event, routes)
            result = commit_start(start_dir, event)

        readback = _load_json(event_path)
        validate_started_event(anchor, readiness_anchor, readback, routes)
        if readback["payload_digest"] != event["payload_digest"]:
            raise AvitoGenerationCompositeStartApplyError(
                "composite start read-back digest mismatch"
            )
        receipt = _apply_receipt(
            anchor,
            readback,
            _relative_runtime_ref(repo_root, event_path),
        )
        _materialize_exact(receipt_path, receipt)

    return {
        **receipt,
        "execution_result": result,
        "apply_receipt_path": str(receipt_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--apply-anchor", required=True, type=Path)
    parser.add_argument("--readiness-anchor", required=True, type=Path)
    parser.add_argument("--trust-anchor", required=True, type=Path)
    parser.add_argument("--target-apply-anchor", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--candidate-contract", required=True, type=Path)
    parser.add_argument("--pass-anchor", required=True, type=Path)
    parser.add_argument("--target-readiness-anchor", required=True, type=Path)
    parser.add_argument("--refresh-intent", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_apply(
            args.repo_root.resolve(),
            args.apply_anchor.resolve(),
            args.readiness_anchor.resolve(),
            args.trust_anchor.resolve(),
            args.target_apply_anchor.resolve(),
            args.basis.resolve(),
            args.candidate_contract.resolve(),
            args.pass_anchor.resolve(),
            args.target_readiness_anchor.resolve(),
            args.refresh_intent.resolve(),
            args.br_runtime_root.resolve(),
            args.apply,
        )
    except AvitoGenerationTrustHold as exc:
        print(
            json.dumps(
                {
                    "state": "HOLD_GENERATION_COMPOSITE_START_APPLY",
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
