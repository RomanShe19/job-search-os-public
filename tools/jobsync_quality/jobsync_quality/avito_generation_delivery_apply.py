from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.avito_generation_baseline_update import (
    _apply_receipt as build_baseline_apply_receipt,
)
from jobsync_quality.avito_generation_baseline_update import (
    validate_anchor as validate_baseline_update_anchor,
)
from jobsync_quality.avito_generation_baseline_update import (
    validate_candidate_baseline,
    validate_update_event,
)
from jobsync_quality.avito_generation_production_retrieval import (
    _route_fingerprint,
    _route_paths,
    _self_digest,
    _validate_current_heads,
    _validate_route_start,
    _validate_route_terminal,
)
from jobsync_quality.avito_generation_sweep_start_apply import source_authority_lock
from jobsync_quality.avito_generation_trust import (
    _validate_seed_evidence,
    validate_generation_trust_anchor,
    validate_seed_clock,
)
from jobsync_quality.avito_production_handoff_acceptance import (
    validate_candidate_handoff_packet,
)
from jobsync_quality.avito_production_handoff_acceptance import (
    validate_contract as validate_production_handoff_contract,
)
from jobsync_quality.avito_target_accept_apply import _materialize_exact
from jobsync_quality.avito_target_accept_readiness import (
    _git_blob_sha,
    _iso,
    _load_json,
)
from jobsync_quality.avito_target_accept_readiness_v2 import (
    validate_production_handoff_receipt,
    validate_readiness_anchor_v2,
)
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_CANDIDATE = "cv-avito-public-career-catalog-20260918-v3"
_GENERATION = 1
_COMPOSITE_ID = "composite-sweep-g1-468543a3e4c53e94"
_TARGET_EVENT_ID = "target-accept-g1-a0700a54160d656e"
_TARGET_EVENT_DIGEST = "b279097ef491b513faa9f20c616f586c0f25144e1e947705492d52067f1395a1"
_BASELINE_UPDATE_ID = "baseline-update-g1-f9a29e8871492f15"
_BASELINE_UPDATE_EVENT_DIGEST = "13ba32111f675390ada149169e01409f34d667fe6cc9779c3266fc51a1ef71c2"
_BASELINE_DIGEST = "2e3c998a15a8debc4b1ebb2c6da5edcc67fa0e8acf2baeb37ac784461657cc93"
_BASELINE_APPLY_RECEIPT_DIGEST = "1168b3dea15850111d67e6078719cc5ab4a08d3bc5a039049bb061fc7f2c00d3"
_PACKET_SOURCE_DIGEST = "140b35565a940c6f0477486e3858ac69ae5d7841559babbbdbc29ba745e3771f"
_COMPOSITE_TERMINAL_DIGEST = "f5b42bb25d13498df57a2c2bca8b0d8b08ceaa256781fe871db552986b3833d5"
_PRODUCTION_HANDOFF_FINGERPRINT = "c265a6eaaf656b4ec1062c1aa4ac42a3ac03ee266cc95cbdbcc008e4290e9453"
_PRODUCTION_HANDOFF_RECEIPT_DIGEST = (
    "e652baf5ee31ee25f1243160f2e11f601137c688e37c3908182bc0683092de6d"
)
_SEED_EXPIRY = "2026-09-19T11:45:08.191549Z"
_SUCCESSFUL_SWEEPS = 1
_CONSUMER_WATERMARK = 0
_DELIVERY_SEMANTIC_KEY = f"{_SOURCE}|{_LINEAGE}|{_GENERATION}|{_COMPOSITE_ID}"
_DELIVERY_ID = (
    "delivery-g1-"
    + hashlib.sha256(f"delivery|{_DELIVERY_SEMANTIC_KEY}".encode()).hexdigest()[:16]
)
_RECORD_FIELDS = (
    "record_id",
    "source_id",
    "vacancy_id",
    "exact_url",
    "visible_title",
    "source_category",
    "identity_state",
    "qualification_state",
)

_BASELINE_UPDATE_ACCEPTANCE_REF = (
    "research/process/"
    "JOBSYNC_AVITO_V3_GENERATION1_BASELINE_UPDATE_ACCEPTANCE_2026-09-18.md"
)
_BASELINE_UPDATE_ANCHOR_REF = (
    "tools/jobsync_quality/fixtures/avito_v3_generation1_baseline_update_anchor_v1.json"
)
_BASELINE_UPDATE_MODULE_REF = (
    "tools/jobsync_quality/jobsync_quality/avito_generation_baseline_update.py"
)
_PRODUCTION_HANDOFF_OWNER_REF = (
    "research/process/JOBSYNC_AVITO_V3_PRODUCTION_HANDOFF_ACCEPTANCE_2026-09-18.md"
)
_PRODUCTION_HANDOFF_CONTRACT_REF = (
    "tools/jobsync_quality/fixtures/avito_production_handoff_contract_v1.json"
)
_PRODUCTION_HANDOFF_MODULE_REF = (
    "tools/jobsync_quality/jobsync_quality/avito_production_handoff_acceptance.py"
)
_TRUST_ANCHOR_REF = (
    "tools/jobsync_quality/fixtures/avito_v3_generation1_trust_anchor_v1.json"
)
_TRUST_MODULE_REF = "tools/jobsync_quality/jobsync_quality/avito_generation_trust.py"
_READINESS_V2_ANCHOR_REF = (
    "tools/jobsync_quality/fixtures/avito_v3_genesis_target_accept_readiness_anchor_v2.json"
)
_READINESS_V2_MODULE_REF = (
    "tools/jobsync_quality/jobsync_quality/avito_target_accept_readiness_v2.py"
)
_PLAN_REF = "research/process/JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md"
_MODULE_REF = "tools/jobsync_quality/jobsync_quality/avito_generation_delivery_apply.py"

_OBSERVATION_PACKET_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/artifacts/"
    "composite-sweep-g1-468543a3e4c53e94/observation_packet.json"
)
_COMPOSITE_START_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/starts/"
    "composite-sweep-g1-468543a3e4c53e94.json"
)
_COMPOSITE_TERMINAL_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/terminals/"
    "composite-sweep-g1-468543a3e4c53e94.json"
)
_PARENT_BASELINE_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "handoff_baseline_seed/candidate_baseline.json"
)
_BASELINE_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/baseline_updates/candidates/"
    "baseline-update-g1-f9a29e8871492f15.baseline.json"
)
_BASELINE_EVENT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/baseline_updates/events/"
    "baseline-update-g1-f9a29e8871492f15.json"
)
_BASELINE_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "generation1_baseline_update_apply_v1/baseline_update_apply_receipt.json"
)
_TARGET_EVENT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/target_transitions/"
    "corp-avito/avito-public-career-catalog/events/"
    "target-accept-g1-a0700a54160d656e.json"
)
_PRODUCTION_HANDOFF_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "production_handoff_acceptance_v1/production_handoff_acceptance_receipt.json"
)
_CANDIDATE_BASIS_REF = "tools/jobsync_quality/fixtures/avito_br_candidate_basis_v3.json"
_CANDIDATE_CONTRACT_REF = "tools/jobsync_quality/fixtures/avito_candidate_handoff_contract.json"
_CANDIDATE_PASS_ANCHOR_REF = "tools/jobsync_quality/fixtures/avito_v3_validation_pass_anchor.json"

_PACKET_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/deliveries/packets/"
    f"{_DELIVERY_ID}.packet.json"
)
_MANIFEST_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/deliveries/manifests/"
    f"{_DELIVERY_ID}.manifest.json"
)
_DELIVERY_EVENT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/deliveries/events/"
    f"{_DELIVERY_ID}.json"
)
_APPLY_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "generation1_delivery_apply_v1/delivery_apply_receipt.json"
)

_REQUIRED_BINDINGS = {
    _BASELINE_UPDATE_ACCEPTANCE_REF,
    _BASELINE_UPDATE_ANCHOR_REF,
    _BASELINE_UPDATE_MODULE_REF,
    _PRODUCTION_HANDOFF_OWNER_REF,
    _PRODUCTION_HANDOFF_CONTRACT_REF,
    _PRODUCTION_HANDOFF_MODULE_REF,
    _TRUST_ANCHOR_REF,
    _TRUST_MODULE_REF,
    _READINESS_V2_ANCHOR_REF,
    _READINESS_V2_MODULE_REF,
    _PLAN_REF,
    _MODULE_REF,
}


class AvitoGenerationDeliveryApplyError(RuntimeError):
    """Raised when generation-1 delivery cannot be applied safely."""


def _repo_path(repo_root: Path, ref: str) -> Path:
    path = (repo_root / ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise AvitoGenerationDeliveryApplyError("runtime ref escapes repo root")
    return path


def validate_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "apply_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "target_authority_generation": 1,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "composite_sweep_id": _COMPOSITE_ID,
        "observation_packet_ref": _OBSERVATION_PACKET_REF,
        "observation_packet_digest": _PACKET_SOURCE_DIGEST,
        "composite_terminal_ref": _COMPOSITE_TERMINAL_REF,
        "composite_terminal_digest": _COMPOSITE_TERMINAL_DIGEST,
        "baseline_update_id": _BASELINE_UPDATE_ID,
        "baseline_update_event_ref": _BASELINE_EVENT_REF,
        "baseline_update_event_digest": _BASELINE_UPDATE_EVENT_DIGEST,
        "authoritative_baseline_ref": _BASELINE_REF,
        "authoritative_baseline_digest": _BASELINE_DIGEST,
        "baseline_apply_receipt_ref": _BASELINE_RECEIPT_REF,
        "baseline_apply_receipt_digest": _BASELINE_APPLY_RECEIPT_DIGEST,
        "production_handoff_contract_ref": _PRODUCTION_HANDOFF_CONTRACT_REF,
        "production_handoff_contract_fingerprint": _PRODUCTION_HANDOFF_FINGERPRINT,
        "production_handoff_acceptance_ref": _PRODUCTION_HANDOFF_OWNER_REF,
        "production_handoff_receipt_ref": _PRODUCTION_HANDOFF_RECEIPT_REF,
        "production_handoff_receipt_digest": _PRODUCTION_HANDOFF_RECEIPT_DIGEST,
        "delivery_semantic_key": _DELIVERY_SEMANTIC_KEY,
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": 1,
        "delivery_packet_ref": _PACKET_REF,
        "handoff_manifest_ref": _MANIFEST_REF,
        "delivery_event_ref": _DELIVERY_EVENT_REF,
        "apply_receipt_ref": _APPLY_RECEIPT_REF,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_consumer_watermark": 0,
        "expected_observation_count": 133,
        "expected_successful_production_sweeps_since_accept": 1,
        "seed_revalidation_expires_at": _SEED_EXPIRY,
        "consumer_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
    }
    for field, wanted in expected.items():
        if anchor.get(field) != wanted:
            raise AvitoGenerationDeliveryApplyError(f"delivery anchor {field} drifted")

    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list):
        raise AvitoGenerationDeliveryApplyError("delivery repo bindings missing")
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AvitoGenerationDeliveryApplyError("invalid delivery repo binding")
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoGenerationDeliveryApplyError("delivery binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoGenerationDeliveryApplyError("delivery binding SHA invalid")
        if ref in seen:
            raise AvitoGenerationDeliveryApplyError(f"duplicate delivery binding: {ref}")
        seen.add(ref)
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoGenerationDeliveryApplyError(f"repo binding drifted for {ref}")
    if seen != _REQUIRED_BINDINGS:
        raise AvitoGenerationDeliveryApplyError("delivery repo binding set drifted")


def _validate_singleton(path: Path, label: str) -> None:
    directory = path.parent
    if not directory.exists():
        return
    if not directory.is_dir():
        raise AvitoGenerationDeliveryApplyError(f"{label} is not a directory")
    entries = sorted(directory.iterdir())
    if entries and entries != [path]:
        raise AvitoGenerationDeliveryApplyError(f"{label} contains divergent state")


def _validate_baseline_state(repo_root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    baseline_anchor = _load_json(_repo_path(repo_root, _BASELINE_UPDATE_ANCHOR_REF))
    validate_baseline_update_anchor(repo_root, baseline_anchor)
    packet = _load_json(_repo_path(repo_root, _OBSERVATION_PACKET_REF))
    parent = _load_json(_repo_path(repo_root, _PARENT_BASELINE_REF))
    baseline = _load_json(_repo_path(repo_root, _BASELINE_REF))
    event = _load_json(_repo_path(repo_root, _BASELINE_EVENT_REF))
    receipt = _load_json(_repo_path(repo_root, _BASELINE_RECEIPT_REF))

    validate_candidate_baseline(baseline, packet, parent)
    validate_update_event(event, baseline)
    expected_receipt = build_baseline_apply_receipt(event, baseline)
    if canonical_jcs_bytes(receipt) != canonical_jcs_bytes(expected_receipt):
        raise AvitoGenerationDeliveryApplyError("baseline apply receipt drifted")
    if event.get("payload_digest") != _BASELINE_UPDATE_EVENT_DIGEST:
        raise AvitoGenerationDeliveryApplyError("baseline update event digest drifted")
    if baseline.get("payload_digest") != _BASELINE_DIGEST:
        raise AvitoGenerationDeliveryApplyError("authoritative baseline digest drifted")
    if receipt.get("payload_digest") != _BASELINE_APPLY_RECEIPT_DIGEST:
        raise AvitoGenerationDeliveryApplyError("baseline apply receipt digest drifted")
    if baseline.get("stable_identity_count") != 135:
        raise AvitoGenerationDeliveryApplyError("authoritative baseline count drifted")
    if baseline.get("observed_stable_identity_count") != 133:
        raise AvitoGenerationDeliveryApplyError("observed baseline count drifted")
    if baseline.get("not_observed_carry_forward_count") != 2:
        raise AvitoGenerationDeliveryApplyError("NOT_OBSERVED carry-forward drifted")
    return packet, baseline


def _validate_completed_route_ledger(repo_root: Path, br_root: Path) -> None:
    start_event = _load_json(_repo_path(repo_root, _COMPOSITE_START_REF))
    routes = start_event.get("required_routes")
    if not isinstance(routes, list) or len(routes) != 20 or len(set(routes)) != 20:
        raise AvitoGenerationDeliveryApplyError("required route ledger drifted")

    generation_root = br_root / "accepted_generations" / _SOURCE / _LINEAGE / "1"
    route_root = generation_root / "route_runs"
    expected_streams = {route_root / _route_fingerprint(url) for url in routes}
    if not route_root.is_dir():
        raise AvitoGenerationDeliveryApplyError("route run ledger missing")
    actual_streams = {path for path in route_root.iterdir() if path.is_dir()}
    if actual_streams != expected_streams:
        raise AvitoGenerationDeliveryApplyError("route run stream set drifted")

    for ordinal, url in enumerate(routes, start=1):
        start_path, terminal_path = _route_paths(generation_root, url)
        if not start_path.is_file() or not terminal_path.is_file():
            raise AvitoGenerationDeliveryApplyError("route run is not fully terminalized")
        if sorted(start_path.parent.iterdir()) != [start_path]:
            raise AvitoGenerationDeliveryApplyError("route start stream diverged")
        if sorted(terminal_path.parent.iterdir()) != [terminal_path]:
            raise AvitoGenerationDeliveryApplyError("route terminal stream diverged")
        start = _load_json(start_path)
        terminal = _load_json(terminal_path)
        _validate_route_start(start, url, ordinal)
        _validate_route_terminal(terminal, start)

    composite_start = _repo_path(repo_root, _COMPOSITE_START_REF)
    composite_terminal = _repo_path(repo_root, _COMPOSITE_TERMINAL_REF)
    _validate_singleton(composite_start, "composite start namespace")
    _validate_singleton(composite_terminal, "composite terminal namespace")
    terminal = _load_json(composite_terminal)
    _self_digest(terminal)
    if terminal.get("payload_digest") != _COMPOSITE_TERMINAL_DIGEST:
        raise AvitoGenerationDeliveryApplyError("composite terminal digest drifted")
    if terminal.get("status") != "COMPLETE_RECONCILED":
        raise AvitoGenerationDeliveryApplyError("composite terminal is not complete")


def _validate_current_trust_and_handoff(
    repo_root: Path,
    br_root: Path,
    now: datetime,
) -> None:
    trust_anchor = _load_json(_repo_path(repo_root, _TRUST_ANCHOR_REF))
    validate_generation_trust_anchor(repo_root, trust_anchor)
    _validate_current_heads(br_root)

    target_event = _load_json(_repo_path(repo_root, _TARGET_EVENT_REF))
    _self_digest(target_event)
    if target_event.get("payload_digest") != _TARGET_EVENT_DIGEST:
        raise AvitoGenerationDeliveryApplyError("TARGET_ACCEPT digest drifted")
    expiry = validate_seed_clock(target_event, now, _SUCCESSFUL_SWEEPS)
    if _iso(expiry) != _SEED_EXPIRY:
        raise AvitoGenerationDeliveryApplyError("seed expiry drifted")

    basis = _load_json(_repo_path(repo_root, _CANDIDATE_BASIS_REF))
    candidate_contract = _load_json(_repo_path(repo_root, _CANDIDATE_CONTRACT_REF))
    pass_anchor = _load_json(_repo_path(repo_root, _CANDIDATE_PASS_ANCHOR_REF))
    readiness_anchor = _load_json(_repo_path(repo_root, _READINESS_V2_ANCHOR_REF))
    validate_readiness_anchor_v2(repo_root, basis, pass_anchor, readiness_anchor)
    evidence_expiry = _validate_seed_evidence(
        repo_root,
        candidate_contract,
        pass_anchor,
        target_event,
        now,
    )
    if evidence_expiry != expiry:
        raise AvitoGenerationDeliveryApplyError("effective trust evidence expiry drifted")

    production_contract = _load_json(_repo_path(repo_root, _PRODUCTION_HANDOFF_CONTRACT_REF))
    fingerprint = validate_production_handoff_contract(repo_root, production_contract)
    if fingerprint != _PRODUCTION_HANDOFF_FINGERPRINT:
        raise AvitoGenerationDeliveryApplyError("production handoff fingerprint drifted")
    production_receipt = _load_json(_repo_path(repo_root, _PRODUCTION_HANDOFF_RECEIPT_REF))
    validate_production_handoff_receipt(readiness_anchor, production_receipt)
    if production_receipt.get("payload_digest") != _PRODUCTION_HANDOFF_RECEIPT_DIGEST:
        raise AvitoGenerationDeliveryApplyError("production handoff receipt digest drifted")


def build_delivery_artifacts(
    observation_packet: dict[str, Any],
    production_contract: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    records = observation_packet.get("records")
    if not isinstance(records, list) or not records:
        raise AvitoGenerationDeliveryApplyError("observation packet records missing")

    projected: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            raise AvitoGenerationDeliveryApplyError("observation record is not an object")
        try:
            projection = {field: record[field] for field in _RECORD_FIELDS}
        except KeyError as exc:
            raise AvitoGenerationDeliveryApplyError(
                f"observation record missing handoff field: {exc.args[0]}"
            ) from exc
        projected.append(projection)
    projected.sort(key=lambda item: item["record_id"])

    wrapper = {
        "schema_version": 1,
        "contract_id": "avito-candidate-handoff-v1",
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "explicitly_excluded_observation_count": 0,
        "no_downstream_mutation": True,
        "received_exact_id_count": len(projected),
        "records": projected,
    }
    count, _ = validate_candidate_handoff_packet(wrapper, production_contract)
    if count != len(projected):
        raise AvitoGenerationDeliveryApplyError("handoff projection count drifted")

    packet: dict[str, Any] = {
        "schema_version": 1,
        "packet_schema_ref": production_contract["packet_schema_ref"],
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "observation_packet_digest": _PACKET_SOURCE_DIGEST,
        "baseline_update_id": _BASELINE_UPDATE_ID,
        "authoritative_baseline_digest": _BASELINE_DIGEST,
        "observation_count": len(projected),
        "explicitly_excluded_observation_count": 0,
        "records": projected,
        "proof_only": False,
    }
    packet["payload_digest"] = jcs_sha256(packet)

    mappings = [
        {
            "record_id": record["record_id"],
            "handoff_projection_digest": jcs_sha256(record),
        }
        for record in projected
    ]
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "manifest_schema_ref": "avito-production-handoff-manifest-v1",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "packet_digest": packet["payload_digest"],
        "observation_count": len(projected),
        "explicitly_excluded_observation_count": 0,
        "mappings": mappings,
    }
    manifest["payload_digest"] = jcs_sha256(manifest)
    return packet, manifest


def validate_delivery_artifacts(
    packet: dict[str, Any],
    manifest: dict[str, Any],
    observation_packet: dict[str, Any],
    production_contract: dict[str, Any],
) -> None:
    _self_digest(packet)
    _self_digest(manifest)
    expected_count = observation_packet.get("composite_unique")
    if expected_count != 133 or packet.get("observation_count") != expected_count:
        raise AvitoGenerationDeliveryApplyError("delivery packet count drifted")
    if manifest.get("observation_count") != expected_count:
        raise AvitoGenerationDeliveryApplyError("handoff manifest count drifted")
    if packet.get("explicitly_excluded_observation_count") != 0:
        raise AvitoGenerationDeliveryApplyError("delivery packet excludes observations")
    if manifest.get("explicitly_excluded_observation_count") != 0:
        raise AvitoGenerationDeliveryApplyError("handoff manifest excludes observations")
    if manifest.get("packet_digest") != packet.get("payload_digest"):
        raise AvitoGenerationDeliveryApplyError("manifest packet binding drifted")

    rebuilt_packet, rebuilt_manifest = build_delivery_artifacts(
        observation_packet,
        production_contract,
    )
    if canonical_jcs_bytes(packet) != canonical_jcs_bytes(rebuilt_packet):
        raise AvitoGenerationDeliveryApplyError("delivery packet content drifted")
    if canonical_jcs_bytes(manifest) != canonical_jcs_bytes(rebuilt_manifest):
        raise AvitoGenerationDeliveryApplyError("handoff manifest content drifted")


def build_delivery_event(
    packet: dict[str, Any],
    manifest: dict[str, Any],
    applied_at: datetime,
) -> dict[str, Any]:
    if applied_at.tzinfo is None or applied_at.utcoffset() is None:
        raise AvitoGenerationDeliveryApplyError("applied_at must be timezone-aware")
    fencing_token = hashlib.sha256(
        (
            f"{_DELIVERY_SEMANTIC_KEY}|0|{_TARGET_EVENT_DIGEST}|"
            f"{_BASELINE_UPDATE_EVENT_DIGEST}"
        ).encode()
    ).hexdigest()
    event: dict[str, Any] = {
        "schema_version": 1,
        "delivery_schema_ref": "jobsync-delivery-event-v1",
        "delivery_id": _DELIVERY_ID,
        "semantic_key": _DELIVERY_SEMANTIC_KEY,
        "delivery_sequence": 1,
        "previous_delivery_id_or_NONE": None,
        "expected_previous_delivery_digest_or_NONE": None,
        "status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_sweep_ref": _COMPOSITE_TERMINAL_REF,
        "composite_sweep_digest": _COMPOSITE_TERMINAL_DIGEST,
        "packet_ref": _PACKET_REF,
        "packet_digest": packet["payload_digest"],
        "handoff_manifest_ref": _MANIFEST_REF,
        "handoff_manifest_digest": manifest["payload_digest"],
        "authoritative_baseline_ref": _BASELINE_REF,
        "authoritative_baseline_digest": _BASELINE_DIGEST,
        "baseline_update_event_ref": _BASELINE_EVENT_REF,
        "baseline_update_event_digest": _BASELINE_UPDATE_EVENT_DIGEST,
        "handoff_consumer_acceptance_ref": _PRODUCTION_HANDOFF_OWNER_REF,
        "handoff_contract_fingerprint": _PRODUCTION_HANDOFF_FINGERPRINT,
        "handoff_acceptance_receipt_digest": _PRODUCTION_HANDOFF_RECEIPT_DIGEST,
        "effective_trust_status_at_delivery": "TRUSTED_FOR_COVERAGE",
        "successful_production_sweeps_since_accept": 1,
        "expected_consumer_watermark": 0,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "lease_or_fencing_token": fencing_token,
        "applied_at": _iso(applied_at),
        "production_delivery_mutation_count": 1,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def validate_delivery_event(
    event: dict[str, Any],
    packet: dict[str, Any],
    manifest: dict[str, Any],
) -> None:
    _self_digest(event)
    expected = {
        "delivery_schema_ref": "jobsync-delivery-event-v1",
        "delivery_id": _DELIVERY_ID,
        "semantic_key": _DELIVERY_SEMANTIC_KEY,
        "delivery_sequence": 1,
        "previous_delivery_id_or_NONE": None,
        "expected_previous_delivery_digest_or_NONE": None,
        "status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_sweep_ref": _COMPOSITE_TERMINAL_REF,
        "composite_sweep_digest": _COMPOSITE_TERMINAL_DIGEST,
        "packet_ref": _PACKET_REF,
        "packet_digest": packet["payload_digest"],
        "handoff_manifest_ref": _MANIFEST_REF,
        "handoff_manifest_digest": manifest["payload_digest"],
        "authoritative_baseline_ref": _BASELINE_REF,
        "authoritative_baseline_digest": _BASELINE_DIGEST,
        "baseline_update_event_ref": _BASELINE_EVENT_REF,
        "baseline_update_event_digest": _BASELINE_UPDATE_EVENT_DIGEST,
        "handoff_consumer_acceptance_ref": _PRODUCTION_HANDOFF_OWNER_REF,
        "handoff_contract_fingerprint": _PRODUCTION_HANDOFF_FINGERPRINT,
        "handoff_acceptance_receipt_digest": _PRODUCTION_HANDOFF_RECEIPT_DIGEST,
        "effective_trust_status_at_delivery": "TRUSTED_FOR_COVERAGE",
        "successful_production_sweeps_since_accept": 1,
        "expected_consumer_watermark": 0,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "production_delivery_mutation_count": 1,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    for field, wanted in expected.items():
        if event.get(field) != wanted:
            raise AvitoGenerationDeliveryApplyError(f"delivery event {field} drifted")
    token = event.get("lease_or_fencing_token")
    if not isinstance(token, str) or len(token) != 64:
        raise AvitoGenerationDeliveryApplyError("delivery fencing token invalid")


def _build_receipt(
    event: dict[str, Any],
    packet: dict[str, Any],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "apply_version": 1,
        "state": "PASS_GENERATION_DELIVERY_APPLY",
        "delivery_status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "delivery_id": _DELIVERY_ID,
        "delivery_semantic_key": _DELIVERY_SEMANTIC_KEY,
        "delivery_sequence": 1,
        "delivery_event_ref": _DELIVERY_EVENT_REF,
        "delivery_event_digest": event["payload_digest"],
        "delivery_packet_ref": _PACKET_REF,
        "delivery_packet_digest": packet["payload_digest"],
        "handoff_manifest_ref": _MANIFEST_REF,
        "handoff_manifest_digest": manifest["payload_digest"],
        "observation_count": packet["observation_count"],
        "authoritative_baseline_ref": _BASELINE_REF,
        "authoritative_baseline_digest": _BASELINE_DIGEST,
        "effective_trust_status_at_delivery": "TRUSTED_FOR_COVERAGE",
        "lineage_mutation_fence_epoch": 0,
        "consumer_watermark": 0,
        "coverage_authority": True,
        "consumer_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "production_delivery_mutation_count": 1,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "readback_confirmed": True,
        "applied_at": event["applied_at"],
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    return receipt


def evaluate_and_apply(
    repo_root: Path,
    anchor_path: Path,
    br_root: Path,
    apply: bool,
) -> dict[str, Any]:
    anchor = _load_json(anchor_path)
    validate_anchor(repo_root, anchor)
    observation_packet, _baseline = _validate_baseline_state(repo_root)
    if observation_packet.get("payload_digest") != _PACKET_SOURCE_DIGEST:
        raise AvitoGenerationDeliveryApplyError("observation packet digest drifted")

    production_contract = _load_json(_repo_path(repo_root, _PRODUCTION_HANDOFF_CONTRACT_REF))
    packet, manifest = build_delivery_artifacts(observation_packet, production_contract)
    validate_delivery_artifacts(packet, manifest, observation_packet, production_contract)
    if packet["observation_count"] != anchor["expected_observation_count"]:
        raise AvitoGenerationDeliveryApplyError("delivery observation count drifted")

    packet_path = _repo_path(repo_root, _PACKET_REF)
    manifest_path = _repo_path(repo_root, _MANIFEST_REF)
    event_path = _repo_path(repo_root, _DELIVERY_EVENT_REF)
    receipt_path = _repo_path(repo_root, _APPLY_RECEIPT_REF)
    for path, label in (
        (packet_path, "delivery packet namespace"),
        (manifest_path, "handoff manifest namespace"),
        (event_path, "delivery event namespace"),
    ):
        _validate_singleton(path, label)

    if event_path.is_file():
        if not packet_path.is_file() or not manifest_path.is_file():
            raise AvitoGenerationDeliveryApplyError("delivery event exists without packet/manifest")
        observed_packet = _load_json(packet_path)
        observed_manifest = _load_json(manifest_path)
        validate_delivery_artifacts(
            observed_packet,
            observed_manifest,
            observation_packet,
            production_contract,
        )
        if canonical_jcs_bytes(observed_packet) != canonical_jcs_bytes(packet):
            raise AvitoGenerationDeliveryApplyError("delivery packet replay drifted")
        if canonical_jcs_bytes(observed_manifest) != canonical_jcs_bytes(manifest):
            raise AvitoGenerationDeliveryApplyError("handoff manifest replay drifted")
        event = _load_json(event_path)
        validate_delivery_event(event, observed_packet, observed_manifest)
        receipt = _build_receipt(event, observed_packet, observed_manifest)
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
            "delivery_status": "READY_NOT_APPLIED",
            "delivery_id": _DELIVERY_ID,
            "delivery_packet_digest": packet["payload_digest"],
            "handoff_manifest_digest": manifest["payload_digest"],
            "observation_count": packet["observation_count"],
            "consumer_mutation_count": 0,
            "source_sweep_log_mutation_count": 0,
            "external_write_count": 0,
        }

    with source_authority_lock(br_root):
        current = datetime.now(UTC)
        _validate_current_trust_and_handoff(repo_root, br_root, current)
        _validate_baseline_state(repo_root)
        _validate_completed_route_ledger(repo_root, br_root)
        for path, label in (
            (packet_path, "delivery packet namespace"),
            (manifest_path, "handoff manifest namespace"),
            (event_path, "delivery event namespace"),
        ):
            _validate_singleton(path, label)

        _materialize_exact(packet_path, packet)
        readback_packet = _load_json(packet_path)
        _materialize_exact(manifest_path, manifest)
        readback_manifest = _load_json(manifest_path)
        validate_delivery_artifacts(
            readback_packet,
            readback_manifest,
            observation_packet,
            production_contract,
        )

        event = build_delivery_event(readback_packet, readback_manifest, current)
        validate_delivery_event(event, readback_packet, readback_manifest)
        _materialize_exact(event_path, event)
        readback_event = _load_json(event_path)
        validate_delivery_event(readback_event, readback_packet, readback_manifest)
        if readback_event.get("payload_digest") != event["payload_digest"]:
            raise AvitoGenerationDeliveryApplyError("delivery event exact read-back failed")
        receipt = _build_receipt(readback_event, readback_packet, readback_manifest)
        _materialize_exact(receipt_path, receipt)

    return {
        **receipt,
        "execution_result": "APPLIED",
        "apply_receipt_path": str(receipt_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--anchor", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_apply(
            args.repo_root.resolve(),
            args.anchor.resolve(),
            args.br_runtime_root.resolve(),
            args.apply,
        )
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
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
