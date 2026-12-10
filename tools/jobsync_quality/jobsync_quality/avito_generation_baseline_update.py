from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.avito_generation_production_retrieval import (
    _self_digest,
    _validate_current_heads,
)
from jobsync_quality.avito_generation_sweep_start_apply import source_authority_lock
from jobsync_quality.avito_target_accept_apply import _materialize_exact
from jobsync_quality.avito_target_accept_readiness import (
    _git_blob_sha,
    _iso,
    _load_json,
    _parse_timestamp,
)
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_GENERATION = 1
_COMPOSITE_ID = "composite-sweep-g1-468543a3e4c53e94"
_TARGET_EVENT_ID = "target-accept-g1-a0700a54160d656e"
_TARGET_EVENT_DIGEST = "b279097ef491b513faa9f20c616f586c0f25144e1e947705492d52067f1395a1"
_PARENT_BASELINE_DIGEST = "c4fa29808f5815273b833ed6e04f194ad2d8c5243743a4dbdce1df8a2501477d"
_PACKET_DIGEST = "140b35565a940c6f0477486e3858ac69ae5d7841559babbbdbc29ba745e3771f"
_RECON_DIGEST = "416648534109a4e5c3104f96ba5a659979f993c7a234a9b685207ef3f8fb9a40"
_TERMINAL_DIGEST = "f5b42bb25d13498df57a2c2bca8b0d8b08ceaa256781fe871db552986b3833d5"
_SEED_EXPIRY = "2026-09-19T11:45:08.191549Z"
_SEMANTIC_KEY = (
    "corp-avito|avito-public-career-catalog|1|"
    "composite-sweep-g1-468543a3e4c53e94"
)
_EVENT_ID = f"baseline-update-g1-{hashlib.sha256(_SEMANTIC_KEY.encode()).hexdigest()[:16]}"
_PARENT_BASELINE_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "handoff_baseline_seed/candidate_baseline.json"
)
_PACKET_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/artifacts/"
    "composite-sweep-g1-468543a3e4c53e94/observation_packet.json"
)
_RECON_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/artifacts/"
    "composite-sweep-g1-468543a3e4c53e94/independent_reconciliation_receipt.json"
)
_TERMINAL_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/terminals/"
    "composite-sweep-g1-468543a3e4c53e94.json"
)
_CANDIDATE_BASELINE_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/baseline_updates/candidates/"
    f"{_EVENT_ID}.baseline.json"
)
_EVENT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/baseline_updates/events/"
    f"{_EVENT_ID}.json"
)
_APPLY_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "generation1_baseline_update_apply_v1/baseline_update_apply_receipt.json"
)
_ACCEPTANCE_REF = (
    "research/process/"
    "JOBSYNC_AVITO_V3_GENERATION1_PRODUCTION_RETRIEVAL_ACCEPTANCE_2026-09-18.md"
)
_RETRIEVAL_ANCHOR_REF = (
    "tools/jobsync_quality/fixtures/"
    "avito_v3_generation1_production_retrieval_anchor_v1.json"
)
_RETRIEVAL_MODULE_REF = (
    "tools/jobsync_quality/jobsync_quality/avito_generation_production_retrieval.py"
)
_PLAN_REF = "research/process/JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md"
_MODULE_REF = (
    "tools/jobsync_quality/jobsync_quality/avito_generation_baseline_update.py"
)
_REQUIRED_BINDINGS = {
    _ACCEPTANCE_REF,
    _PLAN_REF,
    _RETRIEVAL_ANCHOR_REF,
    _RETRIEVAL_MODULE_REF,
    _MODULE_REF,
}


class AvitoGenerationBaselineUpdateError(RuntimeError):
    """Raised when the generation-1 baseline update cannot be applied safely."""


def _repo_path(repo_root: Path, ref: str) -> Path:
    path = (repo_root / ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise AvitoGenerationBaselineUpdateError("runtime ref escapes repo root")
    return path


def validate_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "apply_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "target_accept_event_id": _TARGET_EVENT_ID,
        "target_accept_event_digest": _TARGET_EVENT_DIGEST,
        "composite_sweep_id": _COMPOSITE_ID,
        "retrieval_acceptance_ref": _ACCEPTANCE_REF,
        "observation_packet_ref": _PACKET_REF,
        "observation_packet_digest": _PACKET_DIGEST,
        "reconciliation_receipt_ref": _RECON_REF,
        "reconciliation_receipt_digest": _RECON_DIGEST,
        "composite_terminal_ref": _TERMINAL_REF,
        "composite_terminal_digest": _TERMINAL_DIGEST,
        "parent_baseline_ref": _PARENT_BASELINE_REF,
        "parent_baseline_digest": _PARENT_BASELINE_DIGEST,
        "baseline_update_semantic_key": _SEMANTIC_KEY,
        "baseline_update_id": _EVENT_ID,
        "baseline_update_sequence": 1,
        "candidate_baseline_ref": _CANDIDATE_BASELINE_REF,
        "baseline_update_event_ref": _EVENT_REF,
        "apply_receipt_ref": _APPLY_RECEIPT_REF,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_root_total": 133,
        "expected_composite_unique": 133,
        "expected_new": 0,
        "expected_changed": 1,
        "expected_unchanged": 132,
        "expected_not_observed": 2,
        "expected_disappeared_confirmed": 0,
        "expected_parent_baseline_stable": 135,
        "expected_output_baseline_stable": 135,
        "expected_successful_production_sweeps_since_accept": 1,
        "seed_max_successful_sweeps": 1,
        "seed_revalidation_expires_at": _SEED_EXPIRY,
        "carry_forward_not_observed": True,
        "production_delivery_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
    }
    for field, wanted in expected.items():
        if anchor.get(field) != wanted:
            raise AvitoGenerationBaselineUpdateError(
                f"baseline update anchor {field} drifted"
            )

    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list):
        raise AvitoGenerationBaselineUpdateError("baseline update repo bindings missing")
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AvitoGenerationBaselineUpdateError("invalid baseline update binding")
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoGenerationBaselineUpdateError("baseline update binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoGenerationBaselineUpdateError("baseline update binding SHA invalid")
        if ref in seen:
            raise AvitoGenerationBaselineUpdateError(
                f"duplicate baseline update binding: {ref}"
            )
        seen.add(ref)
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoGenerationBaselineUpdateError(
                f"repo binding drifted for {ref}"
            )
    if seen != _REQUIRED_BINDINGS:
        raise AvitoGenerationBaselineUpdateError(
            "baseline update repo binding set drifted"
        )


def _validate_seed_window(anchor: dict[str, Any], terminal: dict[str, Any]) -> None:
    successful = terminal.get("successful_production_sweep_count_delta")
    if successful != anchor["expected_successful_production_sweeps_since_accept"]:
        raise AvitoGenerationBaselineUpdateError(
            "successful production sweep count drifted"
        )
    if successful > anchor["seed_max_successful_sweeps"]:
        raise AvitoGenerationBaselineUpdateError(
            "seed successful-sweep limit exceeded"
        )
    if datetime.now(UTC) >= _parse_timestamp(
        anchor["seed_revalidation_expires_at"],
        "baseline_update.seed_revalidation_expires_at",
    ):
        raise AvitoGenerationBaselineUpdateError(
            "seed revalidation expired before baseline update"
        )


def validate_retrieval_artifacts(
    anchor: dict[str, Any],
    packet: dict[str, Any],
    reconciliation: dict[str, Any],
    terminal: dict[str, Any],
    parent_baseline: dict[str, Any],
) -> None:
    for artifact in (packet, reconciliation, terminal):
        _self_digest(artifact)
    if packet.get("payload_digest") != _PACKET_DIGEST:
        raise AvitoGenerationBaselineUpdateError("observation packet digest drifted")
    if reconciliation.get("payload_digest") != _RECON_DIGEST:
        raise AvitoGenerationBaselineUpdateError(
            "reconciliation receipt digest drifted"
        )
    if terminal.get("payload_digest") != _TERMINAL_DIGEST:
        raise AvitoGenerationBaselineUpdateError("composite terminal digest drifted")
    if jcs_sha256(parent_baseline) != _PARENT_BASELINE_DIGEST:
        raise AvitoGenerationBaselineUpdateError("parent baseline digest drifted")

    packet_expected = {
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "root_total": anchor["expected_root_total"],
        "route_unique_total": anchor["expected_composite_unique"],
        "composite_unique": anchor["expected_composite_unique"],
        "cross_route_duplicate_occurrences": 0,
        "composite_stable": anchor["expected_composite_unique"],
        "composite_provisional": 0,
        "composite_unresolved": 0,
        "new": anchor["expected_new"],
        "changed": anchor["expected_changed"],
        "unchanged": anchor["expected_unchanged"],
        "change_unknown": 0,
        "previous_baseline_stable": anchor["expected_parent_baseline_stable"],
        "not_observed": anchor["expected_not_observed"],
        "disappeared_confirmed": anchor["expected_disappeared_confirmed"],
        "external_write_count": 0,
    }
    for field, wanted in packet_expected.items():
        if packet.get(field) != wanted:
            raise AvitoGenerationBaselineUpdateError(
                f"observation packet {field} drifted"
            )
    records = packet.get("records")
    if not isinstance(records, list) or len(records) != packet["composite_unique"]:
        raise AvitoGenerationBaselineUpdateError(
            "observation packet record cardinality drifted"
        )
    identities = [record.get("record_id") for record in records if isinstance(record, dict)]
    if len(identities) != len(records) or len(set(identities)) != len(records):
        raise AvitoGenerationBaselineUpdateError(
            "observation packet stable identities are not unique"
        )
    if packet["composite_stable"] != (
        packet["new"]
        + packet["changed"]
        + packet["unchanged"]
        + packet["change_unknown"]
    ):
        raise AvitoGenerationBaselineUpdateError(
            "composite stable accounting equation failed"
        )
    if packet["previous_baseline_stable"] != (
        packet["changed"]
        + packet["unchanged"]
        + packet["change_unknown"]
        + packet["not_observed"]
        + packet["disappeared_confirmed"]
    ):
        raise AvitoGenerationBaselineUpdateError(
            "previous baseline accounting equation failed"
        )

    reconciliation_expected = {
        "state": "RECONCILED_EXACT",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "observation_packet_digest": _PACKET_DIGEST,
        "root_total": anchor["expected_root_total"],
        "category_count": 19,
        "exact_url_count": anchor["expected_composite_unique"],
        "missing_count": 0,
        "extra_count": 0,
        "request_count": 20,
        "external_write_count": 0,
    }
    for field, wanted in reconciliation_expected.items():
        if reconciliation.get(field) != wanted:
            raise AvitoGenerationBaselineUpdateError(
                f"reconciliation receipt {field} drifted"
            )

    terminal_expected = {
        "status": "COMPLETE_RECONCILED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "route_count": 20,
        "retrieval_request_count": 20,
        "observation_packet_digest": _PACKET_DIGEST,
        "reconciliation_receipt_digest": _RECON_DIGEST,
        "root_total": anchor["expected_root_total"],
        "composite_unique": anchor["expected_composite_unique"],
        "new": anchor["expected_new"],
        "changed": anchor["expected_changed"],
        "unchanged": anchor["expected_unchanged"],
        "change_unknown": 0,
        "previous_baseline_stable": anchor["expected_parent_baseline_stable"],
        "not_observed": anchor["expected_not_observed"],
        "disappeared_confirmed": anchor["expected_disappeared_confirmed"],
        "successful_production_sweep_count_delta": 1,
        "baseline_update_status": "NOT_APPLIED",
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    for field, wanted in terminal_expected.items():
        if terminal.get(field) != wanted:
            raise AvitoGenerationBaselineUpdateError(
                f"composite terminal {field} drifted"
            )
    _validate_seed_window(anchor, terminal)


def build_candidate_baseline(
    packet: dict[str, Any],
    parent_baseline: dict[str, Any],
    terminal: dict[str, Any],
) -> dict[str, Any]:
    previous_entries = parent_baseline.get("entries")
    if not isinstance(previous_entries, list):
        raise AvitoGenerationBaselineUpdateError("parent baseline entries invalid")
    previous = {
        entry["stable_identity"]: entry
        for entry in previous_entries
        if isinstance(entry, dict) and isinstance(entry.get("stable_identity"), str)
    }
    if len(previous) != parent_baseline.get("stable_identity_count"):
        raise AvitoGenerationBaselineUpdateError(
            "parent baseline stable identity cardinality drifted"
        )

    current_entries: list[dict[str, Any]] = []
    current_ids: set[str] = set()
    for record in packet["records"]:
        identity = record["record_id"]
        if identity in current_ids:
            raise AvitoGenerationBaselineUpdateError(
                "duplicate current stable identity"
            )
        current_ids.add(identity)
        state = record.get("change_state")
        if state not in {"NEW", "CHANGED", "UNCHANGED", "CHANGE_UNKNOWN"}:
            raise AvitoGenerationBaselineUpdateError(
                f"unexpected current change state: {state}"
            )
        current_entries.append(
            {
                "stable_identity": identity,
                "exact_url": record["exact_url"],
                "observed_vacancy_id": record["vacancy_id"],
                "material_projection_digest": record["material_projection_digest"],
                "change_state": state,
            }
        )

    missing_ids = sorted(set(previous) - current_ids)
    if len(missing_ids) != packet["not_observed"]:
        raise AvitoGenerationBaselineUpdateError(
            "NOT_OBSERVED carry-forward cardinality drifted"
        )
    carried_entries: list[dict[str, Any]] = []
    for identity in missing_ids:
        old = previous[identity]
        carried_entries.append(
            {
                "stable_identity": identity,
                "exact_url": old["exact_url"],
                "observed_vacancy_id": old["observed_vacancy_id"],
                "material_projection_digest": old["material_projection_digest"],
                "change_state": "NOT_OBSERVED",
            }
        )

    entries = sorted(
        [*current_entries, *carried_entries],
        key=lambda item: item["stable_identity"],
    )
    baseline: dict[str, Any] = {
        "schema_version": 1,
        "baseline_schema_ref": "jobsync-generation-baseline-v1",
        "baseline_type": "PRODUCTION_UPDATE_CANDIDATE",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "parent_baseline_ref": _PARENT_BASELINE_REF,
        "parent_baseline_digest": _PARENT_BASELINE_DIGEST,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_terminal_ref": _TERMINAL_REF,
        "composite_terminal_digest": _TERMINAL_DIGEST,
        "observation_packet_ref": _PACKET_REF,
        "observation_packet_digest": _PACKET_DIGEST,
        "stable_identity_count": len(entries),
        "observed_stable_identity_count": len(current_entries),
        "not_observed_carry_forward_count": len(carried_entries),
        "provisional_identity_count": 0,
        "unresolved_identity_count": 0,
        "entries": entries,
        "created_from_terminal_at": terminal["ended_at"],
        "baseline_authority": False,
    }
    baseline["payload_digest"] = jcs_sha256(baseline)
    return baseline


def validate_candidate_baseline(
    baseline: dict[str, Any],
    packet: dict[str, Any],
    parent_baseline: dict[str, Any],
) -> None:
    _self_digest(baseline)
    expected = {
        "baseline_schema_ref": "jobsync-generation-baseline-v1",
        "baseline_type": "PRODUCTION_UPDATE_CANDIDATE",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "parent_baseline_ref": _PARENT_BASELINE_REF,
        "parent_baseline_digest": _PARENT_BASELINE_DIGEST,
        "composite_sweep_id": _COMPOSITE_ID,
        "composite_terminal_ref": _TERMINAL_REF,
        "composite_terminal_digest": _TERMINAL_DIGEST,
        "observation_packet_ref": _PACKET_REF,
        "observation_packet_digest": _PACKET_DIGEST,
        "stable_identity_count": parent_baseline["stable_identity_count"],
        "observed_stable_identity_count": packet["composite_stable"],
        "not_observed_carry_forward_count": packet["not_observed"],
        "provisional_identity_count": 0,
        "unresolved_identity_count": 0,
        "baseline_authority": False,
    }
    for field, wanted in expected.items():
        if baseline.get(field) != wanted:
            raise AvitoGenerationBaselineUpdateError(
                f"candidate baseline {field} drifted"
            )
    entries = baseline.get("entries")
    if not isinstance(entries, list) or len(entries) != baseline["stable_identity_count"]:
        raise AvitoGenerationBaselineUpdateError(
            "candidate baseline entry cardinality drifted"
        )
    identities = [entry.get("stable_identity") for entry in entries if isinstance(entry, dict)]
    if len(identities) != len(entries) or len(set(identities)) != len(entries):
        raise AvitoGenerationBaselineUpdateError(
            "candidate baseline identities are not unique"
        )


def build_update_event(
    candidate_baseline: dict[str, Any],
    applied_at: datetime,
) -> dict[str, Any]:
    if applied_at.tzinfo is None or applied_at.utcoffset() is None:
        raise AvitoGenerationBaselineUpdateError("applied_at must be timezone-aware")
    fencing_token = hashlib.sha256(
        f"{_SEMANTIC_KEY}|0|{_TARGET_EVENT_DIGEST}".encode()
    ).hexdigest()
    event: dict[str, Any] = {
        "schema_version": 1,
        "baseline_update_schema_ref": "jobsync-baseline-update-v1",
        "baseline_update_id": _EVENT_ID,
        "semantic_key": _SEMANTIC_KEY,
        "baseline_update_sequence": 1,
        "previous_baseline_update_id_or_NONE": None,
        "status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "parent_baseline_ref": _PARENT_BASELINE_REF,
        "expected_parent_digest": _PARENT_BASELINE_DIGEST,
        "candidate_baseline_ref": _CANDIDATE_BASELINE_REF,
        "candidate_baseline_digest": candidate_baseline["payload_digest"],
        "candidate_baseline_stable_identity_count": candidate_baseline[
            "stable_identity_count"
        ],
        "not_observed_carry_forward_count": candidate_baseline[
            "not_observed_carry_forward_count"
        ],
        "composite_sweep_ref": _TERMINAL_REF,
        "composite_sweep_digest": _TERMINAL_DIGEST,
        "observation_packet_ref": _PACKET_REF,
        "observation_packet_digest": _PACKET_DIGEST,
        "reconciliation_receipt_ref": _RECON_REF,
        "reconciliation_receipt_digest": _RECON_DIGEST,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "lease_or_fencing_token": fencing_token,
        "applied_at": _iso(applied_at),
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def validate_update_event(
    event: dict[str, Any],
    candidate_baseline: dict[str, Any],
) -> None:
    _self_digest(event)
    expected = {
        "baseline_update_schema_ref": "jobsync-baseline-update-v1",
        "baseline_update_id": _EVENT_ID,
        "semantic_key": _SEMANTIC_KEY,
        "baseline_update_sequence": 1,
        "previous_baseline_update_id_or_NONE": None,
        "status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "parent_baseline_ref": _PARENT_BASELINE_REF,
        "expected_parent_digest": _PARENT_BASELINE_DIGEST,
        "candidate_baseline_ref": _CANDIDATE_BASELINE_REF,
        "candidate_baseline_digest": candidate_baseline["payload_digest"],
        "candidate_baseline_stable_identity_count": candidate_baseline[
            "stable_identity_count"
        ],
        "not_observed_carry_forward_count": candidate_baseline[
            "not_observed_carry_forward_count"
        ],
        "composite_sweep_ref": _TERMINAL_REF,
        "composite_sweep_digest": _TERMINAL_DIGEST,
        "observation_packet_ref": _PACKET_REF,
        "observation_packet_digest": _PACKET_DIGEST,
        "reconciliation_receipt_ref": _RECON_REF,
        "reconciliation_receipt_digest": _RECON_DIGEST,
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": _TARGET_EVENT_ID,
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    for field, wanted in expected.items():
        if event.get(field) != wanted:
            raise AvitoGenerationBaselineUpdateError(
                f"baseline update event {field} drifted"
            )
    token = event.get("lease_or_fencing_token")
    if not isinstance(token, str) or len(token) != 64:
        raise AvitoGenerationBaselineUpdateError(
            "baseline update fencing token is invalid"
        )
    _parse_timestamp(event.get("applied_at"), "baseline_update.applied_at")


def _validate_singleton_namespace(path: Path, label: str) -> None:
    directory = path.parent
    if not directory.exists():
        return
    if not directory.is_dir():
        raise AvitoGenerationBaselineUpdateError(f"{label} is not a directory")
    entries = list(directory.iterdir())
    if entries and entries != [path]:
        raise AvitoGenerationBaselineUpdateError(
            f"{label} contains divergent state"
        )


def _validate_retrieval_terminal_namespace(repo_root: Path) -> None:
    terminal_path = _repo_path(repo_root, _TERMINAL_REF)
    _validate_singleton_namespace(
        terminal_path,
        "generation-1 composite terminal namespace",
    )


def _apply_receipt(
    event: dict[str, Any],
    candidate_baseline: dict[str, Any],
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "apply_version": 1,
        "state": "PASS_GENERATION_BASELINE_UPDATE_APPLY",
        "baseline_update_status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "composite_sweep_id": _COMPOSITE_ID,
        "baseline_update_id": _EVENT_ID,
        "baseline_update_semantic_key": _SEMANTIC_KEY,
        "baseline_update_event_ref": _EVENT_REF,
        "baseline_update_event_digest": event["payload_digest"],
        "authoritative_baseline_ref": _CANDIDATE_BASELINE_REF,
        "authoritative_baseline_digest": candidate_baseline["payload_digest"],
        "authoritative_baseline_stable_identity_count": candidate_baseline[
            "stable_identity_count"
        ],
        "observed_stable_identity_count": candidate_baseline[
            "observed_stable_identity_count"
        ],
        "not_observed_carry_forward_count": candidate_baseline[
            "not_observed_carry_forward_count"
        ],
        "lineage_mutation_fence_epoch": 0,
        "coverage_authority": True,
        "production_delivery_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "production_delivery_mutation_count": 0,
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

    packet = _load_json(_repo_path(repo_root, _PACKET_REF))
    reconciliation = _load_json(_repo_path(repo_root, _RECON_REF))
    terminal = _load_json(_repo_path(repo_root, _TERMINAL_REF))
    parent_baseline = _load_json(_repo_path(repo_root, _PARENT_BASELINE_REF))
    validate_retrieval_artifacts(
        anchor,
        packet,
        reconciliation,
        terminal,
        parent_baseline,
    )
    candidate = build_candidate_baseline(packet, parent_baseline, terminal)
    validate_candidate_baseline(candidate, packet, parent_baseline)

    candidate_path = _repo_path(repo_root, _CANDIDATE_BASELINE_REF)
    event_path = _repo_path(repo_root, _EVENT_REF)
    receipt_path = _repo_path(repo_root, _APPLY_RECEIPT_REF)
    _validate_retrieval_terminal_namespace(repo_root)
    _validate_singleton_namespace(
        candidate_path,
        "generation-1 baseline candidate namespace",
    )
    _validate_singleton_namespace(
        event_path,
        "generation-1 baseline update event namespace",
    )

    if event_path.is_file():
        if not candidate_path.is_file():
            raise AvitoGenerationBaselineUpdateError(
                "baseline update event exists without candidate baseline"
            )
        observed_candidate = _load_json(candidate_path)
        validate_candidate_baseline(observed_candidate, packet, parent_baseline)
        if canonical_jcs_bytes(observed_candidate) != canonical_jcs_bytes(candidate):
            raise AvitoGenerationBaselineUpdateError(
                "authoritative baseline payload drifted"
            )
        event = _load_json(event_path)
        validate_update_event(event, observed_candidate)
        receipt = _apply_receipt(event, observed_candidate)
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
            "baseline_update_status": "READY_NOT_APPLIED",
            "source_id": _SOURCE,
            "coverage_target_lineage_id": _LINEAGE,
            "target_authority_generation": 1,
            "composite_sweep_id": _COMPOSITE_ID,
            "candidate_baseline_digest": candidate["payload_digest"],
            "candidate_baseline_stable_identity_count": candidate[
                "stable_identity_count"
            ],
            "not_observed_carry_forward_count": candidate[
                "not_observed_carry_forward_count"
            ],
            "external_write_count": 0,
        }

    with source_authority_lock(br_root):
        _validate_current_heads(br_root)
        _validate_seed_window(anchor, terminal)
        _validate_retrieval_terminal_namespace(repo_root)
        _validate_singleton_namespace(
            candidate_path,
            "generation-1 baseline candidate namespace",
        )
        _validate_singleton_namespace(
            event_path,
            "generation-1 baseline update event namespace",
        )
        _materialize_exact(candidate_path, candidate)
        readback_candidate = _load_json(candidate_path)
        validate_candidate_baseline(readback_candidate, packet, parent_baseline)
        if canonical_jcs_bytes(readback_candidate) != canonical_jcs_bytes(candidate):
            raise AvitoGenerationBaselineUpdateError(
                "candidate baseline exact read-back failed"
            )

        event = build_update_event(readback_candidate, datetime.now(UTC))
        validate_update_event(event, readback_candidate)
        _materialize_exact(event_path, event)
        readback_event = _load_json(event_path)
        validate_update_event(readback_event, readback_candidate)
        if readback_event["payload_digest"] != event["payload_digest"]:
            raise AvitoGenerationBaselineUpdateError(
                "baseline update event exact read-back failed"
            )
        receipt = _apply_receipt(readback_event, readback_candidate)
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
