from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.avito_generation_delivery_apply import (
    _build_receipt as build_delivery_apply_receipt,
)
from jobsync_quality.avito_generation_delivery_apply import (
    _validate_current_trust_and_handoff,
    build_delivery_artifacts,
    validate_delivery_artifacts,
    validate_delivery_event,
)
from jobsync_quality.avito_generation_delivery_apply import (
    validate_anchor as validate_delivery_anchor,
)
from jobsync_quality.avito_generation_sweep_start_apply import source_authority_lock
from jobsync_quality.avito_production_handoff_acceptance import (
    validate_contract as validate_production_handoff_contract,
)
from jobsync_quality.avito_target_accept_apply import _materialize_exact
from jobsync_quality.avito_target_accept_readiness import (
    _git_blob_sha,
    _iso,
    _load_json,
)
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_GENERATION = 1
_DELIVERY_ID = "delivery-g1-b52365b66fed3ffd"
_DELIVERY_SEQUENCE = 1
_DELIVERY_EVENT_DIGEST = (
    "45db08b9ec87786e982956201ab8f5922e84ff9539e4ef454e05a5505f4cadb4"
)
_PACKET_DIGEST = "bd38e7b04eae8bf9b4d10d17499f8042ade000dd1394cab6c8a4a0ea62a2eaf0"
_MANIFEST_DIGEST = "61409d089f051614fa651ff3e46ee58af155ee5e19e0d9a26abef9750c615dae"
_DELIVERY_RECEIPT_DIGEST = (
    "d5eb02e26a285aa8cd5d00b9c79dc8963b294896be2211012946dc21ec132a06"
)
_EXPECTED_OBSERVATION_COUNT = 133
_WATERMARK_BEFORE = 0
_WATERMARK_AFTER = 1

_DOWNSTREAM_OWNER_ID = "jobsync-normalization-intake-v1"
_DOWNSTREAM_OWNER_SCOPE = "HANDOFF_INTAKE_ONLY"
_DOWNSTREAM_MUTATION_KEY = (
    f"{_SOURCE}|{_LINEAGE}|{_GENERATION}|{_DELIVERY_ID}|{_PACKET_DIGEST}"
)
_DOWNSTREAM_MUTATION_ID = (
    "normalization-intake-g1-"
    + hashlib.sha256(_DOWNSTREAM_MUTATION_KEY.encode()).hexdigest()[:16]
)
_CONSUMER_SEMANTIC_KEY = (
    f"{_SOURCE}|{_LINEAGE}|{_GENERATION}|{_DELIVERY_ID}|consume-pass"
)
_CONSUMER_EVENT_ID = (
    "consume-pass-g1-"
    + hashlib.sha256(_CONSUMER_SEMANTIC_KEY.encode()).hexdigest()[:16]
)

_DELIVERY_ACCEPTANCE_REF = (
    "research/process/"
    "JOBSYNC_AVITO_V3_GENERATION1_DELIVERY_ACCEPTANCE_2026-09-18.md"
)
_DELIVERY_ANCHOR_REF = (
    "tools/jobsync_quality/fixtures/avito_v3_generation1_delivery_apply_anchor_v1.json"
)
_DELIVERY_MODULE_REF = (
    "tools/jobsync_quality/jobsync_quality/avito_generation_delivery_apply.py"
)
_PRODUCTION_HANDOFF_CONTRACT_REF = (
    "tools/jobsync_quality/fixtures/avito_production_handoff_contract_v1.json"
)
_SOURCING_PROCESS_REF = "research/process/SOURCING_PROCESS_V2_1.md"
_PLAN_REF = "research/process/JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md"
_MODULE_REF = "tools/jobsync_quality/jobsync_quality/avito_generation_consumer_apply.py"

_OBSERVATION_PACKET_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/composite_sweeps/artifacts/"
    "composite-sweep-g1-468543a3e4c53e94/observation_packet.json"
)
_DELIVERY_EVENT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/deliveries/events/"
    f"{_DELIVERY_ID}.json"
)
_DELIVERY_PACKET_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/deliveries/packets/"
    f"{_DELIVERY_ID}.packet.json"
)
_HANDOFF_MANIFEST_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/deliveries/manifests/"
    f"{_DELIVERY_ID}.manifest.json"
)
_DELIVERY_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "generation1_delivery_apply_v1/delivery_apply_receipt.json"
)
_DOWNSTREAM_INTAKE_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/normalization_intake/mutations/"
    f"{_DOWNSTREAM_MUTATION_ID}.json"
)
_CONSUMER_EVENT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/consumer_events/"
    f"{_CONSUMER_EVENT_ID}.json"
)
_APPLY_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "generation1_consumer_apply_v1/consumer_apply_receipt.json"
)

_REQUIRED_BINDINGS = {
    _DELIVERY_ACCEPTANCE_REF,
    _DELIVERY_ANCHOR_REF,
    _DELIVERY_MODULE_REF,
    _PRODUCTION_HANDOFF_CONTRACT_REF,
    _SOURCING_PROCESS_REF,
    _PLAN_REF,
    _MODULE_REF,
}

_FORBIDDEN_DOWNSTREAM_FIELDS = {
    "application_stage",
    "application_status",
    "eligibility",
    "fit",
    "opportunity_id",
    "ready",
    "resume_version",
    "submission_id",
}


class AvitoGenerationConsumerApplyError(RuntimeError):
    """Raised when generation-1 consumer mutation cannot be applied safely."""


def _repo_path(repo_root: Path, ref: str) -> Path:
    path = (repo_root / ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise AvitoGenerationConsumerApplyError("runtime ref escapes repo root")
    return path


def validate_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "apply_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": _DELIVERY_SEQUENCE,
        "delivery_event_ref": _DELIVERY_EVENT_REF,
        "delivery_event_digest": _DELIVERY_EVENT_DIGEST,
        "delivery_packet_ref": _DELIVERY_PACKET_REF,
        "delivery_packet_digest": _PACKET_DIGEST,
        "handoff_manifest_ref": _HANDOFF_MANIFEST_REF,
        "handoff_manifest_digest": _MANIFEST_DIGEST,
        "delivery_apply_receipt_ref": _DELIVERY_RECEIPT_REF,
        "delivery_apply_receipt_digest": _DELIVERY_RECEIPT_DIGEST,
        "delivery_acceptance_ref": _DELIVERY_ACCEPTANCE_REF,
        "expected_observation_count": _EXPECTED_OBSERVATION_COUNT,
        "consumer_watermark_before": _WATERMARK_BEFORE,
        "consumer_watermark_after": _WATERMARK_AFTER,
        "downstream_owner_id": _DOWNSTREAM_OWNER_ID,
        "downstream_owner_scope": _DOWNSTREAM_OWNER_SCOPE,
        "downstream_process_ref": _SOURCING_PROCESS_REF,
        "downstream_mutation_key": _DOWNSTREAM_MUTATION_KEY,
        "downstream_mutation_id": _DOWNSTREAM_MUTATION_ID,
        "downstream_intake_ref": _DOWNSTREAM_INTAKE_REF,
        "consumer_event_id": _CONSUMER_EVENT_ID,
        "consumer_event_ref": _CONSUMER_EVENT_REF,
        "apply_receipt_ref": _APPLY_RECEIPT_REF,
        "passed_to_normalization_count": _EXPECTED_OBSERVATION_COUNT,
        "duplicate_count": 0,
        "hold_source_count": 0,
        "hold_identity_or_dup_verify_count": 0,
        "rejected_invalid_count": 0,
        "unresolved_actionable_count": 0,
        "automated_source_sweep_log_authority": False,
        "external_write_count": 0,
    }
    for field, wanted in expected.items():
        if anchor.get(field) != wanted:
            raise AvitoGenerationConsumerApplyError(
                f"consumer apply anchor {field} drifted"
            )

    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list):
        raise AvitoGenerationConsumerApplyError("consumer repo bindings missing")
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AvitoGenerationConsumerApplyError("invalid consumer repo binding")
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoGenerationConsumerApplyError("consumer binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoGenerationConsumerApplyError("consumer binding SHA invalid")
        if ref in seen:
            raise AvitoGenerationConsumerApplyError(
                f"duplicate consumer repo binding: {ref}"
            )
        seen.add(ref)
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoGenerationConsumerApplyError(
                f"repo binding drifted for {ref}"
            )
    if seen != _REQUIRED_BINDINGS:
        raise AvitoGenerationConsumerApplyError(
            "consumer repo binding set drifted"
        )


def _validate_singleton(path: Path, label: str) -> None:
    directory = path.parent
    if not directory.exists():
        return
    if not directory.is_dir():
        raise AvitoGenerationConsumerApplyError(f"{label} is not a directory")
    entries = sorted(directory.iterdir())
    if entries and entries != [path]:
        raise AvitoGenerationConsumerApplyError(f"{label} contains divergent state")


def _load_and_validate_delivery(
    repo_root: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    delivery_anchor = _load_json(_repo_path(repo_root, _DELIVERY_ANCHOR_REF))
    validate_delivery_anchor(repo_root, delivery_anchor)

    observation_packet = _load_json(_repo_path(repo_root, _OBSERVATION_PACKET_REF))
    packet = _load_json(_repo_path(repo_root, _DELIVERY_PACKET_REF))
    manifest = _load_json(_repo_path(repo_root, _HANDOFF_MANIFEST_REF))
    event = _load_json(_repo_path(repo_root, _DELIVERY_EVENT_REF))
    receipt = _load_json(_repo_path(repo_root, _DELIVERY_RECEIPT_REF))
    production_contract = _load_json(
        _repo_path(repo_root, _PRODUCTION_HANDOFF_CONTRACT_REF)
    )
    validate_production_handoff_contract(repo_root, production_contract)

    validate_delivery_artifacts(
        packet,
        manifest,
        observation_packet,
        production_contract,
    )
    validate_delivery_event(event, packet, manifest)
    expected_packet, expected_manifest = build_delivery_artifacts(
        observation_packet,
        production_contract,
    )
    if canonical_jcs_bytes(packet) != canonical_jcs_bytes(expected_packet):
        raise AvitoGenerationConsumerApplyError("delivery packet content drifted")
    if canonical_jcs_bytes(manifest) != canonical_jcs_bytes(expected_manifest):
        raise AvitoGenerationConsumerApplyError("handoff manifest content drifted")

    expected_receipt = build_delivery_apply_receipt(event, packet, manifest)
    if canonical_jcs_bytes(receipt) != canonical_jcs_bytes(expected_receipt):
        raise AvitoGenerationConsumerApplyError("delivery apply receipt drifted")

    expected = {
        "delivery_status": "APPLIED",
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": 1,
        "delivery_event_digest": _DELIVERY_EVENT_DIGEST,
        "delivery_packet_digest": _PACKET_DIGEST,
        "handoff_manifest_digest": _MANIFEST_DIGEST,
        "observation_count": _EXPECTED_OBSERVATION_COUNT,
        "consumer_watermark": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    for field, wanted in expected.items():
        if receipt.get(field) != wanted:
            raise AvitoGenerationConsumerApplyError(
                f"delivery receipt {field} drifted"
            )
    if receipt.get("payload_digest") != _DELIVERY_RECEIPT_DIGEST:
        raise AvitoGenerationConsumerApplyError(
            "delivery receipt payload digest drifted"
        )
    if event.get("payload_digest") != _DELIVERY_EVENT_DIGEST:
        raise AvitoGenerationConsumerApplyError("delivery event digest drifted")
    if packet.get("payload_digest") != _PACKET_DIGEST:
        raise AvitoGenerationConsumerApplyError("delivery packet digest drifted")
    if manifest.get("payload_digest") != _MANIFEST_DIGEST:
        raise AvitoGenerationConsumerApplyError("handoff manifest digest drifted")
    return packet, manifest, event


def build_downstream_intake(
    packet: dict[str, Any],
    manifest: dict[str, Any],
    delivery_event: dict[str, Any],
) -> dict[str, Any]:
    records = packet.get("records")
    if not isinstance(records, list) or len(records) != _EXPECTED_OBSERVATION_COUNT:
        raise AvitoGenerationConsumerApplyError(
            "downstream intake packet cardinality drifted"
        )
    for record in records:
        if not isinstance(record, dict):
            raise AvitoGenerationConsumerApplyError(
                "downstream intake record is invalid"
            )
        forbidden = set(record) & _FORBIDDEN_DOWNSTREAM_FIELDS
        if forbidden:
            raise AvitoGenerationConsumerApplyError(
                f"downstream intake contains application state fields: {sorted(forbidden)}"
            )
        if record.get("qualification_state") != "UNASSESSED":
            raise AvitoGenerationConsumerApplyError(
                "consumer cannot pre-qualify intake records"
            )

    intake: dict[str, Any] = {
        "schema_version": 1,
        "owner_schema_ref": _DOWNSTREAM_OWNER_ID,
        "owner_scope": _DOWNSTREAM_OWNER_SCOPE,
        "process_ref": _SOURCING_PROCESS_REF,
        "intake_state": "RECEIVED_FOR_NORMALIZATION",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "downstream_mutation_id": _DOWNSTREAM_MUTATION_ID,
        "downstream_mutation_key": _DOWNSTREAM_MUTATION_KEY,
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": 1,
        "delivery_event_ref": _DELIVERY_EVENT_REF,
        "delivery_event_digest": delivery_event["payload_digest"],
        "delivery_packet_ref": _DELIVERY_PACKET_REF,
        "delivery_packet_digest": packet["payload_digest"],
        "handoff_manifest_ref": _HANDOFF_MANIFEST_REF,
        "handoff_manifest_digest": manifest["payload_digest"],
        "received_observation_count": len(records),
        "records": records,
        "eligibility_or_fit_decision_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    intake["payload_digest"] = jcs_sha256(intake)
    return intake


def validate_downstream_intake(
    intake: dict[str, Any],
    packet: dict[str, Any],
    manifest: dict[str, Any],
    delivery_event: dict[str, Any],
) -> None:
    expected = build_downstream_intake(packet, manifest, delivery_event)
    if canonical_jcs_bytes(intake) != canonical_jcs_bytes(expected):
        raise AvitoGenerationConsumerApplyError(
            "downstream normalization intake drifted"
        )


def build_consumer_event(
    intake: dict[str, Any],
    applied_at: datetime,
) -> dict[str, Any]:
    if applied_at.tzinfo is None or applied_at.utcoffset() is None:
        raise AvitoGenerationConsumerApplyError("applied_at must be timezone-aware")
    fencing_token = hashlib.sha256(
        f"{_CONSUMER_SEMANTIC_KEY}|0|{_DELIVERY_EVENT_DIGEST}".encode()
    ).hexdigest()
    event: dict[str, Any] = {
        "consumer_event_schema_version": 1,
        "consumer_event_id": _CONSUMER_EVENT_ID,
        "consumer_event_sequence": 1,
        "previous_consumer_event_id_or_NONE": None,
        "expected_previous_consumer_event_digest_or_NONE": None,
        "source_id": _SOURCE,
        "target_lineage_id": _LINEAGE,
        "generation": 1,
        "event_type": "CONSUME_PASS",
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": 1,
        "delivery_digest": _DELIVERY_EVENT_DIGEST,
        "original_consumer_event_ref_or_NONE": None,
        "watermark_before": 0,
        "watermark_after": 1,
        "packet_id_or_NONE": _DELIVERY_ID,
        "packet_digest_or_NONE": _PACKET_DIGEST,
        "downstream_mutation_key_or_NONE": _DOWNSTREAM_MUTATION_KEY,
        "downstream_readback_ref_or_NONE": _DOWNSTREAM_INTAKE_REF,
        "downstream_readback_digest_or_NONE": intake["payload_digest"],
        "received_observation_count": _EXPECTED_OBSERVATION_COUNT,
        "passed_to_normalization_count": _EXPECTED_OBSERVATION_COUNT,
        "duplicate_count": 0,
        "hold_source_count": 0,
        "hold_identity_or_dup_verify_count": 0,
        "rejected_invalid_count": 0,
        "reconciliation_evidence_refs": [
            _HANDOFF_MANIFEST_REF,
            _DELIVERY_ACCEPTANCE_REF,
        ],
        "unresolved_actionable_count": 0,
        "no_downstream_mutation": False,
        "effective_trust_status_at_consume": "TRUSTED_FOR_COVERAGE",
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": (
            "target-accept-g1-a0700a54160d656e"
        ),
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "lease_or_fencing_token": fencing_token,
        "status": "APPLIED",
        "applied_at": _iso(applied_at),
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 1,
        "downstream_normalization_mutation_count": 1,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = jcs_sha256(event)
    return event


def validate_consumer_event(
    event: dict[str, Any],
    intake: dict[str, Any],
) -> None:
    digest = event.get("payload_digest")
    if not isinstance(digest, str):
        raise AvitoGenerationConsumerApplyError("consumer event digest missing")
    preimage = {key: value for key, value in event.items() if key != "payload_digest"}
    if jcs_sha256(preimage) != digest:
        raise AvitoGenerationConsumerApplyError("consumer event self-digest invalid")

    expected = {
        "consumer_event_schema_version": 1,
        "consumer_event_id": _CONSUMER_EVENT_ID,
        "consumer_event_sequence": 1,
        "previous_consumer_event_id_or_NONE": None,
        "expected_previous_consumer_event_digest_or_NONE": None,
        "source_id": _SOURCE,
        "target_lineage_id": _LINEAGE,
        "generation": 1,
        "event_type": "CONSUME_PASS",
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": 1,
        "delivery_digest": _DELIVERY_EVENT_DIGEST,
        "original_consumer_event_ref_or_NONE": None,
        "watermark_before": 0,
        "watermark_after": 1,
        "packet_id_or_NONE": _DELIVERY_ID,
        "packet_digest_or_NONE": _PACKET_DIGEST,
        "downstream_mutation_key_or_NONE": _DOWNSTREAM_MUTATION_KEY,
        "downstream_readback_ref_or_NONE": _DOWNSTREAM_INTAKE_REF,
        "downstream_readback_digest_or_NONE": intake["payload_digest"],
        "received_observation_count": _EXPECTED_OBSERVATION_COUNT,
        "passed_to_normalization_count": _EXPECTED_OBSERVATION_COUNT,
        "duplicate_count": 0,
        "hold_source_count": 0,
        "hold_identity_or_dup_verify_count": 0,
        "rejected_invalid_count": 0,
        "unresolved_actionable_count": 0,
        "no_downstream_mutation": False,
        "effective_trust_status_at_consume": "TRUSTED_FOR_COVERAGE",
        "expected_lineage_mutation_fence_epoch": 0,
        "expected_target_transition_head_event_id": (
            "target-accept-g1-a0700a54160d656e"
        ),
        "expected_cutover_head_event_id_or_NONE": None,
        "expected_source_global_head_event_id_or_NONE": None,
        "status": "APPLIED",
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 1,
        "downstream_normalization_mutation_count": 1,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
    }
    for field, wanted in expected.items():
        if event.get(field) != wanted:
            raise AvitoGenerationConsumerApplyError(
                f"consumer event {field} drifted"
            )
    refs = event.get("reconciliation_evidence_refs")
    if refs != [_HANDOFF_MANIFEST_REF, _DELIVERY_ACCEPTANCE_REF]:
        raise AvitoGenerationConsumerApplyError(
            "consumer reconciliation evidence drifted"
        )
    token = event.get("lease_or_fencing_token")
    if not isinstance(token, str) or len(token) != 64:
        raise AvitoGenerationConsumerApplyError("consumer fencing token invalid")

    received = event["received_observation_count"]
    accounted = (
        event["passed_to_normalization_count"]
        + event["duplicate_count"]
        + event["hold_source_count"]
        + event["hold_identity_or_dup_verify_count"]
    )
    if received != accounted:
        raise AvitoGenerationConsumerApplyError(
            "consumer observation accounting failed"
        )


def _build_receipt(
    event: dict[str, Any],
    intake: dict[str, Any],
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "apply_version": 1,
        "state": "PASS_GENERATION_CONSUMER_APPLY",
        "consumer_status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "delivery_id": _DELIVERY_ID,
        "delivery_sequence": 1,
        "delivery_event_digest": _DELIVERY_EVENT_DIGEST,
        "delivery_packet_digest": _PACKET_DIGEST,
        "handoff_manifest_digest": _MANIFEST_DIGEST,
        "consumer_event_id": _CONSUMER_EVENT_ID,
        "consumer_event_ref": _CONSUMER_EVENT_REF,
        "consumer_event_digest": event["payload_digest"],
        "consumer_watermark_before": 0,
        "consumer_watermark_after": 1,
        "downstream_owner_id": _DOWNSTREAM_OWNER_ID,
        "downstream_mutation_key": _DOWNSTREAM_MUTATION_KEY,
        "downstream_intake_ref": _DOWNSTREAM_INTAKE_REF,
        "downstream_readback_digest": intake["payload_digest"],
        "downstream_readback_confirmed": True,
        "received_observation_count": _EXPECTED_OBSERVATION_COUNT,
        "passed_to_normalization_count": _EXPECTED_OBSERVATION_COUNT,
        "rejected_invalid_count": 0,
        "effective_trust_status_at_consume": "TRUSTED_FOR_COVERAGE",
        "lineage_mutation_fence_epoch": 0,
        "coverage_authority": True,
        "automated_source_sweep_log_authority": False,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 1,
        "downstream_normalization_mutation_count": 1,
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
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
    packet, manifest, delivery_event = _load_and_validate_delivery(repo_root)

    intake = build_downstream_intake(packet, manifest, delivery_event)
    intake_path = _repo_path(repo_root, _DOWNSTREAM_INTAKE_REF)
    event_path = _repo_path(repo_root, _CONSUMER_EVENT_REF)
    receipt_path = _repo_path(repo_root, _APPLY_RECEIPT_REF)
    _validate_singleton(intake_path, "normalization intake mutation namespace")
    _validate_singleton(event_path, "consumer event namespace")

    if event_path.is_file():
        if not intake_path.is_file():
            raise AvitoGenerationConsumerApplyError(
                "consumer event exists without downstream intake"
            )
        observed_intake = _load_json(intake_path)
        validate_downstream_intake(
            observed_intake,
            packet,
            manifest,
            delivery_event,
        )
        event = _load_json(event_path)
        validate_consumer_event(event, observed_intake)
        receipt = _build_receipt(event, observed_intake)
        _materialize_exact(receipt_path, receipt)
        return {
            **receipt,
            "execution_result": "READBACK_NOOP",
            "apply_receipt_path": str(receipt_path),
        }

    if not apply:
        return {
            "schema_version": 1,
            "state": "READY_TO_APPLY_NOT_APPLIED",
            "consumer_status": "READY_NOT_APPLIED",
            "delivery_id": _DELIVERY_ID,
            "consumer_watermark_before": 0,
            "consumer_watermark_after": 1,
            "downstream_mutation_key": _DOWNSTREAM_MUTATION_KEY,
            "downstream_intake_digest": intake["payload_digest"],
            "received_observation_count": _EXPECTED_OBSERVATION_COUNT,
            "source_sweep_log_mutation_count": 0,
            "external_write_count": 0,
        }

    with source_authority_lock(br_root):
        current = datetime.now(UTC)
        _validate_current_trust_and_handoff(repo_root, br_root, current)
        packet, manifest, delivery_event = _load_and_validate_delivery(repo_root)
        intake = build_downstream_intake(packet, manifest, delivery_event)
        _validate_singleton(intake_path, "normalization intake mutation namespace")
        _validate_singleton(event_path, "consumer event namespace")

        _materialize_exact(intake_path, intake)
        readback_intake = _load_json(intake_path)
        validate_downstream_intake(
            readback_intake,
            packet,
            manifest,
            delivery_event,
        )

        event = build_consumer_event(readback_intake, current)
        validate_consumer_event(event, readback_intake)
        _materialize_exact(event_path, event)
        readback_event = _load_json(event_path)
        validate_consumer_event(readback_event, readback_intake)
        if readback_event.get("payload_digest") != event["payload_digest"]:
            raise AvitoGenerationConsumerApplyError(
                "consumer event exact read-back failed"
            )
        receipt = _build_receipt(readback_event, readback_intake)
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