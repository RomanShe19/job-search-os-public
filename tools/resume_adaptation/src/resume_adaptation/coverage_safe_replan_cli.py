from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from .coverage_safe_replan import (
    M9_REPLAN_CONTRACT_REF,
    CoverageSafeReplanError,
    build_coverage_safe_replan,
    validate_m8_safe_report,
)
from .errors import ResumeAdaptationError
from .input_json import load_json_object, master_from_json
from .master_contract import load_master_source_contract
from .materialization_from_m1 import spec_from_m1_report
from .models import dataclass_to_dict
from .runtime_binding import assert_hh_runtime_package_binding

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROOT = (_PACKAGE_ROOT / ".runtime").resolve()


class CoverageSafeReplanCliError(ValueError):
    """M9 CLI input/output binding failed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        return actual
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise CoverageSafeReplanCliError(f"M9_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise CoverageSafeReplanCliError(f"M9_SHA256_MISMATCH:{label}")
    return actual


def _assert_runtime_output(path: Path, *, private: bool) -> Path:
    resolved = path.resolve(strict=False)
    if resolved == _RUNTIME_ROOT or _RUNTIME_ROOT not in resolved.parents:
        raise CoverageSafeReplanCliError("M9_OUTPUT_OUTSIDE_PACKAGE_RUNTIME")
    if private and not resolved.name.endswith(".local.json"):
        raise CoverageSafeReplanCliError("M9_PRIVATE_OUTPUT_SUFFIX_REQUIRED")
    if not private and resolved.name.endswith(".local.json"):
        raise CoverageSafeReplanCliError("M9_SAFE_OUTPUT_LOCAL_SUFFIX_FORBIDDEN")
    return resolved


def _required_report_item(report: dict[str, Any], opportunity_id: str) -> dict[str, Any]:
    items = report.get("items")
    if not isinstance(items, list):
        raise CoverageSafeReplanCliError("M9_M1_ITEMS_INVALID")
    matches = [
        item
        for item in items
        if isinstance(item, dict) and item.get("opportunity_id") == opportunity_id
    ]
    if len(matches) != 1:
        raise CoverageSafeReplanCliError(
            f"M9_M1_OPPORTUNITY_CARDINALITY_INVALID:{opportunity_id}:{len(matches)}"
        )
    item = matches[0]
    if item.get("state") != "PLANNED":
        raise CoverageSafeReplanCliError(f"M9_M1_ITEM_NOT_PLANNED:{opportunity_id}")
    return item


def _render_json(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def run(
    m1_report_path: Path,
    p1_input_path: Path,
    m8_safe_report_path: Path,
    *,
    expected_m1_report_sha256: str | None = None,
    expected_p1_input_sha256: str | None = None,
    expected_m8_safe_report_sha256: str | None = None,
    repo_root: Path | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    assert_hh_runtime_package_binding(repo_root)
    m1_sha = _assert_expected_sha256(
        m1_report_path,
        expected_m1_report_sha256,
        "M1_REPORT",
    )
    p1_sha = _assert_expected_sha256(
        p1_input_path,
        expected_p1_input_sha256,
        "P1_INPUT",
    )
    m8_sha = _assert_expected_sha256(
        m8_safe_report_path,
        expected_m8_safe_report_sha256,
        "M8_SAFE_REPORT",
    )

    m1_report = load_json_object(m1_report_path)
    if m1_report.get("write_mode") != "READ_ONLY" or m1_report.get("external_write_count") != 0:
        raise CoverageSafeReplanCliError("M9_M1_REPORT_WRITE_BOUNDARY_INVALID")
    p1_input = load_json_object(p1_input_path)
    master_raw = p1_input.get("master")
    if not isinstance(master_raw, dict):
        raise CoverageSafeReplanCliError("M9_MASTER_INPUT_INVALID")
    contract = load_master_source_contract(repo_root)
    master = master_from_json(
        master_raw,
        expected_document_id=contract.document_id,
        expected_revision_id=contract.revision_id,
        expected_content_hash=contract.content_hash,
        require_paragraphs=True,
    )

    m8_report = load_json_object(m8_safe_report_path)
    if m8_report.get("source_m1_report_sha256") != m1_sha:
        raise CoverageSafeReplanCliError("M9_M8_M1_HASH_MISMATCH")
    if m8_report.get("source_p1_input_sha256") != p1_sha:
        raise CoverageSafeReplanCliError("M9_M8_P1_HASH_MISMATCH")
    if m8_report.get("master_document_id") != contract.document_id:
        raise CoverageSafeReplanCliError("M9_M8_MASTER_DOCUMENT_MISMATCH")
    if m8_report.get("master_revision_id") != contract.revision_id:
        raise CoverageSafeReplanCliError("M9_M8_MASTER_REVISION_MISMATCH")
    if m8_report.get("master_content_hash") != contract.content_hash:
        raise CoverageSafeReplanCliError("M9_M8_MASTER_CONTENT_HASH_MISMATCH")

    replan_decisions = validate_m8_safe_report(m8_report)
    if not replan_decisions:
        raise CoverageSafeReplanCliError("M9_NO_REQUEST_REPLAN_DECISION")

    safe_items: list[dict[str, object]] = []
    private_items: list[dict[str, object]] = []
    total_transformed = 0
    for decision_item in sorted(
        replan_decisions,
        key=lambda item: str(item.get("opportunity_id", "")),
    ):
        opportunity_id = str(decision_item.get("opportunity_id", "")).strip()
        source_item = _required_report_item(m1_report, opportunity_id)
        original_spec = spec_from_m1_report(source_item.get("spec"))
        result = build_coverage_safe_replan(
            original_spec,
            master=master,
            m8_decision_item=decision_item,
        )
        total_transformed += result.transformed_operation_count
        safe_items.append(
            {
                "opportunity_id": opportunity_id,
                "original_spec_id": result.original_spec.spec_id,
                "original_spec_hash": result.original_spec.spec_hash,
                "original_plan_signature": result.original_plan_signature,
                "replanned_spec_id": result.replanned_spec.spec_id,
                "replanned_spec_hash": result.replanned_spec.spec_hash,
                "replanned_plan_signature": result.replanned_plan_signature,
                "transformed_coverage_operation_count": result.transformed_operation_count,
                "original_operation_type_counts": result.original_operation_type_counts,
                "replanned_operation_type_counts": result.replanned_operation_type_counts,
                "coverage_review_required": False,
                "coverage_review_approval_reused": False,
                "replan_state": "REPLANNED_ZERO_WRITE",
            }
        )
        private_items.append(
            {
                "opportunity_id": opportunity_id,
                "source_m8_decision": "REQUEST_REPLAN",
                "original_spec": dataclass_to_dict(result.original_spec),
                "replanned_spec": dataclass_to_dict(result.replanned_spec),
                "original_plan_signature": result.original_plan_signature,
                "replanned_plan_signature": result.replanned_plan_signature,
                "transformed_coverage_operation_count": result.transformed_operation_count,
            }
        )

    safe_report: dict[str, object] = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M9_REPLAN_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "human_approval_authority": False,
        "replan_authority": "EXACT_REQUEST_REPLAN_CASES_ONLY",
        "source_m1_report_sha256": m1_sha,
        "source_p1_input_sha256": p1_sha,
        "source_m8_safe_report_sha256": m8_sha,
        "master_document_id": contract.document_id,
        "master_revision_id": contract.revision_id,
        "master_content_hash": contract.content_hash,
        "replan_case_count": len(safe_items),
        "transformed_coverage_operation_count": total_transformed,
        "remaining_coverage_review_case_count": 0,
        "items": safe_items,
    }
    private_report: dict[str, object] = {
        "schema_version": 1,
        "source_contract_ref": M9_REPLAN_CONTRACT_REF,
        "classification": "LOCAL_PRIVATE_REPLANNED_SPEC",
        "shareable": False,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "source_m1_report_sha256": m1_sha,
        "source_p1_input_sha256": p1_sha,
        "source_m8_safe_report_sha256": m8_sha,
        "replan_case_count": len(private_items),
        "items": private_items,
    }
    return safe_report, private_report


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build deterministic coverage-safe replacement specs for exact M8 "
            "REQUEST_REPLAN cases without external writes."
        )
    )
    parser.add_argument("m1_report", type=Path)
    parser.add_argument("p1_input", type=Path)
    parser.add_argument("m8_safe_report", type=Path)
    parser.add_argument("--expected-m1-report-sha256")
    parser.add_argument("--expected-p1-input-sha256")
    parser.add_argument("--expected-m8-safe-report-sha256")
    parser.add_argument("--private-output", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        safe_output = _assert_runtime_output(args.output, private=False)
        private_output = _assert_runtime_output(args.private_output, private=True)
        safe_report, private_report = run(
            args.m1_report,
            args.p1_input,
            args.m8_safe_report,
            expected_m1_report_sha256=args.expected_m1_report_sha256,
            expected_p1_input_sha256=args.expected_p1_input_sha256,
            expected_m8_safe_report_sha256=args.expected_m8_safe_report_sha256,
        )
        private_output.parent.mkdir(parents=True, exist_ok=True)
        safe_output.parent.mkdir(parents=True, exist_ok=True)
        private_output.write_bytes(_render_json(private_report))
        private_sha = _file_sha256(private_output)
        safe_report["private_replan_artifact_sha256"] = private_sha
        safe_report["private_replan_artifact_persisted_under_runtime"] = True
        safe_output.write_bytes(_render_json(safe_report))
        sys.stdout.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "PASS",
                    "source_contract_ref": M9_REPLAN_CONTRACT_REF,
                    "replan_case_count": safe_report["replan_case_count"],
                    "transformed_coverage_operation_count": safe_report[
                        "transformed_coverage_operation_count"
                    ],
                    "external_write_count": 0,
                    "materialization_authority": False,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        )
        return 0
    except (
        CoverageSafeReplanError,
        CoverageSafeReplanCliError,
        ResumeAdaptationError,
        ValueError,
        OSError,
    ) as exc:
        sys.stderr.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "STOPPED_SAFE",
                    "write_mode": "READ_ONLY",
                    "external_write_count": 0,
                    "materialization_authority": False,
                    "error": str(exc),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
