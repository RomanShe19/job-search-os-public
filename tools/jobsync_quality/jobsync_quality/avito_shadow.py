from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jobsync_quality.avito_pilot import (
    AvitoPilotError,
    _fetch,
    parse_category_vacancies,
    parse_root,
)
from jobsync_quality.avito_reconcile import AvitoReconciliationError, reconcile
from jobsync_quality.br_candidate import derive_candidate_basis_digest, jcs_sha256
from jobsync_quality.br_handoff import (
    CandidateHandoffError,
    build_candidate_baseline,
    build_handoff_manifest,
    build_handoff_packet,
    validate_candidate_packet,
    validate_contract,
    validate_reconciliation,
)
from jobsync_quality.br_handoff_v3 import validate_basis_for_handoff_v3
from jobsync_quality.pilot_safety import (
    PASS_SAFETY_CONTRACT,
    PilotSafetyError,
    classify_http_observation,
    validate_run_start,
    validate_terminal_receipt,
)

_V3_ID = "cv-avito-public-career-catalog-20260918-v3"
_SHADOW_PILOT_ID = "AVITO-BR-SHADOW-V3"
_SHADOW_POLICY_ID = "avito-candidate-shadow-policy-v1"
_REVALIDATION_POLICY_ID = "avito-candidate-revalidation-policy-v1"


class AvitoShadowError(RuntimeError):
    """Raised when an Avito candidate shadow window cannot be counted safely."""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AvitoShadowError(f"cannot load JSON: {path}") from exc
    if not isinstance(value, dict):
        raise AvitoShadowError(f"expected JSON object: {path}")
    return value


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AvitoShadowError(f"cannot read committed blob for {relative_path}")
    return result.stdout.strip()


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise AvitoShadowError(f"{field} must be a non-empty timestamp")
    text = value.strip()
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise AvitoShadowError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AvitoShadowError(f"{field} must be timezone-aware")
    return parsed.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _shadow_intent(basis: dict[str, Any]) -> dict[str, Any]:
    plan = basis.get("candidate_execution_plan")
    if not isinstance(plan, dict):
        raise AvitoShadowError("candidate_execution_plan must be an object")
    return {
        "pilot_id": _SHADOW_PILOT_ID,
        "source_name": "Avito",
        "network": {
            "method": plan.get("method"),
            "allowed_hosts": plan.get("allowed_hosts"),
            "max_requests": plan.get("max_requests"),
            "max_traversal_steps": plan.get("max_traversal_steps"),
            "timeout_seconds": plan.get("timeout_seconds"),
            "max_retries": plan.get("max_retries"),
            "max_redirects": plan.get("max_redirects"),
            "max_response_bytes": plan.get("max_response_bytes"),
            "allowed_content_types": plan.get("allowed_content_types"),
        },
    }


def validate_shadow_anchor(
    repo_root: Path,
    basis: dict[str, Any],
    contract: dict[str, Any],
    anchor: dict[str, Any],
    br_runtime_root: Path,
    pilot_runtime_root: Path,
) -> dict[str, Any]:
    validate_basis_for_handoff_v3(repo_root, basis, contract)
    fingerprint = validate_contract(contract)
    if anchor.get("schema_version") != 1:
        raise AvitoShadowError("shadow anchor schema_version must be 1")
    if anchor.get("candidate_validation_id") != _V3_ID:
        raise AvitoShadowError("shadow anchor candidate_validation_id mismatch")
    if basis.get("candidate_validation_id") != _V3_ID:
        raise AvitoShadowError("shadow requires v3 candidate epoch")
    if derive_candidate_basis_digest(basis) != anchor.get(
        "candidate_validation_basis_digest"
    ):
        raise AvitoShadowError("shadow anchor basis digest mismatch")
    if basis.get("handoff", {}).get("handoff_fingerprint") != fingerprint:
        raise AvitoShadowError("shadow handoff fingerprint mismatch")

    blob_pairs = (
        (anchor.get("candidate_basis_ref"), anchor.get("candidate_basis_blob_sha")),
        (anchor.get("handoff_contract_ref"), anchor.get("handoff_contract_blob_sha")),
        (anchor.get("acceptance_ref"), anchor.get("acceptance_blob_sha")),
    )
    for relative_path, expected_blob in blob_pairs:
        if not isinstance(relative_path, str) or not isinstance(expected_blob, str):
            raise AvitoShadowError("shadow anchor repo binding is invalid")
        if _git_blob_sha(repo_root, relative_path) != expected_blob:
            raise AvitoShadowError(
                f"shadow anchor repo binding drifted: {relative_path}"
            )

    shadow_policy = contract.get("shadow_policy")
    revalidation_policy = contract.get("revalidation_policy")
    if not isinstance(shadow_policy, dict) or not isinstance(
        revalidation_policy, dict
    ):
        raise AvitoShadowError("shadow/revalidation policy missing from contract")
    expected_policy = {
        "shadow_policy_id": shadow_policy.get("policy_id"),
        "required_successful_windows": shadow_policy.get("required_successful_windows"),
        "minimum_start_separation_minutes": shadow_policy.get(
            "minimum_start_separation_minutes"
        ),
        "revalidation_policy_id": revalidation_policy.get("policy_id"),
        "revalidation_ttl_minutes": revalidation_policy.get("ttl_minutes"),
        "revalidation_max_successful_sweeps_after_anchor": revalidation_policy.get(
            "max_successful_sweeps_after_anchor"
        ),
    }
    for field, value in expected_policy.items():
        if anchor.get(field) != value:
            raise AvitoShadowError(f"shadow anchor policy drifted: {field}")

    if anchor.get("target_authority_generation") != 0:
        raise AvitoShadowError("shadow anchor generation must remain 0")
    if anchor.get("coverage_authority") is not False:
        raise AvitoShadowError("shadow anchor coverage_authority must remain false")

    seed_dir = br_runtime_root / _V3_ID / "handoff_baseline_seed"
    seed_receipt_path = seed_dir / "handoff_validation_receipt.json"
    seed_baseline_path = seed_dir / "candidate_baseline.json"
    if not seed_receipt_path.is_file() or not seed_baseline_path.is_file():
        raise AvitoShadowError("accepted v3 handoff/baseline runtime seed is missing")
    seed_receipt = _load_json(seed_receipt_path)
    seed_baseline = _load_json(seed_baseline_path)
    required_seed_fields = {
        "state": "PASS_NON_MUTATING_HANDOFF_BASELINE_SEED",
        "candidate_status": "UNVALIDATED_SHADOW_PENDING",
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": anchor[
            "candidate_validation_basis_digest"
        ],
        "candidate_start_digest": anchor["candidate_start_digest"],
        "candidate_baseline_digest": anchor["candidate_baseline_digest"],
        "handoff_manifest_digest": anchor["handoff_manifest_digest"],
        "received_exact_id_count": anchor["anchor_exact_identity_count"],
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
    }
    for field, expected in required_seed_fields.items():
        if seed_receipt.get(field) != expected:
            raise AvitoShadowError(f"accepted v3 seed drifted: {field}")
    if jcs_sha256(seed_baseline) != anchor.get("candidate_baseline_digest"):
        raise AvitoShadowError("accepted v3 baseline artifact digest mismatch")

    anchor_run_dir = pilot_runtime_root / str(anchor["anchor_pilot_run_id"])
    packet_path = anchor_run_dir / "candidate_packet.json"
    reconciliation_path = anchor_run_dir / f"{anchor['anchor_reconciliation_id']}.json"
    if not packet_path.is_file() or not reconciliation_path.is_file():
        raise AvitoShadowError("anchor packet/reconciliation runtime evidence is missing")
    if _sha256(packet_path) != anchor.get("anchor_candidate_packet_sha256"):
        raise AvitoShadowError("anchor candidate packet digest mismatch")
    if _sha256(reconciliation_path) != anchor.get(
        "anchor_reconciliation_receipt_sha256"
    ):
        raise AvitoShadowError("anchor reconciliation receipt digest mismatch")
    anchor_packet = _load_json(packet_path)
    if anchor_packet.get("vacancy_count") != anchor.get("anchor_exact_identity_count"):
        raise AvitoShadowError("anchor packet cardinality mismatch")
    return anchor_packet


def _terminal_base(
    run_id: str,
    state: str,
    ended_at: datetime,
    request_count: int,
    traversal_steps: int,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "run_id": run_id,
        "pilot_id": _SHADOW_PILOT_ID,
        "terminal_state": state,
        "ended_at": _iso(ended_at),
        "request_count": request_count,
        "traversal_steps": traversal_steps,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "application_log_write_count": 0,
        "source_sweep_log_write_count": 0,
        "employer_site_write_count": 0,
    }


def _write_stop_receipt(
    terminal_path: Path,
    start: dict[str, Any],
    intent: dict[str, Any],
    request_count: int,
    traversal_steps: int,
    error: str,
) -> None:
    if terminal_path.exists():
        return
    receipt = _terminal_base(
        str(start["run_id"]),
        "STOPPED_SAFE",
        datetime.now(UTC),
        request_count,
        traversal_steps,
    )
    receipt["error"] = error
    validate_terminal_receipt(start, receipt, intent)
    _write_json_exclusive(terminal_path, receipt)


def execute_source_shadow_run(
    basis: dict[str, Any],
    anchor_packet: dict[str, Any],
    pilot_runtime_root: Path,
) -> tuple[dict[str, Any], Path, Path, datetime]:
    intent = _shadow_intent(basis)
    plan = basis["candidate_execution_plan"]
    started = datetime.now(UTC)
    run_stamp = started.strftime("%Y%m%dT%H%M%SZ")
    run_id = f"AVITO-SHADOW-{run_stamp}-{uuid.uuid4().hex[:8]}"
    run_dir = pilot_runtime_root / run_id
    start_path = run_dir / "run_start.json"
    packet_path = run_dir / "candidate_packet.json"
    terminal_path = run_dir / "terminal_receipt.json"
    start = {
        "schema_version": 1,
        "run_id": run_id,
        "pilot_id": _SHADOW_PILOT_ID,
        "source_name": "Avito",
        "started_at": _iso(started),
        "gate_state": PASS_SAFETY_CONTRACT,
        "external_write_count": 0,
    }
    validate_run_start(start, intent)
    _write_json_exclusive(start_path, start)

    request_count = 0
    traversal_steps = 0
    try:
        root_url = str(plan["root_url"])
        request_count += 1
        observation, root_html = _fetch(root_url, intent["network"])
        classification = classify_http_observation(intent, observation)
        if classification != "ALLOW_READ" or root_html is None:
            raise AvitoShadowError(f"shadow root stopped safely: {classification}")
        traversal_steps += 1
        root_total, observed_category_urls = parse_root(root_html, root_url)

        anchor_categories = anchor_packet.get("categories")
        if not isinstance(anchor_categories, list):
            raise AvitoShadowError("anchor packet categories are invalid")
        category_names: dict[str, str] = {}
        for item in anchor_categories:
            if not isinstance(item, dict):
                raise AvitoShadowError("anchor packet category entry is invalid")
            url = item.get("url")
            name = item.get("name")
            if (
                not isinstance(url, str)
                or not isinstance(name, str)
                or not name.strip()
            ):
                raise AvitoShadowError("anchor category mapping is invalid")
            category_names[url] = name.strip()
        if len(category_names) != plan.get("required_category_count"):
            raise AvitoShadowError("anchor category route cardinality drifted")
        declared_urls = set(category_names)
        if observed_category_urls != declared_urls:
            missing = sorted(declared_urls - observed_category_urls)
            extra = sorted(observed_category_urls - declared_urls)
            raise AvitoShadowError(
                "shadow category route composition drifted: "
                f"missing={missing} extra={extra}"
            )

        summaries: list[dict[str, Any]] = []
        vacancies: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        seen_ids: set[str] = set()
        for category_url in sorted(declared_urls):
            request_count += 1
            observation, html = _fetch(category_url, intent["network"])
            classification = classify_http_observation(intent, observation)
            if classification != "ALLOW_READ" or html is None:
                raise AvitoShadowError(
                    "shadow category stopped safely "
                    f"{category_url}: {classification}"
                )
            traversal_steps += 1
            slug = category_url.rstrip("/").rsplit("/", maxsplit=1)[-1]
            current = parse_category_vacancies(html, category_url, slug)
            if not current:
                raise AvitoShadowError(
                    f"shadow category became empty: {category_url}"
                )
            summaries.append(
                {
                    "name": category_names[category_url],
                    "url": category_url,
                    "expected_count": len(current),
                    "observed_count": len(current),
                    "response_sha256": observation["response_sha256"],
                }
            )
            for vacancy in current:
                url = vacancy["url"]
                vacancy_id = vacancy["vacancy_id"]
                if url in seen_urls:
                    raise AvitoShadowError(
                        f"cross-route duplicate exact URL: {url}"
                    )
                if vacancy_id in seen_ids:
                    raise AvitoShadowError(
                        "cross-route duplicate observed vacancy ID: "
                        f"{vacancy_id}"
                    )
                seen_urls.add(url)
                seen_ids.add(vacancy_id)
                vacancies.append(
                    {
                        "category": category_names[category_url],
                        **vacancy,
                    }
                )

        if len(vacancies) != root_total:
            raise AvitoShadowError(
                "shadow union count mismatch: "
                f"root={root_total} union={len(vacancies)}"
            )
        if request_count != plan.get("max_requests"):
            raise AvitoShadowError(
                f"shadow request accounting mismatch: observed={request_count}"
            )

        packet = {
            "schema_version": 1,
            "pilot_id": _SHADOW_PILOT_ID,
            "run_id": run_id,
            "source_name": "Avito",
            "source_url": root_url,
            "preselection_basis": (
                "no semantic prefilter; all exact vacancies retained for downstream "
                "responsibility review"
            ),
            "root_total": root_total,
            "category_count": len(summaries),
            "vacancy_count": len(vacancies),
            "categories": summaries,
            "vacancies": vacancies,
        }
        _write_json_exclusive(packet_path, packet)
        ended = datetime.now(UTC)
        terminal = _terminal_base(
            run_id,
            "COMPLETED_BOUNDED",
            ended,
            request_count,
            traversal_steps,
        )
        terminal.update(
            {
                "root_total": root_total,
                "category_count": len(summaries),
                "vacancy_count": len(vacancies),
                "candidate_packet_path": str(packet_path),
                "candidate_packet_sha256": _sha256(packet_path),
                "reconciliation_state": "PENDING_INDEPENDENT_RECONCILIATION",
            }
        )
        validate_terminal_receipt(start, terminal, intent)
        _write_json_exclusive(terminal_path, terminal)
        return packet, packet_path, terminal_path, started
    except (
        AvitoPilotError,
        AvitoShadowError,
        PilotSafetyError,
        OSError,
        http.client.HTTPException,
    ) as exc:
        _write_stop_receipt(
            terminal_path,
            start,
            intent,
            request_count,
            traversal_steps,
            str(exc),
        )
        if isinstance(exc, AvitoShadowError):
            raise
        raise AvitoShadowError(str(exc)) from exc


def build_reconciliation_expectation(
    packet: dict[str, Any],
    packet_path: Path,
    terminal_path: Path,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "pilot_run_id": packet["run_id"],
        "source_name": "Avito",
        "source_url": "https://career.avito.com/vacancies/",
        "candidate_packet_sha256": _sha256(packet_path),
        "terminal_receipt_sha256": _sha256(terminal_path),
        "expected_root_total": packet["root_total"],
        "expected_category_count": packet["category_count"],
        "expected_vacancy_count": packet["vacancy_count"],
        "network": {
            "allowed_host": "career.avito.com",
            "max_requests": 20,
            "timeout_seconds": 20,
            "max_response_bytes": 2_000_000,
            "allowed_content_type": "text/html",
        },
    }


def build_dynamic_binding(
    packet: dict[str, Any],
    packet_path: Path,
    reconciliation: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "pilot_run_id": packet["run_id"],
        "reconciliation_id": reconciliation["reconciliation_id"],
        "candidate_packet_sha256": _sha256(packet_path),
        "reconciliation_receipt_sha256": reconciliation[
            "reconciliation_receipt_sha256"
        ],
        "expected_root_total": packet["root_total"],
        "expected_category_count": packet["category_count"],
        "expected_exact_url_count": packet["vacancy_count"],
        "expected_exact_id_count": packet["vacancy_count"],
        "expected_missing_count": 0,
        "expected_extra_count": 0,
        "expected_external_write_count": 0,
    }


def _projection_change_counts(
    anchor_baseline: dict[str, Any],
    current_baseline: dict[str, Any],
) -> dict[str, int]:
    def index(value: dict[str, Any]) -> dict[str, str]:
        entries = value.get("entries")
        if not isinstance(entries, list):
            raise AvitoShadowError("candidate baseline entries must be a list")
        result: dict[str, str] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise AvitoShadowError("candidate baseline entry must be an object")
            identity = entry.get("stable_identity")
            digest = entry.get("material_projection_digest")
            if not isinstance(identity, str) or not isinstance(digest, str):
                raise AvitoShadowError(
                    "candidate baseline identity/digest is invalid"
                )
            result[identity] = digest
        return result

    anchor = index(anchor_baseline)
    current = index(current_baseline)
    shared = anchor.keys() & current.keys()
    return {
        "added_identity_count": len(current.keys() - anchor.keys()),
        "missing_identity_count": len(anchor.keys() - current.keys()),
        "material_changed_identity_count": sum(
            1 for key in shared if anchor[key] != current[key]
        ),
    }


def _successful_windows(
    shadow_dir: Path,
    basis_digest: str,
) -> list[dict[str, Any]]:
    if not shadow_dir.exists():
        return []
    windows: list[dict[str, Any]] = []
    for path in sorted(shadow_dir.glob("*.json")):
        value = _load_json(path)
        if value.get("state") != "SHADOW_WINDOW_PASS":
            continue
        if value.get("counted") is not True:
            continue
        if value.get("candidate_validation_basis_digest") != basis_digest:
            continue
        windows.append(value)
    return sorted(windows, key=lambda item: str(item["window_started_at"]))


def _count_current_window(
    previous: list[dict[str, Any]],
    started: datetime,
    minimum_separation_minutes: int,
) -> tuple[bool, int, int | None]:
    if not previous:
        return True, 1, None
    latest = _parse_timestamp(
        previous[-1].get("window_started_at"),
        "window_started_at",
    )
    separation_seconds = int((started - latest).total_seconds())
    required_seconds = minimum_separation_minutes * 60
    if separation_seconds < required_seconds:
        return False, len(previous), separation_seconds
    return True, len(previous) + 1, separation_seconds


def run_shadow_window(
    repo_root: Path,
    basis_path: Path,
    contract_path: Path,
    anchor_path: Path,
    pilot_runtime_root: Path,
    br_runtime_root: Path,
) -> dict[str, Any]:
    basis = _load_json(basis_path)
    contract = _load_json(contract_path)
    anchor = _load_json(anchor_path)
    anchor_packet = validate_shadow_anchor(
        repo_root,
        basis,
        contract,
        anchor,
        br_runtime_root,
        pilot_runtime_root,
    )
    basis_digest = derive_candidate_basis_digest(basis)
    seed_dir = br_runtime_root / _V3_ID / "handoff_baseline_seed"
    anchor_baseline = _load_json(seed_dir / "candidate_baseline.json")

    packet, packet_path, terminal_path, started = execute_source_shadow_run(
        basis,
        anchor_packet,
        pilot_runtime_root,
    )
    run_dir = packet_path.parent
    expectation_path = run_dir / "shadow_reconciliation_expectation.json"
    expectation = build_reconciliation_expectation(
        packet,
        packet_path,
        terminal_path,
    )
    _write_json_exclusive(expectation_path, expectation)
    reconciliation = reconcile(pilot_runtime_root, expectation_path)
    if reconciliation.get("state") != "RECONCILED_EXACT":
        raise AvitoShadowError("shadow independent reconciliation did not pass")
    if (
        reconciliation.get("missing_count") != 0
        or reconciliation.get("extra_count") != 0
    ):
        raise AvitoShadowError("shadow independent reconciliation is not exact")

    binding = build_dynamic_binding(packet, packet_path, reconciliation)
    validate_reconciliation(reconciliation, binding)
    vacancies = validate_candidate_packet(packet, binding)
    handoff_packet = build_handoff_packet(vacancies, basis, binding)
    manifest = build_handoff_manifest(handoff_packet)
    current_baseline = build_candidate_baseline(handoff_packet, manifest)
    changes = _projection_change_counts(anchor_baseline, current_baseline)

    shadow_dir = br_runtime_root / _V3_ID / "shadow_windows"
    previous = _successful_windows(shadow_dir, basis_digest)
    policy = contract["shadow_policy"]
    counted, successful_count, separation_seconds = _count_current_window(
        previous,
        started,
        int(policy["minimum_start_separation_minutes"]),
    )

    window_stamp = started.strftime("%Y%m%dT%H%M%SZ")
    window_id = f"AVITO-SHADOW-WINDOW-{window_stamp}-{uuid.uuid4().hex[:8]}"
    window_dir = br_runtime_root / _V3_ID / "shadow_evidence" / window_id
    for name, value in (
        ("candidate_handoff_packet.json", handoff_packet),
        ("candidate_handoff_manifest.json", manifest),
        ("candidate_baseline.json", current_baseline),
        ("dynamic_binding.json", binding),
    ):
        _write_json_exclusive(window_dir / name, value)

    revalidated_at = _parse_timestamp(
        reconciliation.get("ended_at"),
        "reconciliation.ended_at",
    )
    revalidation = {
        "schema_version": 1,
        "state": "REVALIDATION_PASS",
        "policy_id": _REVALIDATION_POLICY_ID,
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": basis_digest,
        "reconciliation_id": reconciliation["reconciliation_id"],
        "reconciliation_receipt_sha256": reconciliation[
            "reconciliation_receipt_sha256"
        ],
        "revalidated_at": _iso(revalidated_at),
        "expires_at": _iso(
            revalidated_at
            + timedelta(minutes=contract["revalidation_policy"]["ttl_minutes"])
        ),
        "successful_source_local_sweeps_after_anchor": 0,
        "max_successful_sweeps_after_anchor": contract["revalidation_policy"][
            "max_successful_sweeps_after_anchor"
        ],
        "missing_count": 0,
        "extra_count": 0,
        "external_write_count": 0,
    }
    revalidation["payload_digest"] = jcs_sha256(revalidation)
    revalidation_path = window_dir / "candidate_revalidation_receipt.json"
    _write_json_exclusive(revalidation_path, revalidation)

    ended = datetime.now(UTC)
    required = int(policy["required_successful_windows"])
    state = (
        "SHADOW_WINDOW_PASS"
        if counted
        else "SHADOW_WINDOW_PASS_UNCOUNTED_SEPARATION"
    )
    candidate_status = (
        "SHADOW_COMPLETE_REVALIDATION_FRESH"
        if successful_count >= required
        else "UNVALIDATED_SHADOW_PENDING"
    )
    relative_revalidation_ref = (
        f"shadow_evidence/{window_id}/candidate_revalidation_receipt.json"
    )
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "state": state,
        "counted": counted,
        "shadow_policy_id": _SHADOW_POLICY_ID,
        "shadow_window_id": window_id,
        "candidate_status": candidate_status,
        "candidate_validation_id": _V3_ID,
        "candidate_validation_basis_digest": basis_digest,
        "window_started_at": _iso(started),
        "window_ended_at": _iso(ended),
        "minimum_start_separation_minutes": policy[
            "minimum_start_separation_minutes"
        ],
        "separation_from_previous_counted_window_seconds": separation_seconds,
        "successful_shadow_window_count": successful_count,
        "required_shadow_window_count": required,
        "pilot_run_id": packet["run_id"],
        "root_total": packet["root_total"],
        "category_count": packet["category_count"],
        "exact_identity_count": packet["vacancy_count"],
        "candidate_packet_sha256": binding["candidate_packet_sha256"],
        "reconciliation_id": reconciliation["reconciliation_id"],
        "reconciliation_receipt_sha256": binding[
            "reconciliation_receipt_sha256"
        ],
        "handoff_manifest_digest": jcs_sha256(manifest),
        "candidate_baseline_digest": jcs_sha256(current_baseline),
        **changes,
        "baseline_rebase_required": any(changes.values()),
        "latest_revalidation_ref": relative_revalidation_ref,
        "latest_revalidation_digest": revalidation["payload_digest"],
        "latest_revalidation_expires_at": revalidation["expires_at"],
        "no_downstream_mutation": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    receipt_path = shadow_dir / f"{window_id}.json"
    _write_json_exclusive(receipt_path, receipt)
    return {
        **receipt,
        "shadow_receipt_path": str(receipt_path),
        "shadow_receipt_sha256": _sha256(receipt_path),
        "revalidation_receipt_path": str(revalidation_path),
        "revalidation_receipt_sha256": _sha256(revalidation_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--anchor", required=True, type=Path)
    parser.add_argument("--pilot-runtime-root", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = run_shadow_window(
            args.repo_root.resolve(),
            args.basis.resolve(),
            args.contract.resolve(),
            args.anchor.resolve(),
            args.pilot_runtime_root.resolve(),
            args.br_runtime_root.resolve(),
        )
    except (
        AvitoPilotError,
        AvitoReconciliationError,
        AvitoShadowError,
        CandidateHandoffError,
        PilotSafetyError,
        OSError,
    ) as exc:
        print(
            json.dumps(
                {"state": "FAILED_SAFE", "error": str(exc)},
                ensure_ascii=False,
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
