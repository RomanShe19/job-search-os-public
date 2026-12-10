from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.avito_generation_consumer_apply import (
    _APPLY_RECEIPT_REF as _CONSUMER_RECEIPT_REF,
)
from jobsync_quality.avito_generation_consumer_apply import (
    _CONSUMER_EVENT_REF,
    _DOWNSTREAM_INTAKE_REF,
    _load_and_validate_delivery,
    _repo_path,
    build_downstream_intake,
    validate_consumer_event,
    validate_downstream_intake,
)
from jobsync_quality.avito_generation_consumer_apply import (
    _build_receipt as build_consumer_receipt,
)
from jobsync_quality.avito_generation_consumer_apply import (
    validate_anchor as validate_consumer_anchor,
)
from jobsync_quality.avito_generation_delivery_apply import (
    _TARGET_EVENT_REF,
    _validate_baseline_state,
    _validate_completed_route_ledger,
)
from jobsync_quality.avito_generation_production_retrieval import _validate_current_heads
from jobsync_quality.avito_generation_trust import (
    AvitoGenerationTrustHold,
    validate_seed_clock,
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
_CONSUMER_EVENT_DIGEST = (
    "1265c51af9e8bd77da1c3fe06202b4dcf26c4fe5b11fa3b10e108c5004b09d80"
)
_DOWNSTREAM_READBACK_DIGEST = (
    "763d6f75b82e6c4cb9aab33dcd78cf0c7c8836a2322415a7ffa554f8c69bec66"
)
_CONSUMER_RECEIPT_DIGEST = (
    "fd2d4b2ef56ae811488cddf9ef98cab95a53fa6d83d914c438775b6d4e71f12a"
)
_EXPECTED_COUNT = 133
_EXPECTED_WATERMARK = 1

_CONSUMER_ACCEPTANCE_REF = (
    "research/process/"
    "JOBSYNC_AVITO_V3_GENERATION1_CONSUMER_ACCEPTANCE_2026-09-18.md"
)
_ACCELERATION_DECISION_REF = (
    "research/process/JOBSYNC_ACCELERATED_EXECUTION_DECISION_2026-09-19.md"
)
_CONSUMER_ANCHOR_REF = (
    "tools/jobsync_quality/fixtures/avito_v3_generation1_consumer_apply_anchor_v1.json"
)
_CONSUMER_MODULE_REF = (
    "tools/jobsync_quality/jobsync_quality/avito_generation_consumer_apply.py"
)
_PLAN_REF = "research/process/JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md"
_MODULE_REF = "tools/jobsync_quality/jobsync_quality/avito_source_closeout.py"
_CLOSEOUT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/operability/"
    "source_closeout_v1.json"
)

_REQUIRED_BINDINGS = {
    _CONSUMER_ACCEPTANCE_REF,
    _ACCELERATION_DECISION_REF,
    _CONSUMER_ANCHOR_REF,
    _CONSUMER_MODULE_REF,
    _PLAN_REF,
    _MODULE_REF,
}


class AvitoSourceCloseoutError(RuntimeError):
    """Raised when the Avito source closeout cannot be reconstructed safely."""


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise AvitoSourceCloseoutError(f"{field} must be a timestamp")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise AvitoSourceCloseoutError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AvitoSourceCloseoutError(f"{field} must be timezone-aware")
    return parsed


def validate_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "closeout_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "consumer_event_ref": _CONSUMER_EVENT_REF,
        "consumer_event_digest": _CONSUMER_EVENT_DIGEST,
        "downstream_intake_ref": _DOWNSTREAM_INTAKE_REF,
        "downstream_readback_digest": _DOWNSTREAM_READBACK_DIGEST,
        "consumer_apply_receipt_ref": _CONSUMER_RECEIPT_REF,
        "consumer_apply_receipt_digest": _CONSUMER_RECEIPT_DIGEST,
        "consumer_watermark": _EXPECTED_WATERMARK,
        "expected_observation_count": _EXPECTED_COUNT,
        "source_sweep_log_mutation_authority": False,
        "pipeline_mutation_authority": False,
        "application_log_mutation_authority": False,
        "employer_site_write_authority": False,
        "external_write_authority": False,
        "closeout_ref": _CLOSEOUT_REF,
    }
    for field, wanted in expected.items():
        if anchor.get(field) != wanted:
            raise AvitoSourceCloseoutError(f"closeout anchor {field} drifted")

    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list):
        raise AvitoSourceCloseoutError("closeout repo bindings missing")
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AvitoSourceCloseoutError("invalid closeout repo binding")
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoSourceCloseoutError("closeout binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoSourceCloseoutError("closeout binding SHA invalid")
        if ref in seen:
            raise AvitoSourceCloseoutError(f"duplicate closeout binding: {ref}")
        seen.add(ref)
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoSourceCloseoutError(f"repo binding drifted for {ref}")
    if seen != _REQUIRED_BINDINGS:
        raise AvitoSourceCloseoutError("closeout repo binding set drifted")


def _validate_consumer_chain(
    repo_root: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    consumer_anchor = _load_json(_repo_path(repo_root, _CONSUMER_ANCHOR_REF))
    validate_consumer_anchor(repo_root, consumer_anchor)
    packet, manifest, delivery_event = _load_and_validate_delivery(repo_root)

    intake_path = _repo_path(repo_root, _DOWNSTREAM_INTAKE_REF)
    event_path = _repo_path(repo_root, _CONSUMER_EVENT_REF)
    receipt_path = _repo_path(repo_root, _CONSUMER_RECEIPT_REF)
    for path, label in (
        (intake_path, "downstream intake"),
        (event_path, "consumer event"),
        (receipt_path, "consumer apply receipt"),
    ):
        if not path.is_file():
            raise AvitoSourceCloseoutError(f"accepted {label} is missing")

    intake = _load_json(intake_path)
    validate_downstream_intake(intake, packet, manifest, delivery_event)
    rebuilt_intake = build_downstream_intake(packet, manifest, delivery_event)
    if canonical_jcs_bytes(intake) != canonical_jcs_bytes(rebuilt_intake):
        raise AvitoSourceCloseoutError("downstream intake is not reproducible")
    if intake.get("payload_digest") != _DOWNSTREAM_READBACK_DIGEST:
        raise AvitoSourceCloseoutError("downstream intake digest drifted")

    event = _load_json(event_path)
    validate_consumer_event(event, intake)
    if event.get("payload_digest") != _CONSUMER_EVENT_DIGEST:
        raise AvitoSourceCloseoutError("consumer event digest drifted")
    if event.get("watermark_after") != _EXPECTED_WATERMARK:
        raise AvitoSourceCloseoutError("consumer watermark drifted")

    receipt = _load_json(receipt_path)
    expected_receipt = build_consumer_receipt(event, intake)
    if canonical_jcs_bytes(receipt) != canonical_jcs_bytes(expected_receipt):
        raise AvitoSourceCloseoutError("consumer apply receipt drifted")
    if receipt.get("payload_digest") != _CONSUMER_RECEIPT_DIGEST:
        raise AvitoSourceCloseoutError("consumer apply receipt digest drifted")
    for field in (
        "source_sweep_log_mutation_count",
        "pipeline_mutation_count",
        "application_log_mutation_count",
        "employer_site_write_count",
        "external_write_count",
    ):
        if receipt.get(field) != 0:
            raise AvitoSourceCloseoutError(f"unexpected mutation in {field}")
    return intake, event, receipt


def _classify_current_health(target_event: dict[str, Any], now: datetime) -> str:
    try:
        validate_seed_clock(target_event, now, 1)
    except AvitoGenerationTrustHold as exc:
        return exc.status
    return "TRUSTED_FOR_COVERAGE"


def build_closeout(
    target_event: dict[str, Any],
    consumer_event: dict[str, Any],
    consumer_receipt: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    consumed_at = _parse_timestamp(consumer_event.get("applied_at"), "consumer.applied_at")
    try:
        expiry = validate_seed_clock(target_event, consumed_at, 1)
    except AvitoGenerationTrustHold as exc:
        raise AvitoSourceCloseoutError(
            f"accepted consumer was not trusted at commit: {exc.status}"
        ) from exc

    health = _classify_current_health(target_event, now)
    if health == "TRUSTED_FOR_COVERAGE":
        br13_status = "ELIGIBLE_PENDING_ACTIVE_BATCH"
        manual_fallback = False
    else:
        br13_status = "PENDING_CURRENT_TRUST_AND_ACTIVE_BATCH"
        manual_fallback = True

    result: dict[str, Any] = {
        "schema_version": 1,
        "closeout_version": 1,
        "state": "PASS_AVITO_SOURCE_CLOSEOUT",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": _GENERATION,
        "historical_production_chain_status": "PASS_AS_OF_CONSUME",
        "phase2_status": "PASS_PRODUCTION_CHAIN_BATCH_COVERAGE_PENDING",
        "phase3_operability_status": "PASS_RECONSTRUCTABLE_RECOVERY_PROOF",
        "current_effective_trust_status": health,
        "manual_fallback_required": manual_fallback,
        "br13_automated_coverage_status": br13_status,
        "consumer_event_ref": _CONSUMER_EVENT_REF,
        "consumer_event_digest": _CONSUMER_EVENT_DIGEST,
        "consumer_watermark": _EXPECTED_WATERMARK,
        "downstream_intake_ref": _DOWNSTREAM_INTAKE_REF,
        "downstream_readback_digest": _DOWNSTREAM_READBACK_DIGEST,
        "received_observation_count": consumer_receipt["received_observation_count"],
        "passed_to_normalization_count": consumer_receipt[
            "passed_to_normalization_count"
        ],
        "seed_revalidation_expires_at": _iso(expiry),
        "historical_trust_checked_at": _iso(consumed_at),
        "evaluated_at": _iso(now),
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    result["payload_digest"] = jcs_sha256(result)
    return result


def evaluate_and_record(
    repo_root: Path,
    anchor_path: Path,
    br_root: Path,
    record: bool,
    now: datetime | None = None,
) -> dict[str, Any]:
    anchor = _load_json(anchor_path)
    validate_anchor(repo_root, anchor)
    _intake, consumer_event, consumer_receipt = _validate_consumer_chain(repo_root)
    _validate_baseline_state(repo_root)
    _validate_completed_route_ledger(repo_root, br_root)
    _validate_current_heads(br_root)

    target_event = _load_json(_repo_path(repo_root, _TARGET_EVENT_REF))
    current = now or datetime.now(UTC)
    closeout = build_closeout(target_event, consumer_event, consumer_receipt, current)
    closeout_path = _repo_path(repo_root, _CLOSEOUT_REF)

    if closeout_path.is_file():
        observed = _load_json(closeout_path)
        digest = observed.get("payload_digest")
        if not isinstance(digest, str):
            raise AvitoSourceCloseoutError("stored closeout digest missing")
        preimage = {key: value for key, value in observed.items() if key != "payload_digest"}
        if jcs_sha256(preimage) != digest:
            raise AvitoSourceCloseoutError("stored closeout self-digest invalid")
        return {
            **observed,
            "execution_result": "READBACK_NOOP",
            "closeout_path": str(closeout_path),
        }

    if not record:
        return {
            **closeout,
            "execution_result": "READY_NOT_RECORDED",
            "closeout_path": str(closeout_path),
        }

    _materialize_exact(closeout_path, closeout)
    observed = _load_json(closeout_path)
    if canonical_jcs_bytes(observed) != canonical_jcs_bytes(closeout):
        raise AvitoSourceCloseoutError("closeout exact read-back failed")
    return {
        **observed,
        "execution_result": "RECORDED",
        "closeout_path": str(closeout_path),
        "readback_confirmed": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--anchor", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_record(
            args.repo_root.resolve(),
            args.anchor.resolve(),
            args.br_runtime_root.resolve(),
            args.record,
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
