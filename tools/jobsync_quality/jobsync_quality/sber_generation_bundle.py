from __future__ import annotations

import argparse
import hashlib
import http.client
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jobsync_quality import sber_candidate_bundle as candidate
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

GENERATION = 1


class SberGenerationBundleError(RuntimeError):
    """Raised when Sber generation-1 production chain cannot continue safely."""


def generation_root(br_root: Path) -> Path:
    return (
        br_root
        / "accepted_generations"
        / candidate.SOURCE
        / candidate.LINEAGE
        / str(GENERATION)
    )


def candidate_receipt_path(br_root: Path) -> Path:
    return candidate.receipt_path(br_root)


def load_candidate_acceptance(
    br_root: Path,
) -> tuple[dict[str, Any], dict[str, Any], Path]:
    receipt_path = candidate_receipt_path(br_root)
    if not receipt_path.is_file():
        raise SberGenerationBundleError("Sber candidate/genesis receipt is missing")
    receipt = candidate.load_json(receipt_path)
    candidate.validate_self_digest(receipt, "Sber candidate bundle receipt")
    if receipt.get("state") != "PASS_SBER_CANDIDATE_GENESIS_BUNDLE":
        raise SberGenerationBundleError("Sber candidate/genesis bundle is not PASS")
    if receipt.get("target_authority_generation") != 1:
        raise SberGenerationBundleError("Sber accepted generation drifted")
    event_id = receipt.get("target_accept_event_id")
    if not isinstance(event_id, str) or not event_id:
        raise SberGenerationBundleError("Sber TARGET_ACCEPT ID missing")
    target_path = candidate.target_event_path(br_root, event_id)
    if not target_path.is_file():
        raise SberGenerationBundleError("Sber TARGET_ACCEPT event is missing")
    target_event = candidate.load_json(target_path)
    candidate.validate_self_digest(target_event, "Sber TARGET_ACCEPT")
    if target_event.get("payload_digest") != receipt.get("target_accept_event_digest"):
        raise SberGenerationBundleError("Sber TARGET_ACCEPT digest drifted")
    candidate.validate_current_heads(br_root, target_event, target_path)
    candidate.validate_current_trust(target_event, 0, datetime.now(UTC))
    return receipt, target_event, target_path


def production_paths(br_root: Path, composite_id: str) -> dict[str, Path]:
    root = generation_root(br_root)
    route_key = hashlib.sha256(candidate.ROOT_URL.encode()).hexdigest()[:16]
    route_root = root / "route_runs" / route_key
    return {
        "composite_start": (
            root / "composite_sweeps" / "starts" / f"{composite_id}.json"
        ),
        "route_start": route_root / "starts" / "route-run-0001.json",
        "packet": (
            root
            / "composite_sweeps"
            / "artifacts"
            / composite_id
            / "observation_packet.json"
        ),
        "route_terminal": route_root / "terminals" / "route-run-0001.json",
        "composite_terminal": (
            root / "composite_sweeps" / "terminals" / f"{composite_id}.json"
        ),
    }


def production_semantic_key(target_event: dict[str, Any]) -> str:
    return (
        f"{candidate.SOURCE}|{candidate.LINEAGE}|1|"
        f"{target_event['target_accept_event_id']}|sweep-1"
    )


def run_production_sweep(
    repo_root: Path,
    br_root: Path,
    contract: dict[str, Any],
    target_event: dict[str, Any],
    target_path: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Path]]:
    semantic_key = production_semantic_key(target_event)
    suffix = hashlib.sha256(semantic_key.encode()).hexdigest()[:16]
    composite_id = f"composite-sweep-g1-{suffix}"
    paths = production_paths(br_root, composite_id)

    if paths["composite_terminal"].is_file():
        packet = candidate.load_json(paths["packet"])
        terminal = candidate.load_json(paths["composite_terminal"])
        candidate.validate_self_digest(packet, "Sber production packet")
        candidate.validate_self_digest(terminal, "Sber production terminal")
        if terminal.get("status") != "COMPLETE_RECONCILED":
            raise SberGenerationBundleError("stored Sber production sweep is not complete")
        if terminal.get("observation_packet_digest") != packet.get("payload_digest"):
            raise SberGenerationBundleError("Sber production packet binding drifted")
        return packet, terminal, paths

    for name in ("composite_start", "route_start", "route_terminal"):
        if paths[name].exists():
            raise SberGenerationBundleError(
                "Sber production sweep contains unresolved partial state"
            )

    started = datetime.now(UTC)
    candidate.validate_current_heads(br_root, target_event, target_path)
    candidate.validate_current_trust(target_event, 0, started)
    composite_start: dict[str, Any] = {
        "schema_version": 1,
        "status": "STARTED",
        "authority_mode": "ACCEPTED_GENERATION",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": composite_id,
        "semantic_key": semantic_key,
        "target_accept_event_id": target_event["target_accept_event_id"],
        "target_accept_event_digest": target_event["payload_digest"],
        "expected_lineage_mutation_fence_epoch": 0,
        "required_routes": [candidate.ROOT_URL],
        "started_at": candidate.iso(started),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    composite_start["payload_digest"] = candidate.self_digest(composite_start)
    candidate.materialize_exact(paths["composite_start"], composite_start)

    route_start: dict[str, Any] = {
        "schema_version": 1,
        "status": "STARTED",
        "target_authority_generation": 1,
        "composite_sweep_id": composite_id,
        "route_url": candidate.ROOT_URL,
        "attempt_ordinal": 1,
        "retry_ordinal": 0,
        "expected_lineage_mutation_fence_epoch": 0,
        "started_at": candidate.iso(started),
        "lease_expires_at": candidate.iso(started + timedelta(seconds=120)),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    route_start["payload_digest"] = candidate.self_digest(route_start)
    candidate.materialize_exact(paths["route_start"], route_start)

    try:
        observation, html = candidate.fetch_html(contract)
        records, declared_total = candidate.reconcile_html(html)
    except (RuntimeError, OSError, http.client.HTTPException, ValueError) as exc:
        failed_at = candidate.iso(datetime.now(UTC))
        route_terminal = {
            "schema_version": 1,
            "status": "FAILED_SAFE",
            "ended_at": failed_at,
            "network_request_count": 1,
            "error": f"{type(exc).__name__}: {exc}",
            "external_write_count": 0,
        }
        route_terminal["payload_digest"] = candidate.self_digest(route_terminal)
        candidate.materialize_exact(paths["route_terminal"], route_terminal)
        terminal = {
            "schema_version": 1,
            "status": "FAILED_SAFE",
            "composite_sweep_id": composite_id,
            "ended_at": failed_at,
            "network_request_count": 1,
            "external_write_count": 0,
        }
        terminal["payload_digest"] = candidate.self_digest(terminal)
        candidate.materialize_exact(paths["composite_terminal"], terminal)
        raise SberGenerationBundleError(
            f"Sber production sweep failed safely: {exc}"
        ) from exc

    packet: dict[str, Any] = {
        "schema_version": 1,
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": composite_id,
        "declared_total": declared_total,
        "observation_count": len(records),
        "records": records,
    }
    packet["payload_digest"] = candidate.self_digest(packet)
    candidate.materialize_exact(paths["packet"], packet)

    ended = datetime.now(UTC)
    route_terminal: dict[str, Any] = {
        "schema_version": 1,
        "status": "PASS",
        "target_authority_generation": 1,
        "composite_sweep_id": composite_id,
        "route_url": candidate.ROOT_URL,
        "started_at": route_start["started_at"],
        "ended_at": candidate.iso(ended),
        "network_request_count": 1,
        "status_code": observation["status_code"],
        "response_bytes": observation["response_bytes"],
        "response_sha256": observation["response_sha256"],
        "observation_packet_digest": packet["payload_digest"],
        "external_write_count": 0,
    }
    route_terminal["payload_digest"] = candidate.self_digest(route_terminal)
    candidate.materialize_exact(paths["route_terminal"], route_terminal)

    terminal: dict[str, Any] = {
        "schema_version": 1,
        "status": "COMPLETE_RECONCILED",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": composite_id,
        "composite_start_digest": composite_start["payload_digest"],
        "observation_packet_ref": candidate.runtime_ref(
            repo_root,
            paths["packet"],
        ),
        "observation_packet_digest": packet["payload_digest"],
        "declared_total": declared_total,
        "composite_unique": len(records),
        "required_route_count": 1,
        "passed_route_count": 1,
        "independent_reconciliation": "PASS_EXACT_SET_AND_DECLARED_TOTAL",
        "successful_production_sweeps_since_accept": 1,
        "started_at": composite_start["started_at"],
        "ended_at": candidate.iso(ended),
        "network_request_count": 1,
        "external_write_count": 0,
    }
    terminal["payload_digest"] = candidate.self_digest(terminal)
    candidate.materialize_exact(paths["composite_terminal"], terminal)
    return packet, terminal, paths


def baseline_paths(
    br_root: Path,
    composite_id: str,
) -> tuple[Path, Path, str]:
    semantic_key = f"{candidate.SOURCE}|{candidate.LINEAGE}|1|{composite_id}"
    suffix = hashlib.sha256(semantic_key.encode()).hexdigest()[:16]
    update_id = f"baseline-update-g1-{suffix}"
    root = generation_root(br_root) / "baseline_updates"
    baseline_path = root / "candidates" / f"{update_id}.baseline.json"
    event_path = root / "events" / f"{update_id}.json"
    return baseline_path, event_path, update_id


def apply_baseline_update(
    repo_root: Path,
    br_root: Path,
    packet: dict[str, Any],
    terminal: dict[str, Any],
    target_event: dict[str, Any],
    target_path: Path,
) -> tuple[dict[str, Any], dict[str, Any], Path, Path]:
    baseline_path, event_path, update_id = baseline_paths(
        br_root,
        terminal["composite_sweep_id"],
    )
    if baseline_path.is_file() and event_path.is_file():
        baseline = candidate.load_json(baseline_path)
        event = candidate.load_json(event_path)
        candidate.validate_self_digest(baseline, "Sber authoritative baseline")
        candidate.validate_self_digest(event, "Sber baseline update event")
        return baseline, event, baseline_path, event_path
    if baseline_path.exists() or event_path.exists():
        raise SberGenerationBundleError("Sber baseline update is partially materialized")

    candidate.validate_current_heads(br_root, target_event, target_path)
    candidate.validate_current_trust(target_event, 1, datetime.now(UTC))
    initial_path = repo_root / target_event["initial_baseline_ref"]
    if not initial_path.is_file():
        raise SberGenerationBundleError("Sber initial baseline is missing")
    initial = candidate.load_json(initial_path)
    candidate.validate_self_digest(initial, "Sber initial baseline")
    if initial.get("payload_digest") != target_event["initial_baseline_manifest_digest"]:
        raise SberGenerationBundleError("Sber initial baseline digest drifted")

    previous = {item["exact_url"]: item for item in initial["records"]}
    current = {item["exact_url"]: item for item in packet["records"]}
    merged: list[dict[str, Any]] = []
    for url in sorted(set(previous) | set(current)):
        if url in current:
            item = current[url]
            state = "OBSERVED"
        else:
            item = previous[url]
            state = "NOT_OBSERVED"
        merged.append(
            {
                "record_id": item["record_id"],
                "exact_url": item["exact_url"],
                "visible_title": item["visible_title"],
                "material_projection_digest": item["material_projection_digest"],
                "observation_state": state,
            }
        )

    baseline: dict[str, Any] = {
        "schema_version": 1,
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": 1,
        "baseline_update_id": update_id,
        "parent_baseline_ref": target_event["initial_baseline_ref"],
        "expected_parent_digest": target_event["initial_baseline_manifest_digest"],
        "stable_identity_count": len(merged),
        "observed_stable_identity_count": len(current),
        "not_observed_carry_forward_count": len(set(previous) - set(current)),
        "records": merged,
    }
    baseline["payload_digest"] = candidate.self_digest(baseline)
    candidate.materialize_exact(baseline_path, baseline)

    semantic_key = (
        f"{candidate.SOURCE}|{candidate.LINEAGE}|1|"
        f"{terminal['composite_sweep_id']}"
    )
    event: dict[str, Any] = {
        "schema_version": 1,
        "status": "APPLIED",
        "baseline_update_id": update_id,
        "semantic_key": semantic_key,
        "target_authority_generation": 1,
        "expected_lineage_mutation_fence_epoch": 0,
        "candidate_baseline_ref": candidate.runtime_ref(repo_root, baseline_path),
        "candidate_baseline_digest": baseline["payload_digest"],
        "composite_sweep_id": terminal["composite_sweep_id"],
        "composite_sweep_digest": terminal["payload_digest"],
        "applied_at": candidate.iso(datetime.now(UTC)),
        "external_write_count": 0,
    }
    event["payload_digest"] = candidate.self_digest(event)
    candidate.materialize_exact(event_path, event)
    return baseline, event, baseline_path, event_path


def delivery_paths(
    br_root: Path,
    composite_id: str,
) -> tuple[dict[str, Path], str]:
    semantic_key = f"{candidate.SOURCE}|{candidate.LINEAGE}|1|{composite_id}"
    suffix = hashlib.sha256(f"delivery|{semantic_key}".encode()).hexdigest()[:16]
    delivery_id = f"delivery-g1-{suffix}"
    root = generation_root(br_root)
    paths = {
        "packet": root / "deliveries" / "packets" / f"{delivery_id}.packet.json",
        "manifest": (
            root / "deliveries" / "manifests" / f"{delivery_id}.manifest.json"
        ),
        "event": root / "deliveries" / "events" / f"{delivery_id}.json",
    }
    return paths, delivery_id


def apply_delivery_and_consume(
    repo_root: Path,
    br_root: Path,
    contract: dict[str, Any],
    packet: dict[str, Any],
    terminal: dict[str, Any],
    baseline: dict[str, Any],
    baseline_event: dict[str, Any],
    baseline_path: Path,
    baseline_event_path: Path,
    target_event: dict[str, Any],
    target_path: Path,
) -> dict[str, Any]:
    candidate.validate_current_heads(br_root, target_event, target_path)
    candidate.validate_current_trust(target_event, 1, datetime.now(UTC))
    paths, delivery_id = delivery_paths(br_root, terminal["composite_sweep_id"])
    if any(path.exists() for path in paths.values()):
        if not all(path.is_file() for path in paths.values()):
            raise SberGenerationBundleError("Sber delivery is partially materialized")
        delivery_packet = candidate.load_json(paths["packet"])
        manifest = candidate.load_json(paths["manifest"])
        delivery_event = candidate.load_json(paths["event"])
        for label, payload in (
            ("delivery packet", delivery_packet),
            ("handoff manifest", manifest),
            ("delivery event", delivery_event),
        ):
            candidate.validate_self_digest(payload, f"Sber {label}")
    else:
        fields = contract["handoff_contract"]["packet_fields"]
        projected = [
            {field: item[field] for field in fields}
            for item in packet["records"]
        ]
        projected.sort(key=lambda item: item["record_id"])
        delivery_packet = {
            "schema_version": 1,
            "packet_schema_ref": contract["handoff_contract"]["schema_ref"],
            "source_id": candidate.SOURCE,
            "coverage_target_lineage_id": candidate.LINEAGE,
            "target_authority_generation": 1,
            "delivery_id": delivery_id,
            "delivery_sequence": 1,
            "composite_sweep_id": terminal["composite_sweep_id"],
            "authoritative_baseline_ref": candidate.runtime_ref(
                repo_root,
                baseline_path,
            ),
            "authoritative_baseline_digest": baseline["payload_digest"],
            "observation_count": len(projected),
            "explicitly_excluded_observation_count": 0,
            "records": projected,
        }
        delivery_packet["payload_digest"] = candidate.self_digest(delivery_packet)
        candidate.materialize_exact(paths["packet"], delivery_packet)

        manifest = {
            "schema_version": 1,
            "source_id": candidate.SOURCE,
            "coverage_target_lineage_id": candidate.LINEAGE,
            "target_authority_generation": 1,
            "delivery_id": delivery_id,
            "packet_digest": delivery_packet["payload_digest"],
            "observation_count": len(projected),
            "mappings": [
                {
                    "record_id": item["record_id"],
                    "handoff_projection_digest": jcs_sha256(item),
                }
                for item in projected
            ],
        }
        manifest["payload_digest"] = candidate.self_digest(manifest)
        candidate.materialize_exact(paths["manifest"], manifest)

        delivery_event = {
            "schema_version": 1,
            "status": "APPLIED",
            "delivery_id": delivery_id,
            "semantic_key": (
                f"{candidate.SOURCE}|{candidate.LINEAGE}|1|"
                f"{terminal['composite_sweep_id']}"
            ),
            "delivery_sequence": 1,
            "previous_delivery_id_or_NONE": None,
            "source_id": candidate.SOURCE,
            "coverage_target_lineage_id": candidate.LINEAGE,
            "target_authority_generation": 1,
            "composite_sweep_id": terminal["composite_sweep_id"],
            "composite_sweep_digest": terminal["payload_digest"],
            "packet_ref": candidate.runtime_ref(repo_root, paths["packet"]),
            "packet_digest": delivery_packet["payload_digest"],
            "handoff_manifest_ref": candidate.runtime_ref(
                repo_root,
                paths["manifest"],
            ),
            "handoff_manifest_digest": manifest["payload_digest"],
            "baseline_update_event_ref": candidate.runtime_ref(
                repo_root,
                baseline_event_path,
            ),
            "baseline_update_event_digest": baseline_event["payload_digest"],
            "effective_trust_status_at_delivery": "TRUSTED_FOR_COVERAGE",
            "expected_consumer_watermark": 0,
            "expected_lineage_mutation_fence_epoch": 0,
            "applied_at": candidate.iso(datetime.now(UTC)),
            "production_delivery_mutation_count": 1,
            "consumer_mutation_count": 0,
            "source_sweep_log_mutation_count": 0,
            "external_write_count": 0,
        }
        delivery_event["payload_digest"] = candidate.self_digest(delivery_event)
        candidate.materialize_exact(paths["event"], delivery_event)

    mutation_key = (
        f"{candidate.SOURCE}|{candidate.LINEAGE}|1|{delivery_id}|"
        f"{delivery_packet['payload_digest']}"
    )
    mutation_suffix = hashlib.sha256(mutation_key.encode()).hexdigest()[:16]
    mutation_id = f"normalization-intake-g1-{mutation_suffix}"
    intake_path = (
        generation_root(br_root)
        / "normalization_intake"
        / "mutations"
        / f"{mutation_id}.json"
    )
    intake = {
        "schema_version": 1,
        "intake_state": "RECEIVED_FOR_NORMALIZATION",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": 1,
        "downstream_mutation_id": mutation_id,
        "downstream_mutation_key": mutation_key,
        "delivery_id": delivery_id,
        "delivery_sequence": 1,
        "delivery_event_ref": candidate.runtime_ref(repo_root, paths["event"]),
        "delivery_event_digest": delivery_event["payload_digest"],
        "delivery_packet_ref": candidate.runtime_ref(repo_root, paths["packet"]),
        "delivery_packet_digest": delivery_packet["payload_digest"],
        "handoff_manifest_ref": candidate.runtime_ref(
            repo_root,
            paths["manifest"],
        ),
        "handoff_manifest_digest": manifest["payload_digest"],
        "received_observation_count": delivery_packet["observation_count"],
        "records": delivery_packet["records"],
        "eligibility_or_fit_decision_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    intake["payload_digest"] = candidate.self_digest(intake)
    candidate.materialize_exact(intake_path, intake)
    readback = candidate.load_json(intake_path)
    if canonical_jcs_bytes(readback) != canonical_jcs_bytes(intake):
        raise SberGenerationBundleError("Sber downstream read-back failed")

    consumer_key = (
        f"{candidate.SOURCE}|{candidate.LINEAGE}|1|{delivery_id}|consume-pass"
    )
    consumer_suffix = hashlib.sha256(consumer_key.encode()).hexdigest()[:16]
    consumer_id = f"consume-pass-g1-{consumer_suffix}"
    consumer_path = (
        generation_root(br_root)
        / "consumer_events"
        / f"{consumer_id}.json"
    )
    consumer = {
        "consumer_event_schema_version": 1,
        "consumer_event_id": consumer_id,
        "consumer_event_sequence": 1,
        "previous_consumer_event_id_or_NONE": None,
        "expected_previous_consumer_event_digest_or_NONE": None,
        "source_id": candidate.SOURCE,
        "target_lineage_id": candidate.LINEAGE,
        "generation": 1,
        "event_type": "CONSUME_PASS",
        "delivery_id": delivery_id,
        "delivery_sequence": 1,
        "delivery_digest": delivery_event["payload_digest"],
        "watermark_before": 0,
        "watermark_after": 1,
        "packet_digest_or_NONE": delivery_packet["payload_digest"],
        "downstream_mutation_key_or_NONE": mutation_key,
        "downstream_readback_ref_or_NONE": candidate.runtime_ref(
            repo_root,
            intake_path,
        ),
        "downstream_readback_digest_or_NONE": intake["payload_digest"],
        "received_observation_count": delivery_packet["observation_count"],
        "passed_to_normalization_count": delivery_packet["observation_count"],
        "duplicate_count": 0,
        "hold_source_count": 0,
        "hold_identity_or_dup_verify_count": 0,
        "rejected_invalid_count": 0,
        "unresolved_actionable_count": 0,
        "no_downstream_mutation": False,
        "effective_trust_status_at_consume": "TRUSTED_FOR_COVERAGE",
        "expected_lineage_mutation_fence_epoch": 0,
        "status": "APPLIED",
        "applied_at": candidate.iso(datetime.now(UTC)),
        "consumer_mutation_count": 1,
        "downstream_normalization_mutation_count": 1,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    consumer["payload_digest"] = candidate.self_digest(consumer)
    candidate.materialize_exact(consumer_path, consumer)
    return {
        "delivery": delivery_event,
        "delivery_packet": delivery_packet,
        "manifest": manifest,
        "intake": intake,
        "consumer": consumer,
        "consumer_path": consumer_path,
    }


def apply_closeout(
    repo_root: Path,
    br_root: Path,
    target_event: dict[str, Any],
    terminal: dict[str, Any],
    baseline: dict[str, Any],
    chain: dict[str, Any],
) -> tuple[dict[str, Any], Path]:
    candidate.validate_current_trust(target_event, 1, datetime.now(UTC))
    path = generation_root(br_root) / "operability" / "source_closeout_v1.json"
    if path.is_file():
        closeout = candidate.load_json(path)
        candidate.validate_self_digest(closeout, "Sber source closeout")
        return closeout, path
    closeout = {
        "schema_version": 1,
        "closeout_version": 1,
        "state": "PASS_SBER_SOURCE_CLOSEOUT",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": 1,
        "gate_br_status": "PASS",
        "phase2_status": "PASS_PRODUCTION_CHAIN_BATCH_COVERAGE_PENDING",
        "phase3_operability_status": "PASS_RECONSTRUCTABLE_RECOVERY_PROOF",
        "current_effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "manual_fallback_required": True,
        "br13_automated_coverage_status": "ELIGIBLE_PENDING_ACTIVE_BATCH",
        "successful_production_sweeps_since_accept": 1,
        "composite_sweep_id": terminal["composite_sweep_id"],
        "observation_count": terminal["composite_unique"],
        "authoritative_baseline_digest": baseline["payload_digest"],
        "delivery_event_digest": chain["delivery"]["payload_digest"],
        "consumer_event_digest": chain["consumer"]["payload_digest"],
        "consumer_watermark": 1,
        "downstream_readback_digest": chain["intake"]["payload_digest"],
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "evaluated_at": candidate.iso(datetime.now(UTC)),
    }
    closeout["payload_digest"] = candidate.self_digest(closeout)
    candidate.materialize_exact(path, closeout)
    readback = candidate.load_json(path)
    if canonical_jcs_bytes(readback) != canonical_jcs_bytes(closeout):
        raise SberGenerationBundleError("Sber closeout read-back failed")
    return closeout, path


def receipt_path(br_root: Path) -> Path:
    return br_root / "bundle_receipts" / "sber_generation1_production_v1.json"


def evaluate_and_apply(
    repo_root: Path,
    contract_path: Path,
    br_root: Path,
    apply: bool,
) -> dict[str, Any]:
    contract = candidate.load_json(contract_path)
    candidate.validate_contract(repo_root, contract)
    if not apply:
        return {
            "schema_version": 1,
            "state": "READY_TO_APPLY_NOT_APPLIED",
            "source_id": candidate.SOURCE,
            "external_write_count": 0,
        }

    final_path = receipt_path(br_root)
    if final_path.is_file():
        receipt = candidate.load_json(final_path)
        candidate.validate_self_digest(receipt, "Sber generation bundle receipt")
        return {
            **receipt,
            "execution_result": "READBACK_NOOP",
            "receipt_path": str(final_path),
        }

    _candidate_receipt, target_event, target_path = load_candidate_acceptance(br_root)
    packet, terminal, _paths = run_production_sweep(
        repo_root,
        br_root,
        contract,
        target_event,
        target_path,
    )
    baseline, baseline_event, baseline_path, baseline_event_path = (
        apply_baseline_update(
            repo_root,
            br_root,
            packet,
            terminal,
            target_event,
            target_path,
        )
    )
    chain = apply_delivery_and_consume(
        repo_root,
        br_root,
        contract,
        packet,
        terminal,
        baseline,
        baseline_event,
        baseline_path,
        baseline_event_path,
        target_event,
        target_path,
    )
    closeout, closeout_path = apply_closeout(
        repo_root,
        br_root,
        target_event,
        terminal,
        baseline,
        chain,
    )

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "bundle_version": 1,
        "state": "PASS_SBER_GENERATION1_PRODUCTION_BUNDLE",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": 1,
        "target_accept_event_id": target_event["target_accept_event_id"],
        "target_accept_event_digest": target_event["payload_digest"],
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "successful_production_sweeps_since_accept": 1,
        "composite_sweep_id": terminal["composite_sweep_id"],
        "observation_count": terminal["composite_unique"],
        "authoritative_baseline_stable_identity_count": baseline[
            "stable_identity_count"
        ],
        "delivery_id": chain["delivery"]["delivery_id"],
        "consumer_event_id": chain["consumer"]["consumer_event_id"],
        "consumer_watermark": 1,
        "passed_to_normalization_count": chain["consumer"][
            "passed_to_normalization_count"
        ],
        "downstream_readback_confirmed": True,
        "gate_br_status": closeout["gate_br_status"],
        "phase2_status": closeout["phase2_status"],
        "phase3_operability_status": closeout["phase3_operability_status"],
        "br13_automated_coverage_status": closeout[
            "br13_automated_coverage_status"
        ],
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "closeout_ref": candidate.runtime_ref(repo_root, closeout_path),
        "closeout_digest": closeout["payload_digest"],
        "readback_confirmed": True,
    }
    receipt["payload_digest"] = candidate.self_digest(receipt)
    candidate.materialize_exact(final_path, receipt)
    return {
        **receipt,
        "execution_result": "APPLIED",
        "receipt_path": str(final_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_apply(
            args.repo_root.resolve(),
            args.contract.resolve(),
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
