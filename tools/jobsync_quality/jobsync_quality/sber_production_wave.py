from __future__ import annotations

import argparse
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality import sber_candidate_bundle as candidate
from jobsync_quality import sber_generation_bundle as generation
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256


class SberProductionWaveError(RuntimeError):
    """Raised when the accelerated Sber production wave cannot continue safely."""


@contextmanager
def source_authority_lock(br_root: Path) -> Iterator[None]:
    """Serialize source-local authority mutations for the Sber lineage."""
    lock_dir = br_root / "authority_locks" / candidate.SOURCE
    lock_dir.mkdir(parents=True, exist_ok=True)
    handle = (lock_dir / "authority.lock").open("a+b")
    locked = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise SberProductionWaveError(
                "Sber source authority serialization lock is busy"
            ) from exc
        yield
    finally:
        try:
            if locked:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _records_by_url(packet: dict[str, Any], label: str) -> dict[str, dict[str, Any]]:
    records = packet.get("records")
    if not isinstance(records, list) or not records:
        raise SberProductionWaveError(f"{label} records must be non-empty")
    observed_count = packet.get("observation_count")
    declared_total = packet.get("declared_total")
    if observed_count != len(records) or declared_total != len(records):
        raise SberProductionWaveError(f"{label} accounting drifted")
    by_url: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict):
            raise SberProductionWaveError(f"{label} record is not an object")
        exact_url = record.get("exact_url")
        digest = record.get("material_projection_digest")
        if not isinstance(exact_url, str) or not exact_url:
            raise SberProductionWaveError(f"{label} exact URL missing")
        if not isinstance(digest, str) or len(digest) != 64:
            raise SberProductionWaveError(f"{label} material projection digest missing")
        if exact_url in by_url:
            raise SberProductionWaveError(f"{label} duplicate exact URL")
        by_url[exact_url] = record
    return by_url


def validate_shadow_stability(
    first_packet: dict[str, Any],
    second_packet: dict[str, Any],
) -> None:
    """Require the two counted candidate windows to describe one stable basis."""
    for label, packet in (("shadow-1", first_packet), ("shadow-2", second_packet)):
        if packet.get("source_id") != candidate.SOURCE:
            raise SberProductionWaveError(f"{label} source drifted")
        if packet.get("coverage_target_lineage_id") != candidate.LINEAGE:
            raise SberProductionWaveError(f"{label} lineage drifted")
        if packet.get("candidate_validation_id") != candidate.CANDIDATE_ID:
            raise SberProductionWaveError(f"{label} candidate ID drifted")

    first = _records_by_url(first_packet, "shadow-1")
    second = _records_by_url(second_packet, "shadow-2")
    if set(first) != set(second):
        raise SberProductionWaveError(
            "Sber counted shadow identity set changed between windows"
        )
    changed = {
        url
        for url in first
        if first[url]["material_projection_digest"]
        != second[url]["material_projection_digest"]
    }
    if changed:
        raise SberProductionWaveError(
            "Sber counted shadow material projection changed between windows"
        )


def validate_candidate_start_current(
    repo_root: Path,
    contract_path: Path,
    contract: dict[str, Any],
    start: dict[str, Any],
) -> None:
    candidate.validate_self_digest(start, "Sber candidate start")
    expected = {
        "candidate_validation_id": candidate.CANDIDATE_ID,
        "candidate_validation_basis_digest": jcs_sha256(contract),
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "candidate_target_ref": candidate.runtime_ref(repo_root, contract_path),
        "candidate_target_digest": jcs_sha256(contract["target"]),
        "base_target_authority_generation": 0,
        "base_current_target_ref_or_NONE": None,
        "base_current_baseline_ref_or_NONE": None,
        "base_current_baseline_digest_or_NONE": None,
        "candidate_execution_plan_ref": candidate.runtime_ref(repo_root, contract_path),
        "candidate_execution_plan_digest": jcs_sha256(contract["execution_plan"]),
        "authority_mode": "CANDIDATE_VALIDATION",
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
    }
    for field, value in expected.items():
        if start.get(field) != value:
            raise SberProductionWaveError(f"Sber candidate start {field} drifted")


def validate_candidate_artifacts_current(
    repo_root: Path,
    br_root: Path,
    second_packet: dict[str, Any],
    second_terminal: dict[str, Any],
    artifacts: dict[str, dict[str, Any]],
) -> None:
    paths = candidate.artifact_paths(br_root)
    for name in ("baseline", "handoff", "revalidation", "coverage", "value", "event"):
        payload = artifacts[name]
        candidate.validate_self_digest(payload, f"Sber candidate {name}")

    expected_records = [
        {
            "record_id": item["record_id"],
            "exact_url": item["exact_url"],
            "visible_title": item["visible_title"],
            "material_projection_digest": item["material_projection_digest"],
        }
        for item in second_packet["records"]
    ]
    if artifacts["baseline"].get("records") != expected_records:
        raise SberProductionWaveError("Sber candidate baseline differs from shadow-2")
    if artifacts["baseline"].get("stable_identity_count") != len(expected_records):
        raise SberProductionWaveError("Sber candidate baseline cardinality drifted")

    handoff = artifacts["handoff"]
    if handoff.get("observation_count") != len(expected_records):
        raise SberProductionWaveError("Sber handoff cardinality drifted")
    if handoff.get("explicitly_excluded_observation_count") != 0:
        raise SberProductionWaveError("Sber handoff unexpectedly excludes observations")
    if handoff.get("downstream_mutation_count") != 0:
        raise SberProductionWaveError("Sber candidate handoff mutated downstream")

    revalidation = artifacts["revalidation"]
    if revalidation.get("status") != "PASS":
        raise SberProductionWaveError("Sber candidate revalidation is not PASS")
    if revalidation.get("anchor_shadow_terminal_digest") != second_terminal.get(
        "payload_digest"
    ):
        raise SberProductionWaveError("Sber revalidation shadow binding drifted")
    if revalidation.get("observation_count") != len(expected_records):
        raise SberProductionWaveError("Sber revalidation cardinality drifted")

    coverage = artifacts["coverage"]
    if coverage.get("status") != "PASS_FULL_TARGET_RECONCILIATION":
        raise SberProductionWaveError("Sber coverage reconciliation is not PASS")
    if coverage.get("exact_identity_count") != len(expected_records):
        raise SberProductionWaveError("Sber coverage cardinality drifted")
    if coverage.get("shadow_window_count") != 2:
        raise SberProductionWaveError("Sber coverage shadow count drifted")

    event = artifacts["event"]
    if event.get("event_type") != "VALIDATION_PASS":
        raise SberProductionWaveError("Sber candidate event is not VALIDATION_PASS")
    if event.get("coverage_authority") is not False:
        raise SberProductionWaveError("Sber candidate event pre-grants coverage authority")
    expected_refs = {
        "candidate_baseline_ref_or_NONE": candidate.runtime_ref(repo_root, paths["baseline"]),
        "candidate_revalidation_ref_or_NONE": candidate.runtime_ref(
            repo_root, paths["revalidation"]
        ),
        "candidate_handoff_validation_ref_or_NONE": candidate.runtime_ref(
            repo_root, paths["handoff"]
        ),
        "value_evidence_ref_or_NONE": candidate.runtime_ref(repo_root, paths["value"]),
        "coverage_reconciliation_ref_or_NONE": candidate.runtime_ref(
            repo_root, paths["coverage"]
        ),
    }
    for field, value in expected_refs.items():
        if event.get(field) != value:
            raise SberProductionWaveError(f"Sber candidate event {field} drifted")
    if event.get("candidate_baseline_digest_or_NONE") != artifacts["baseline"].get(
        "payload_digest"
    ):
        raise SberProductionWaveError("Sber candidate event baseline digest drifted")


def validate_target_accept_current(
    repo_root: Path,
    br_root: Path,
    contract: dict[str, Any],
    artifacts: dict[str, dict[str, Any]],
    event: dict[str, Any],
    event_path: Path,
) -> None:
    candidate.validate_self_digest(event, "Sber TARGET_ACCEPT")
    semantic_key = (
        f"{candidate.SOURCE}|{candidate.LINEAGE}|{candidate.CANDIDATE_ID}|GENESIS|1"
    )
    paths = candidate.artifact_paths(br_root)
    expected = {
        "event_type": "TARGET_ACCEPT",
        "status": "APPLIED",
        "semantic_key": semantic_key,
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "candidate_validation_id": candidate.CANDIDATE_ID,
        "accepted_target_ref": candidate.CONTRACT_REF,
        "accepted_target_digest": jcs_sha256(contract["target"]),
        "target_authority_generation": 1,
        "latest_validation_pass_ref": candidate.runtime_ref(repo_root, paths["event"]),
        "latest_validation_pass_digest": artifacts["event"]["payload_digest"],
        "cutover_terminal_ref_or_GENESIS": "GENESIS",
        "lineage_mutation_fence_epoch_at_accept": 0,
        "initial_baseline_ref": candidate.runtime_ref(repo_root, paths["baseline"]),
        "initial_baseline_manifest_digest": artifacts["baseline"]["payload_digest"],
        "initial_baseline_source": "CANDIDATE_BOOTSTRAP",
        "execution_plan_ref": candidate.CONTRACT_REF,
        "execution_plan_digest": jcs_sha256(contract["execution_plan"]),
        "handoff_consumer_acceptance_ref": candidate.runtime_ref(
            repo_root, paths["handoff"]
        ),
        "handoff_fingerprint": artifacts["handoff"]["handoff_fingerprint"],
        "seed_candidate_revalidation_ref_or_NONE": candidate.runtime_ref(
            repo_root, paths["revalidation"]
        ),
        "seed_shadow_evidence_refs": artifacts["event"]["candidate_shadow_evidence_refs"],
        "seed_validation_expires_at_or_NONE": artifacts["revalidation"]["expires_at"],
        "seed_max_successful_sweeps_or_NONE": 1,
        "value_evidence_ref": candidate.runtime_ref(repo_root, paths["value"]),
        "coverage_reconciliation_ref": candidate.runtime_ref(repo_root, paths["coverage"]),
        "coverage_authority": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "external_write_count": 0,
    }
    for field, value in expected.items():
        if event.get(field) != value:
            raise SberProductionWaveError(f"Sber TARGET_ACCEPT {field} drifted")
    if event_path != candidate.target_event_path(br_root, event["target_accept_event_id"]):
        raise SberProductionWaveError("Sber TARGET_ACCEPT path drifted")
    candidate.validate_current_heads(br_root, event, event_path)


def _build_candidate_receipt(
    target_event: dict[str, Any],
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "bundle_version": 2,
        "state": "PASS_SBER_CANDIDATE_GENESIS_BUNDLE",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "candidate_validation_id": candidate.CANDIDATE_ID,
        "candidate_validation_status": "VALIDATION_PASS",
        "shadow_window_count": 2,
        "target_accept_status": "APPLIED",
        "target_authority_generation": 1,
        "target_accept_event_id": target_event["target_accept_event_id"],
        "target_accept_event_digest": target_event["payload_digest"],
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "lineage_mutation_fence_epoch": 0,
        "coverage_authority": True,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "readback_confirmed": True,
    }
    receipt["payload_digest"] = candidate.self_digest(receipt)
    return receipt


def apply_candidate_genesis(
    repo_root: Path,
    contract_path: Path,
    br_root: Path,
    apply: bool,
) -> dict[str, Any]:
    contract = candidate.load_json(contract_path)
    candidate.validate_contract(repo_root, contract)
    candidate.validate_pilot_evidence(repo_root, contract)

    start_path = candidate.candidate_root(br_root) / "candidate_start.json"
    if start_path.is_file():
        start = candidate.load_json(start_path)
        validate_candidate_start_current(repo_root, contract_path, contract, start)
    elif not apply:
        return {
            "state": "READY_TO_APPLY_NOT_APPLIED",
            "candidate_validation_id": candidate.CANDIDATE_ID,
            "coverage_authority": False,
            "external_write_count": 0,
        }
    else:
        start = candidate.build_candidate_start(
            repo_root, contract_path, contract, datetime.now(UTC)
        )
        candidate.materialize_exact(start_path, start)
        validate_candidate_start_current(repo_root, contract_path, contract, start)

    if not apply:
        return {
            "state": "READY_TO_APPLY_NOT_APPLIED",
            "candidate_validation_id": candidate.CANDIDATE_ID,
            "coverage_authority": False,
            "external_write_count": 0,
        }

    first = candidate.run_shadow_window(repo_root, br_root, contract, 1)
    candidate.enforce_shadow_separation(first[1], contract)
    second = candidate.run_shadow_window(repo_root, br_root, contract, 2)
    validate_shadow_stability(first[0], second[0])
    artifacts = candidate.build_candidate_artifacts(
        repo_root, br_root, contract, first, second
    )
    validate_candidate_artifacts_current(
        repo_root, br_root, second[0], second[1], artifacts
    )

    with source_authority_lock(br_root):
        target_event, target_path = candidate.apply_target_accept(
            repo_root, br_root, contract, artifacts
        )
        validate_target_accept_current(
            repo_root, br_root, contract, artifacts, target_event, target_path
        )
        candidate.validate_current_trust(target_event, 0, datetime.now(UTC))

        receipt = _build_candidate_receipt(target_event)
        receipt_path = candidate.receipt_path(br_root)
        candidate.materialize_exact(receipt_path, receipt)
        readback = candidate.load_json(receipt_path)
        candidate.validate_self_digest(readback, "Sber candidate bundle receipt")
        if canonical_jcs_bytes(readback) != canonical_jcs_bytes(receipt):
            raise SberProductionWaveError("Sber candidate receipt read-back failed")

    return {
        **receipt,
        "execution_result": "APPLIED_OR_READBACK",
        "receipt_path": str(receipt_path),
    }


def validate_generation_result(result: dict[str, Any]) -> None:
    expected = {
        "state": "PASS_SBER_GENERATION1_PRODUCTION_BUNDLE",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": 1,
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "successful_production_sweeps_since_accept": 1,
        "consumer_watermark": 1,
        "downstream_readback_confirmed": True,
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "readback_confirmed": True,
    }
    for field, value in expected.items():
        if result.get(field) != value:
            raise SberProductionWaveError(f"Sber generation result {field} drifted")
    count = result.get("observation_count")
    passed = result.get("passed_to_normalization_count")
    if not isinstance(count, int) or count <= 0 or passed != count:
        raise SberProductionWaveError("Sber production handoff accounting drifted")


def evaluate_and_apply(
    repo_root: Path,
    contract_path: Path,
    br_root: Path,
    apply: bool,
) -> dict[str, Any]:
    candidate_result = apply_candidate_genesis(
        repo_root, contract_path, br_root, apply
    )
    if not apply:
        return candidate_result

    with source_authority_lock(br_root):
        generation_result = generation.evaluate_and_apply(
            repo_root, contract_path, br_root, True
        )
        validate_generation_result(generation_result)

    return {
        "schema_version": 1,
        "state": "PASS_SBER_ACCELERATED_PRODUCTION_WAVE",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "candidate_state": candidate_result["state"],
        "generation_state": generation_result["state"],
        "target_authority_generation": 1,
        "effective_trust_status": generation_result["effective_trust_status"],
        "observation_count": generation_result["observation_count"],
        "passed_to_normalization_count": generation_result[
            "passed_to_normalization_count"
        ],
        "consumer_watermark": generation_result["consumer_watermark"],
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "readback_confirmed": True,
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
