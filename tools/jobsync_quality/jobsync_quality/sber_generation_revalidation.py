from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jobsync_quality import sber_candidate_bundle as candidate
from jobsync_quality import sber_generation_bundle as generation
from jobsync_quality.br_candidate import canonical_jcs_bytes
from jobsync_quality.sber_production_wave import source_authority_lock

_GENERATION = 1
_TTL_SECONDS = 43_200
_MAX_SUCCESSFUL_SWEEPS = 1


class SberGenerationRevalidationError(RuntimeError):
    """Raised when Sber generation revalidation cannot complete safely."""


def _events_dir(br_root: Path) -> Path:
    return generation.generation_root(br_root) / "revalidations" / "events"


def _starts_dir(br_root: Path) -> Path:
    return generation.generation_root(br_root) / "revalidations" / "starts"


def _attempts_dir(br_root: Path) -> Path:
    return generation.generation_root(br_root) / "revalidations" / "attempts"


def _revalidation_id(sequence: int, target_event_id: str) -> str:
    key = (
        f"{candidate.SOURCE}|{candidate.LINEAGE}|{_GENERATION}|"
        f"{target_event_id}|generation-revalidation-{sequence}"
    )
    suffix = hashlib.sha256(key.encode()).hexdigest()[:16]
    return f"revalidation-g1-{suffix}"


def _load_events(
    br_root: Path,
    target_event_id: str,
) -> list[dict[str, Any]]:
    directory = _events_dir(br_root)
    if not directory.exists():
        return []
    if not directory.is_dir():
        raise SberGenerationRevalidationError(
            "Sber revalidation namespace is invalid"
        )
    events: list[dict[str, Any]] = []
    for path in directory.glob("*.json"):
        event = candidate.load_json(path)
        candidate.validate_self_digest(
            event,
            "Sber generation revalidation",
        )
        if event.get("source_id") != candidate.SOURCE:
            raise SberGenerationRevalidationError(
                "foreign Sber revalidation event"
            )
        if event.get("coverage_target_lineage_id") != candidate.LINEAGE:
            raise SberGenerationRevalidationError(
                "Sber revalidation lineage drifted"
            )
        if event.get("target_authority_generation") != _GENERATION:
            raise SberGenerationRevalidationError(
                "Sber revalidation generation drifted"
            )
        events.append(event)
    events.sort(key=lambda item: item.get("revalidation_sequence", -1))
    for index, event in enumerate(events, start=1):
        if event.get("revalidation_sequence") != index:
            raise SberGenerationRevalidationError(
                "Sber revalidation sequence is not contiguous"
            )
        expected_id = _revalidation_id(index, target_event_id)
        if event.get("revalidation_id") != expected_id:
            raise SberGenerationRevalidationError(
                "Sber revalidation ID drifted"
            )
    return events


def _fresh_pass(
    events: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any] | None:
    if not events:
        return None
    latest = events[-1]
    if latest.get("status") != "PASS":
        return None
    expiry = candidate.parse_timestamp(
        latest.get("expires_at"),
        "revalidation.expires_at",
    )
    if now.astimezone(UTC) >= expiry:
        return None
    return latest


def _load_current_generation(
    br_root: Path,
) -> tuple[dict[str, Any], Path, dict[str, Any], dict[str, Any], Path]:
    candidate_receipt_path = candidate.receipt_path(br_root)
    if not candidate_receipt_path.is_file():
        raise SberGenerationRevalidationError(
            "Sber candidate/genesis receipt is missing"
        )
    candidate_receipt = candidate.load_json(candidate_receipt_path)
    candidate.validate_self_digest(
        candidate_receipt,
        "Sber candidate/genesis receipt",
    )
    if candidate_receipt.get("state") != (
        "PASS_SBER_CANDIDATE_GENESIS_BUNDLE"
    ):
        raise SberGenerationRevalidationError(
            "Sber candidate/genesis state is not PASS"
        )
    event_id = candidate_receipt.get("target_accept_event_id")
    if not isinstance(event_id, str) or not event_id:
        raise SberGenerationRevalidationError(
            "Sber TARGET_ACCEPT ID is missing"
        )
    target_path = candidate.target_event_path(br_root, event_id)
    if not target_path.is_file():
        raise SberGenerationRevalidationError("Sber TARGET_ACCEPT is missing")
    target_event = candidate.load_json(target_path)
    candidate.validate_self_digest(target_event, "Sber TARGET_ACCEPT")
    candidate.validate_current_heads(br_root, target_event, target_path)

    receipt_path = generation.receipt_path(br_root)
    if not receipt_path.is_file():
        raise SberGenerationRevalidationError(
            "Sber generation production receipt is missing"
        )
    generation_receipt = candidate.load_json(receipt_path)
    candidate.validate_self_digest(
        generation_receipt,
        "Sber generation production receipt",
    )
    if generation_receipt.get("state") != (
        "PASS_SBER_GENERATION1_PRODUCTION_BUNDLE"
    ):
        raise SberGenerationRevalidationError(
            "Sber generation production state is not PASS"
        )
    if generation_receipt.get("consumer_watermark") != 1:
        raise SberGenerationRevalidationError(
            "Sber consumer watermark drifted"
        )
    if generation_receipt.get("source_sweep_log_mutation_count") != 0:
        raise SberGenerationRevalidationError(
            "Sber SOURCE_SWEEP_LOG was unexpectedly mutated"
        )

    composite_id = generation_receipt.get("composite_sweep_id")
    if not isinstance(composite_id, str) or not composite_id:
        raise SberGenerationRevalidationError(
            "Sber production composite ID is missing"
        )
    baseline_path, baseline_event_path, _update_id = (
        generation.baseline_paths(br_root, composite_id)
    )
    if not baseline_path.is_file() or not baseline_event_path.is_file():
        raise SberGenerationRevalidationError(
            "Sber authoritative baseline state is missing"
        )
    baseline = candidate.load_json(baseline_path)
    baseline_event = candidate.load_json(baseline_event_path)
    candidate.validate_self_digest(
        baseline,
        "Sber authoritative baseline",
    )
    candidate.validate_self_digest(
        baseline_event,
        "Sber baseline update event",
    )
    event_digest = baseline_event.get("candidate_baseline_digest")
    if event_digest != baseline.get("payload_digest"):
        raise SberGenerationRevalidationError(
            "Sber baseline event binding drifted"
        )
    return (
        target_event,
        target_path,
        generation_receipt,
        baseline,
        baseline_path,
    )


def _baseline_accounting(
    baseline: dict[str, Any],
    records: list[dict[str, Any]],
) -> dict[str, int]:
    previous_records = baseline.get("records")
    if not isinstance(previous_records, list):
        raise SberGenerationRevalidationError(
            "Sber authoritative baseline records are missing"
        )
    previous = {
        item["exact_url"]: item
        for item in previous_records
        if isinstance(item, dict)
        and isinstance(item.get("exact_url"), str)
    }
    if len(previous) != baseline.get("stable_identity_count"):
        raise SberGenerationRevalidationError(
            "Sber authoritative baseline cardinality drifted"
        )
    current = {item["exact_url"]: item for item in records}
    if len(current) != len(records):
        raise SberGenerationRevalidationError(
            "Sber current exact URLs are not unique"
        )
    new = len(set(current) - set(previous))
    not_observed = len(set(previous) - set(current))
    changed = 0
    unchanged = 0
    for url in set(previous) & set(current):
        previous_digest = previous[url].get("material_projection_digest")
        current_digest = current[url].get("material_projection_digest")
        if previous_digest == current_digest:
            unchanged += 1
        else:
            changed += 1
    return {
        "new": new,
        "changed": changed,
        "unchanged": unchanged,
        "not_observed": not_observed,
        "previous_baseline_stable": len(previous),
    }


def _failed_event(
    revalidation_id: str,
    sequence: int,
    events: list[dict[str, Any]],
    target_event_id: str,
    error: Exception,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "schema_version": 1,
        "state": "FAILED_SAFE",
        "status": "FAIL",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": _GENERATION,
        "revalidation_id": revalidation_id,
        "revalidation_sequence": sequence,
        "previous_revalidation_id_or_NONE": (
            events[-1]["revalidation_id"] if events else None
        ),
        "target_accept_event_id": target_event_id,
        "reason": f"{type(error).__name__}: {error}",
        "failed_at": candidate.iso(datetime.now(UTC)),
        "effective_trust_status": "STALE_REVALIDATION",
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = candidate.self_digest(event)
    return event


def evaluate_and_apply(
    repo_root: Path,
    br_root: Path,
    contract_path: Path,
    run_network: bool,
) -> dict[str, Any]:
    if not run_network:
        raise SberGenerationRevalidationError(
            "EXPLICIT_SBER_REVALIDATION_NETWORK_RUN_REQUIRED"
        )
    contract = candidate.load_json(contract_path)
    candidate.validate_contract(repo_root, contract)
    (
        target_event,
        target_path,
        generation_receipt,
        baseline,
        baseline_path,
    ) = _load_current_generation(br_root)
    target_event_id = target_event["target_accept_event_id"]
    events = _load_events(br_root, target_event_id)
    current = _fresh_pass(events, datetime.now(UTC))
    if current is not None:
        return {
            **current,
            "state": "PASS_SBER_GENERATION_REVALIDATION",
            "effective_trust_status": "TRUSTED_FOR_COVERAGE",
            "execution_result": "READBACK_NOOP",
            "readback_confirmed": True,
        }

    sequence = len(events) + 1
    revalidation_id = _revalidation_id(sequence, target_event_id)
    start_path = _starts_dir(br_root) / f"{revalidation_id}.json"
    event_path = _events_dir(br_root) / f"{revalidation_id}.json"
    route_root = _attempts_dir(br_root) / revalidation_id / "route"
    route_start_path = route_root / "start.json"
    route_terminal_path = route_root / "terminal.json"
    paths = (
        start_path,
        event_path,
        route_start_path,
        route_terminal_path,
    )
    if any(path.exists() for path in paths):
        raise SberGenerationRevalidationError(
            "unresolved Sber revalidation state blocks replay"
        )

    started = datetime.now(UTC)
    start: dict[str, Any] = {
        "schema_version": 1,
        "status": "STARTED",
        "source_id": candidate.SOURCE,
        "coverage_target_lineage_id": candidate.LINEAGE,
        "target_authority_generation": _GENERATION,
        "revalidation_id": revalidation_id,
        "revalidation_sequence": sequence,
        "target_accept_event_id": target_event_id,
        "target_accept_event_digest": target_event["payload_digest"],
        "expected_lineage_mutation_fence_epoch": 0,
        "authoritative_baseline_ref": candidate.runtime_ref(
            repo_root,
            baseline_path,
        ),
        "authoritative_baseline_digest": baseline["payload_digest"],
        "required_routes": [candidate.ROOT_URL],
        "started_at": candidate.iso(started),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    start["payload_digest"] = candidate.self_digest(start)
    route_start: dict[str, Any] = {
        "schema_version": 1,
        "status": "STARTED",
        "revalidation_id": revalidation_id,
        "revalidation_sequence": sequence,
        "route_url": candidate.ROOT_URL,
        "attempt_ordinal": 1,
        "retry_ordinal": 0,
        "started_at": candidate.iso(started),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    route_start["payload_digest"] = candidate.self_digest(route_start)
    with source_authority_lock(br_root):
        candidate.validate_current_heads(br_root, target_event, target_path)
        candidate.materialize_exact(start_path, start)
        candidate.materialize_exact(route_start_path, route_start)

    try:
        observation, html = candidate.fetch_html(contract)
        records, declared_total = candidate.reconcile_html(html)
        accounting = _baseline_accounting(baseline, records)
        route_terminal: dict[str, Any] = {
            "schema_version": 1,
            "status": "PASS",
            "revalidation_id": revalidation_id,
            "revalidation_sequence": sequence,
            "route_url": candidate.ROOT_URL,
            "route_start_digest": route_start["payload_digest"],
            "declared_total": declared_total,
            "exact_identity_count": len(records),
            "independent_reconciliation": (
                "PASS_EXACT_SET_AND_DECLARED_TOTAL"
            ),
            "status_code": observation["status_code"],
            "response_bytes": observation["response_bytes"],
            "response_sha256": observation["response_sha256"],
            "ended_at": candidate.iso(datetime.now(UTC)),
            "network_request_count": 1,
            "external_write_count": 0,
        }
        route_terminal["payload_digest"] = candidate.self_digest(
            route_terminal
        )
        completed = datetime.now(UTC)
        event: dict[str, Any] = {
            "schema_version": 1,
            "state": "PASS_SBER_GENERATION_REVALIDATION",
            "status": "PASS",
            "source_id": candidate.SOURCE,
            "coverage_target_lineage_id": candidate.LINEAGE,
            "target_authority_generation": _GENERATION,
            "revalidation_id": revalidation_id,
            "revalidation_sequence": sequence,
            "previous_revalidation_id_or_NONE": (
                events[-1]["revalidation_id"] if events else None
            ),
            "target_accept_event_id": target_event_id,
            "target_accept_event_digest": target_event["payload_digest"],
            "lineage_mutation_fence_epoch": 0,
            "authoritative_baseline_ref": candidate.runtime_ref(
                repo_root,
                baseline_path,
            ),
            "authoritative_baseline_digest": baseline["payload_digest"],
            "full_target_status": "PASS_FULL_TARGET_RECONCILED",
            "independence_basis": (
                "HTMLParser exact URLs vs regex exact URLs vs "
                "source-declared total"
            ),
            "required_route_count": 1,
            "network_request_count": 1,
            "observation_count": len(records),
            **accounting,
            "revalidated_at": candidate.iso(completed),
            "expires_at": candidate.iso(
                completed + timedelta(seconds=_TTL_SECONDS)
            ),
            "max_successful_production_sweeps_after_revalidation": (
                _MAX_SUCCESSFUL_SWEEPS
            ),
            "successful_production_sweeps_after_revalidation": 0,
            "effective_trust_status": "TRUSTED_FOR_COVERAGE",
            "source_sweep_log_mutation_count": 0,
            "pipeline_mutation_count": 0,
            "application_log_mutation_count": 0,
            "employer_site_write_count": 0,
            "external_write_count": 0,
        }
        event["payload_digest"] = candidate.self_digest(event)
        with source_authority_lock(br_root):
            candidate.validate_current_heads(
                br_root,
                target_event,
                target_path,
            )
            candidate.materialize_exact(
                route_terminal_path,
                route_terminal,
            )
            candidate.materialize_exact(event_path, event)
            readback = candidate.load_json(event_path)
            if canonical_jcs_bytes(readback) != canonical_jcs_bytes(event):
                raise SberGenerationRevalidationError(
                    "Sber generation revalidation exact read-back failed"
                )
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
        if not route_terminal_path.exists():
            failed_route: dict[str, Any] = {
                "schema_version": 1,
                "status": "FAILED_SAFE",
                "revalidation_id": revalidation_id,
                "revalidation_sequence": sequence,
                "route_url": candidate.ROOT_URL,
                "route_start_digest": route_start["payload_digest"],
                "reason": f"{type(exc).__name__}: {exc}",
                "ended_at": candidate.iso(datetime.now(UTC)),
                "network_request_count": 1,
                "external_write_count": 0,
            }
            failed_route["payload_digest"] = candidate.self_digest(
                failed_route
            )
            candidate.materialize_exact(
                route_terminal_path,
                failed_route,
            )
        if not event_path.exists():
            failed = _failed_event(
                revalidation_id,
                sequence,
                events,
                target_event_id,
                exc,
            )
            candidate.materialize_exact(event_path, failed)
        raise SberGenerationRevalidationError(
            f"Sber generation revalidation failed safely: {exc}"
        ) from exc

    passed = generation_receipt.get("passed_to_normalization_count")
    if passed != generation_receipt.get("observation_count"):
        raise SberGenerationRevalidationError(
            "Sber accepted handoff accounting drifted"
        )
    return {
        **event,
        "execution_result": "APPLIED",
        "revalidation_event_ref": candidate.runtime_ref(
            repo_root,
            event_path,
        ),
        "readback_confirmed": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--run-network", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_apply(
            args.repo_root.resolve(),
            args.br_runtime_root.resolve(),
            args.contract.resolve(),
            args.run_network,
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
