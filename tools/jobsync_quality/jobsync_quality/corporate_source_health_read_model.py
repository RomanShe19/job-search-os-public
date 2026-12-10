from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality import avito_generation_revalidation as avito_revalidation
from jobsync_quality import program_milestone_p as milestone
from jobsync_quality import sber_generation_revalidation as sber_revalidation
from jobsync_quality.avito_generation_production_retrieval import (
    _validate_current_heads as validate_avito_current_heads,
)
from jobsync_quality.avito_target_accept_readiness import _parse_timestamp
from jobsync_quality.br_candidate import jcs_sha256

_PROGRAM_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/jobsync_program/milestone_p/"
    "pass-productionization-v1.json"
)
_PROGRAM_RECEIPT_DIGEST = (
    "f5c51de2e0c929a7ac77b069214f46bb71c2bd41401b921f58639c95cdfe7132"
)
_AVITO_SOURCE = "corp-avito"
_AVITO_LINEAGE = "avito-public-career-catalog"
_SBER_SOURCE = "corp-sber"
_SBER_LINEAGE = "sber-public-career-catalog"
_YANDEX_SOURCE = "corp-yandex"
_YANDEX_LINEAGE = "yandex-project-tech-manager-filter"


class CorporateSourceHealthReadModelError(RuntimeError):
    """Raised when the read-only corporate-source projection cannot be trusted."""


def _repo_path(repo_root: Path, ref: str) -> Path:
    path = (repo_root / ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise CorporateSourceHealthReadModelError("runtime ref escapes repo root")
    return path


def _load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CorporateSourceHealthReadModelError(
            f"cannot read JSON evidence: {path}"
        ) from exc
    if not isinstance(payload, dict):
        raise CorporateSourceHealthReadModelError(
            f"JSON evidence must be an object: {path}"
        )
    return payload


def _validate_self_digest(payload: dict[str, Any], label: str) -> None:
    digest = payload.get("payload_digest")
    if not isinstance(digest, str):
        raise CorporateSourceHealthReadModelError(
            f"{label} payload_digest is missing"
        )
    preimage = {
        key: value
        for key, value in payload.items()
        if key != "payload_digest"
    }
    if jcs_sha256(preimage) != digest:
        raise CorporateSourceHealthReadModelError(
            f"{label} self-digest is invalid"
        )


def _validate_zero_writes(payload: dict[str, Any], label: str) -> None:
    for field in (
        "source_sweep_log_mutation_count",
        "pipeline_mutation_count",
        "application_log_mutation_count",
        "employer_site_write_count",
        "external_write_count",
    ):
        if payload.get(field) != 0:
            raise CorporateSourceHealthReadModelError(
                f"{label} unexpectedly reports {field}"
            )


def _validate_program_receipt_payload(
    payload: dict[str, Any],
) -> dict[str, Any]:
    _validate_self_digest(payload, "Milestone P receipt")
    if payload.get("payload_digest") != _PROGRAM_RECEIPT_DIGEST:
        raise CorporateSourceHealthReadModelError(
            "Milestone P accepted digest drifted"
        )
    expected = {
        "schema_version": 1,
        "milestone_version": 1,
        "state": "PASS_PRODUCTIONIZATION",
        "milestone": "P",
        "representative_adapter_count": 2,
        "simultaneously_current_trusted": True,
        "common_core_checkpoint": "NO_NEW_GENERIC_EXTRACTION",
        "yandex_state": "PILOT_PARTIAL",
        "yandex_coverage_authority": False,
    }
    for field, value in expected.items():
        if payload.get(field) != value:
            raise CorporateSourceHealthReadModelError(
                f"Milestone P receipt {field} drifted"
            )
    adapters = payload.get("representative_adapters")
    if not isinstance(adapters, list) or len(adapters) != 2:
        raise CorporateSourceHealthReadModelError(
            "Milestone P representative adapter set drifted"
        )
    if {item.get("source_id") for item in adapters if isinstance(item, dict)} != {
        _AVITO_SOURCE,
        _SBER_SOURCE,
    }:
        raise CorporateSourceHealthReadModelError(
            "Milestone P representative source set drifted"
        )
    _validate_zero_writes(payload, "Milestone P receipt")
    return payload


def _validate_program_receipt(repo_root: Path) -> dict[str, Any]:
    path = _repo_path(repo_root, _PROGRAM_RECEIPT_REF)
    if not path.is_file():
        raise CorporateSourceHealthReadModelError(
            "accepted Milestone P receipt is missing"
        )
    return _validate_program_receipt_payload(_load_json(path))


def _classify_revalidation(
    latest: dict[str, Any] | None,
    now: datetime,
    expected_source: str,
    expected_lineage: str,
) -> dict[str, Any]:
    if latest is None:
        return {
            "current_effective_trust_status": "STALE_REVALIDATION",
            "current_health_reason": "NO_REVALIDATION_EVIDENCE",
            "latest_revalidation_id_or_NONE": None,
            "latest_revalidation_sequence_or_NONE": None,
            "latest_revalidation_status_or_NONE": None,
            "latest_revalidation_digest_or_NONE": None,
            "revalidation_expires_at_or_NONE": None,
            "full_target_status_or_NONE": None,
        }
    if latest.get("source_id") != expected_source:
        raise CorporateSourceHealthReadModelError(
            f"{expected_source} revalidation source drifted"
        )
    if latest.get("coverage_target_lineage_id") != expected_lineage:
        raise CorporateSourceHealthReadModelError(
            f"{expected_source} revalidation lineage drifted"
        )
    status = latest.get("status")
    revalidation_id = latest.get("revalidation_id")
    sequence = latest.get("revalidation_sequence")
    if not isinstance(revalidation_id, str) or not revalidation_id:
        raise CorporateSourceHealthReadModelError(
            f"{expected_source} revalidation ID is invalid"
        )
    if not isinstance(sequence, int) or sequence <= 0:
        raise CorporateSourceHealthReadModelError(
            f"{expected_source} revalidation sequence is invalid"
        )
    digest = latest.get("payload_digest")
    if not isinstance(digest, str) or not digest:
        raise CorporateSourceHealthReadModelError(
            f"{expected_source} revalidation digest is invalid"
        )
    base = {
        "latest_revalidation_id_or_NONE": revalidation_id,
        "latest_revalidation_sequence_or_NONE": sequence,
        "latest_revalidation_status_or_NONE": status,
        "latest_revalidation_digest_or_NONE": digest,
    }
    if status != "PASS":
        if latest.get("effective_trust_status") != "STALE_REVALIDATION":
            raise CorporateSourceHealthReadModelError(
                f"{expected_source} failed revalidation trust state drifted"
            )
        return {
            **base,
            "current_effective_trust_status": "STALE_REVALIDATION",
            "current_health_reason": "LATEST_REVALIDATION_FAILED",
            "revalidation_expires_at_or_NONE": None,
            "full_target_status_or_NONE": None,
        }
    if latest.get("full_target_status") != "PASS_FULL_TARGET_RECONCILED":
        raise CorporateSourceHealthReadModelError(
            f"{expected_source} PASS revalidation lacks FULL_TARGET"
        )
    if latest.get("effective_trust_status") != "TRUSTED_FOR_COVERAGE":
        raise CorporateSourceHealthReadModelError(
            f"{expected_source} PASS revalidation trust state drifted"
        )
    expires_at = latest.get("expires_at")
    expiry = _parse_timestamp(expires_at, f"{expected_source}.expires_at")
    if now.astimezone(UTC) >= expiry:
        return {
            **base,
            "current_effective_trust_status": "STALE_REVALIDATION",
            "current_health_reason": "REVALIDATION_EXPIRED",
            "revalidation_expires_at_or_NONE": expires_at,
            "full_target_status_or_NONE": "PASS_FULL_TARGET_RECONCILED",
        }
    return {
        **base,
        "current_effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "current_health_reason": "FRESH_PASS",
        "revalidation_expires_at_or_NONE": expires_at,
        "full_target_status_or_NONE": "PASS_FULL_TARGET_RECONCILED",
    }


def _avito_projection(
    br_root: Path,
    now: datetime,
    closeout: dict[str, Any],
) -> dict[str, Any]:
    validate_avito_current_heads(br_root)
    events = avito_revalidation._load_events(br_root)
    current = _classify_revalidation(
        events[-1] if events else None,
        now,
        _AVITO_SOURCE,
        _AVITO_LINEAGE,
    )
    return {
        "source_id": _AVITO_SOURCE,
        "coverage_target_lineage_id": _AVITO_LINEAGE,
        "target_authority_generation": 1,
        "production_authority_historical": True,
        "historical_production_evidence_state": closeout[
            "historical_production_chain_status"
        ],
        "historical_production_evidence_digest": closeout["payload_digest"],
        "phase3_operability_status": closeout["phase3_operability_status"],
        **current,
        "manual_fallback_available": True,
        "automated_batch_coverage_authority": False,
    }


def _sber_projection(
    br_root: Path,
    now: datetime,
) -> dict[str, Any]:
    target_event, _candidate_receipt = milestone._load_sber_target(br_root)
    generation_receipt = milestone._validate_sber_generation(br_root)
    events = sber_revalidation._load_events(
        br_root,
        target_event["target_accept_event_id"],
    )
    current = _classify_revalidation(
        events[-1] if events else None,
        now,
        _SBER_SOURCE,
        _SBER_LINEAGE,
    )
    return {
        "source_id": _SBER_SOURCE,
        "coverage_target_lineage_id": _SBER_LINEAGE,
        "target_authority_generation": 1,
        "production_authority_historical": True,
        "historical_production_evidence_state": generation_receipt["state"],
        "historical_production_evidence_digest": generation_receipt[
            "payload_digest"
        ],
        "phase3_operability_status": generation_receipt[
            "phase3_operability_status"
        ],
        **current,
        "manual_fallback_available": True,
        "automated_batch_coverage_authority": False,
    }


def _yandex_projection(receipt: dict[str, Any]) -> dict[str, Any]:
    if receipt.get("state") != "PILOT_PARTIAL":
        raise CorporateSourceHealthReadModelError(
            "Yandex accepted pilot state drifted"
        )
    if receipt.get("coverage_authority") is not False:
        raise CorporateSourceHealthReadModelError(
            "Yandex coverage authority unexpectedly enabled"
        )
    return {
        "source_id": _YANDEX_SOURCE,
        "coverage_target_lineage_id": _YANDEX_LINEAGE,
        "target_authority_generation": 0,
        "production_authority_historical": False,
        "current_effective_trust_status": "PILOT_ONLY",
        "current_health_reason": receipt["pagination_completeness"],
        "latest_revalidation_id_or_NONE": None,
        "latest_revalidation_sequence_or_NONE": None,
        "latest_revalidation_status_or_NONE": None,
        "latest_revalidation_digest_or_NONE": None,
        "revalidation_expires_at_or_NONE": None,
        "full_target_status_or_NONE": None,
        "accepted_pilot_evidence_digest": receipt["payload_digest"],
        "manual_fallback_available": True,
        "automated_batch_coverage_authority": False,
    }


def _historical_program_projection(
    receipt: dict[str, Any],
) -> dict[str, Any]:
    return {
        "state": receipt["state"],
        "milestone": receipt["milestone"],
        "evaluated_at": receipt["evaluated_at"],
        "representative_adapter_count": receipt[
            "representative_adapter_count"
        ],
        "simultaneously_current_trusted_as_of_acceptance": receipt[
            "simultaneously_current_trusted"
        ],
        "payload_digest": receipt["payload_digest"],
        "receipt_ref": _PROGRAM_RECEIPT_REF,
        "historical_as_of": True,
    }


def build_read_model(
    repo_root: Path,
    avito_br_root: Path,
    sber_br_root: Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    evaluated_at = now or datetime.now(UTC)
    if evaluated_at.tzinfo is None or evaluated_at.utcoffset() is None:
        raise CorporateSourceHealthReadModelError(
            "read-model evaluation time must be timezone-aware"
        )
    evaluated_at = evaluated_at.astimezone(UTC)

    program_receipt = _validate_program_receipt(repo_root)
    avito_closeout = milestone._validate_avito_closeout(repo_root)
    yandex_receipt = milestone._validate_yandex_partial(repo_root)

    avito = _avito_projection(avito_br_root, evaluated_at, avito_closeout)
    sber = _sber_projection(sber_br_root, evaluated_at)
    yandex = _yandex_projection(yandex_receipt)
    sources = [avito, sber, yandex]

    trusted_representatives = sum(
        source["current_effective_trust_status"] == "TRUSTED_FOR_COVERAGE"
        for source in (avito, sber)
    )
    current_state = (
        "CURRENT_REPRESENTATIVE_TRUSTED_2_OF_2"
        if trusted_representatives == 2
        else f"CURRENT_REPRESENTATIVE_TRUSTED_{trusted_representatives}_OF_2"
    )
    payload: dict[str, Any] = {
        "schema_version": 1,
        "read_model_version": 1,
        "state": "PASS_PHASE4_CORPORATE_SOURCE_HEALTH_READ_MODEL",
        "evaluated_at": evaluated_at.isoformat().replace("+00:00", "Z"),
        "read_only": True,
        "historical_program_verdict": _historical_program_projection(
            program_receipt
        ),
        "current_operational_health": {
            "state": current_state,
            "representative_current_trusted_count": trusted_representatives,
            "representative_source_count": 2,
            "historical_milestone_p_rewritten": False,
        },
        "sources": sources,
        "authority_boundary": {
            "source_sweep_log_authority": False,
            "pipeline_authority": False,
            "application_log_authority": False,
            "eligibility_fit_ready_authority": False,
            "employer_site_write_authority": False,
            "auto_apply_authority": False,
        },
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    payload["projection_digest"] = jcs_sha256(payload)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--avito-br-runtime-root", required=True, type=Path)
    parser.add_argument("--sber-br-runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = build_read_model(
            args.repo_root.resolve(),
            args.avito_br_runtime_root.resolve(),
            args.sber_br_runtime_root.resolve(),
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
