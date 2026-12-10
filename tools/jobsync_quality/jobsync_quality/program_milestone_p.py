from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality import avito_generation_revalidation as avito_revalidation
from jobsync_quality import sber_candidate_bundle as sber_candidate
from jobsync_quality import sber_generation_bundle as sber_generation
from jobsync_quality import sber_generation_revalidation as sber_revalidation
from jobsync_quality.avito_generation_production_retrieval import (
    _self_digest as validate_avito_self_digest,
)
from jobsync_quality.avito_generation_production_retrieval import (
    _validate_current_heads as validate_avito_current_heads,
)
from jobsync_quality.avito_generation_production_retrieval import (
    _write_exact,
)
from jobsync_quality.avito_target_accept_readiness import (
    _git_blob_sha,
    _iso,
    _load_json,
    _parse_timestamp,
    _relative_runtime_ref,
)
from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

_AVITO_CLOSEOUT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/accepted_generations/"
    "corp-avito/avito-public-career-catalog/1/operability/"
    "source_closeout_v1.json"
)
_AVITO_CLOSEOUT_DIGEST = (
    "c5e9ae580664e1d47b932055c1ec4998509acdb432c4609499e08fea77121759"
)
_YANDEX_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/yandex_pagination_probe/"
    "yandex-pagination-v1-8e0326dbe7d94bbc/terminal_receipt.json"
)
_YANDEX_RECEIPT_DIGEST = (
    "5f4fdbe2e2b53970d2d653fb0ec76df0fe4e1f6441900bc392090524f7a43f9b"
)
_PROGRAM_RECEIPT_REF = (
    "tools/jobsync_quality/.runtime/jobsync_program/milestone_p/"
    "pass-productionization-v1.json"
)
_REPO_BINDINGS = {
    "research/SOURCE_REGISTRY.md": (
        "c4805d4a160229dc14c5556033bbeeb726c6e2cb"
    ),
    (
        "research/process/"
        "JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md"
    ): "25781d672b72b16d7462cda20bb9f8bdd56815f6",
    (
        "research/process/"
        "JOBSYNC_ACCELERATED_EXECUTION_DECISION_2026-09-19.md"
    ): "c343f8059e0e23122f83d3ff64ab7d6a4b1fee31",
    (
        "research/process/"
        "JOBSYNC_SBER_PRODUCTION_YANDEX_PARTIAL_ACCEPTANCE_2026-09-19.md"
    ): "87671a27b3b2ddb522b7184f77794c3e88ab9985",
    (
        "research/process/"
        "JOBSYNC_COMMON_CORE_CHECKPOINT_AVITO_SBER_2026-09-19.md"
    ): "2ac6fa16c55f101f64b2f2fd506dc8c1ebff9113",
}


class ProgramMilestonePError(RuntimeError):
    """Raised when program-level productionization cannot be accepted safely."""


def _repo_path(repo_root: Path, ref: str) -> Path:
    path = (repo_root / ref).resolve()
    if not path.is_relative_to(repo_root.resolve()):
        raise ProgramMilestonePError("runtime ref escapes repo root")
    return path


def _validate_repo_bindings(repo_root: Path) -> None:
    for ref, expected_blob in _REPO_BINDINGS.items():
        if _git_blob_sha(repo_root, ref) != expected_blob:
            raise ProgramMilestonePError(
                f"program repo binding drifted for {ref}"
            )


def _validate_zero_writes(
    payload: dict[str, Any],
    fields: tuple[str, ...],
    label: str,
) -> None:
    for field in fields:
        if payload.get(field) != 0:
            raise ProgramMilestonePError(
                f"{label} unexpectedly mutated {field}"
            )


def _latest_avito_revalidation(
    br_root: Path,
    now: datetime,
) -> dict[str, Any]:
    events = avito_revalidation._load_events(br_root)
    current = avito_revalidation._fresh_pass(events, now)
    if current is None:
        raise ProgramMilestonePError(
            "Avito is not currently TRUSTED_FOR_COVERAGE"
        )
    validate_avito_current_heads(br_root)
    expected = {
        "state": "PASS_AVITO_GENERATION_REVALIDATION",
        "full_target_status": "PASS_FULL_TARGET_RECONCILED",
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
    }
    for field, value in expected.items():
        if current.get(field) != value:
            raise ProgramMilestonePError(
                f"Avito current revalidation {field} drifted"
            )
    _validate_zero_writes(
        current,
        (
            "source_sweep_log_mutation_count",
            "pipeline_mutation_count",
            "application_log_mutation_count",
            "employer_site_write_count",
            "external_write_count",
        ),
        "Avito revalidation",
    )
    return current


def _validate_avito_closeout(repo_root: Path) -> dict[str, Any]:
    path = _repo_path(repo_root, _AVITO_CLOSEOUT_REF)
    if not path.is_file():
        raise ProgramMilestonePError("accepted Avito closeout is missing")
    closeout = _load_json(path)
    validate_avito_self_digest(closeout)
    if closeout.get("payload_digest") != _AVITO_CLOSEOUT_DIGEST:
        raise ProgramMilestonePError(
            "accepted Avito closeout digest drifted"
        )
    expected = {
        "state": "PASS_AVITO_SOURCE_CLOSEOUT",
        "historical_production_chain_status": "PASS_AS_OF_CONSUME",
        "phase3_operability_status": "PASS_RECONSTRUCTABLE_RECOVERY_PROOF",
        "consumer_watermark": 1,
        "received_observation_count": 133,
        "passed_to_normalization_count": 133,
    }
    for field, value in expected.items():
        if closeout.get(field) != value:
            raise ProgramMilestonePError(
                f"Avito closeout {field} drifted"
            )
    _validate_zero_writes(
        closeout,
        (
            "source_sweep_log_mutation_count",
            "pipeline_mutation_count",
            "application_log_mutation_count",
            "employer_site_write_count",
            "external_write_count",
        ),
        "Avito closeout",
    )
    return closeout


def _load_sber_target(
    br_root: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    receipt_path = sber_candidate.receipt_path(br_root)
    if not receipt_path.is_file():
        raise ProgramMilestonePError(
            "Sber candidate/genesis receipt is missing"
        )
    receipt = sber_candidate.load_json(receipt_path)
    sber_candidate.validate_self_digest(
        receipt,
        "Sber candidate/genesis receipt",
    )
    event_id = receipt.get("target_accept_event_id")
    if not isinstance(event_id, str) or not event_id:
        raise ProgramMilestonePError("Sber TARGET_ACCEPT ID is missing")
    target_path = sber_candidate.target_event_path(br_root, event_id)
    if not target_path.is_file():
        raise ProgramMilestonePError("Sber TARGET_ACCEPT event is missing")
    target_event = sber_candidate.load_json(target_path)
    sber_candidate.validate_self_digest(
        target_event,
        "Sber TARGET_ACCEPT",
    )
    sber_candidate.validate_current_heads(
        br_root,
        target_event,
        target_path,
    )
    return target_event, receipt


def _latest_sber_revalidation(
    br_root: Path,
    target_event: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    target_event_id = target_event["target_accept_event_id"]
    events = sber_revalidation._load_events(
        br_root,
        target_event_id,
    )
    current = sber_revalidation._fresh_pass(events, now)
    if current is None:
        raise ProgramMilestonePError(
            "Sber is not currently TRUSTED_FOR_COVERAGE"
        )
    expected = {
        "state": "PASS_SBER_GENERATION_REVALIDATION",
        "full_target_status": "PASS_FULL_TARGET_RECONCILED",
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
    }
    for field, value in expected.items():
        if current.get(field) != value:
            raise ProgramMilestonePError(
                f"Sber current revalidation {field} drifted"
            )
    _validate_zero_writes(
        current,
        (
            "source_sweep_log_mutation_count",
            "pipeline_mutation_count",
            "application_log_mutation_count",
            "employer_site_write_count",
            "external_write_count",
        ),
        "Sber revalidation",
    )
    return current


def _validate_sber_generation(br_root: Path) -> dict[str, Any]:
    path = sber_generation.receipt_path(br_root)
    if not path.is_file():
        raise ProgramMilestonePError(
            "accepted Sber generation receipt is missing"
        )
    receipt = sber_candidate.load_json(path)
    sber_candidate.validate_self_digest(
        receipt,
        "Sber generation production receipt",
    )
    expected = {
        "state": "PASS_SBER_GENERATION1_PRODUCTION_BUNDLE",
        "target_authority_generation": 1,
        "consumer_watermark": 1,
        "downstream_readback_confirmed": True,
        "gate_br_status": "PASS",
        "phase3_operability_status": "PASS_RECONSTRUCTABLE_RECOVERY_PROOF",
        "readback_confirmed": True,
    }
    for field, value in expected.items():
        if receipt.get(field) != value:
            raise ProgramMilestonePError(
                f"Sber generation receipt {field} drifted"
            )
    if receipt.get("observation_count") != receipt.get(
        "passed_to_normalization_count"
    ):
        raise ProgramMilestonePError(
            "Sber accepted normalization accounting drifted"
        )
    count = receipt.get("observation_count")
    if not isinstance(count, int) or count <= 0:
        raise ProgramMilestonePError(
            "Sber accepted observation count is invalid"
        )
    _validate_zero_writes(
        receipt,
        (
            "source_sweep_log_mutation_count",
            "pipeline_mutation_count",
            "application_log_mutation_count",
            "employer_site_write_count",
            "external_write_count",
        ),
        "Sber generation receipt",
    )
    return receipt


def _validate_yandex_partial(repo_root: Path) -> dict[str, Any]:
    path = _repo_path(repo_root, _YANDEX_RECEIPT_REF)
    if not path.is_file():
        raise ProgramMilestonePError(
            "accepted Yandex partial receipt is missing"
        )
    receipt = _load_json(path)
    digest = receipt.get("payload_digest")
    preimage = {
        key: value
        for key, value in receipt.items()
        if key != "payload_digest"
    }
    if not isinstance(digest, str) or jcs_sha256(preimage) != digest:
        raise ProgramMilestonePError(
            "Yandex partial receipt self-digest invalid"
        )
    if digest != _YANDEX_RECEIPT_DIGEST:
        raise ProgramMilestonePError(
            "Yandex partial receipt digest drifted"
        )
    expected = {
        "state": "PILOT_PARTIAL",
        "pagination_completeness": "UNPROVEN_SINGLE_PAGE_TERMINAL",
        "coverage_authority": False,
    }
    for field, value in expected.items():
        if receipt.get(field) != value:
            raise ProgramMilestonePError(
                f"Yandex partial receipt {field} drifted"
            )
    _validate_zero_writes(
        receipt,
        (
            "source_sweep_log_write_count",
            "pipeline_write_count",
            "application_log_write_count",
            "employer_site_write_count",
            "external_write_count",
        ),
        "Yandex partial receipt",
    )
    return receipt


def _build_receipt(
    now: datetime,
    avito_current: dict[str, Any],
    avito_closeout: dict[str, Any],
    sber_current: dict[str, Any],
    sber_receipt: dict[str, Any],
    yandex_receipt: dict[str, Any],
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "milestone_version": 1,
        "state": "PASS_PRODUCTIONIZATION",
        "milestone": "P",
        "evaluated_at": _iso(now),
        "representative_adapter_count": 2,
        "simultaneously_current_trusted": True,
        "representative_adapters": [
            {
                "source_id": "corp-avito",
                "coverage_target_lineage_id": (
                    "avito-public-career-catalog"
                ),
                "target_authority_generation": 1,
                "gate_br_status": "PASS",
                "effective_trust_status": "TRUSTED_FOR_COVERAGE",
                "full_target_status": avito_current[
                    "full_target_status"
                ],
                "revalidation_id": avito_current["revalidation_id"],
                "revalidation_digest": avito_current[
                    "payload_digest"
                ],
                "historical_production_chain_status": avito_closeout[
                    "historical_production_chain_status"
                ],
                "phase3_operability_status": avito_closeout[
                    "phase3_operability_status"
                ],
                "manual_fallback_available": True,
            },
            {
                "source_id": "corp-sber",
                "coverage_target_lineage_id": (
                    "sber-public-career-catalog"
                ),
                "target_authority_generation": 1,
                "gate_br_status": sber_receipt["gate_br_status"],
                "effective_trust_status": "TRUSTED_FOR_COVERAGE",
                "full_target_status": sber_current[
                    "full_target_status"
                ],
                "revalidation_id": sber_current["revalidation_id"],
                "revalidation_digest": sber_current[
                    "payload_digest"
                ],
                "phase3_operability_status": sber_receipt[
                    "phase3_operability_status"
                ],
                "manual_fallback_available": True,
            },
        ],
        "common_core_checkpoint": "NO_NEW_GENERIC_EXTRACTION",
        "yandex_state": yandex_receipt["state"],
        "yandex_coverage_authority": False,
        "yandex_manual_fallback_required": True,
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    return receipt


def evaluate_and_record(
    repo_root: Path,
    avito_br_root: Path,
    sber_br_root: Path,
    record: bool,
) -> dict[str, Any]:
    _validate_repo_bindings(repo_root)
    now = datetime.now(UTC)
    avito_current = _latest_avito_revalidation(avito_br_root, now)
    avito_closeout = _validate_avito_closeout(repo_root)
    sber_target, _sber_candidate_receipt = _load_sber_target(
        sber_br_root
    )
    sber_current = _latest_sber_revalidation(
        sber_br_root,
        sber_target,
        now,
    )
    sber_receipt = _validate_sber_generation(sber_br_root)
    yandex_receipt = _validate_yandex_partial(repo_root)

    avito_expiry = _parse_timestamp(
        avito_current["expires_at"],
        "avito.expires_at",
    )
    if avito_expiry <= now:
        raise ProgramMilestonePError(
            "Avito revalidation expired during Milestone P evaluation"
        )
    sber_expiry = sber_candidate.parse_timestamp(
        sber_current["expires_at"],
        "sber.expires_at",
    )
    if sber_expiry <= now:
        raise ProgramMilestonePError(
            "Sber revalidation expired during Milestone P evaluation"
        )

    receipt = _build_receipt(
        now,
        avito_current,
        avito_closeout,
        sber_current,
        sber_receipt,
        yandex_receipt,
    )
    path = _repo_path(repo_root, _PROGRAM_RECEIPT_REF)
    if path.is_file():
        observed = _load_json(path)
        digest = observed.get("payload_digest")
        preimage = {
            key: value
            for key, value in observed.items()
            if key != "payload_digest"
        }
        if not isinstance(digest, str):
            raise ProgramMilestonePError(
                "stored Milestone P digest is missing"
            )
        if jcs_sha256(preimage) != digest:
            raise ProgramMilestonePError(
                "stored Milestone P self-digest invalid"
            )
        return {
            **observed,
            "execution_result": "READBACK_NOOP",
            "receipt_path": str(path),
        }
    if not record:
        return {
            **receipt,
            "execution_result": "READY_NOT_RECORDED",
            "receipt_path": str(path),
        }
    _write_exact(path, receipt)
    observed = _load_json(path)
    if canonical_jcs_bytes(observed) != canonical_jcs_bytes(receipt):
        raise ProgramMilestonePError(
            "Milestone P exact read-back failed"
        )
    return {
        **observed,
        "execution_result": "RECORDED",
        "receipt_path": str(path),
        "receipt_ref": _relative_runtime_ref(repo_root, path),
        "readback_confirmed": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument(
        "--avito-br-runtime-root",
        required=True,
        type=Path,
    )
    parser.add_argument(
        "--sber-br-runtime-root",
        required=True,
        type=Path,
    )
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_record(
            args.repo_root.resolve(),
            args.avito_br_runtime_root.resolve(),
            args.sber_br_runtime_root.resolve(),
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