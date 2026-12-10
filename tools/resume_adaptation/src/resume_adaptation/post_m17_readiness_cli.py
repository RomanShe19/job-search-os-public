from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

from .input_json import load_json_object, master_from_json
from .master_contract import load_master_source_contract
from .post_m17_readiness import (
    M18_POST_M17_READINESS_CONTRACT_REF,
    PostM17ReadinessError,
    build_post_m17_readiness_ledger,
)
from .runtime_binding import assert_hh_runtime_package_binding

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROOT = (_PACKAGE_ROOT / ".runtime").resolve()
_ACCEPTED_M17_HEAD = "1ce38770a1b2d9a9178be44cb3dca6c3222e6ac1"


class PostM17ReadinessCliError(ValueError):
    """Post-M17 source or output binding failed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        raise PostM17ReadinessCliError(f"M18_EXPECTED_SHA256_REQUIRED:{label}")
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise PostM17ReadinessCliError(f"M18_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise PostM17ReadinessCliError(f"M18_SHA256_MISMATCH:{label}")
    return actual


def _assert_runtime_output(path: Path) -> Path:
    resolved = path.resolve(strict=False)
    if resolved == _RUNTIME_ROOT or _RUNTIME_ROOT not in resolved.parents:
        raise PostM17ReadinessCliError("M18_OUTPUT_OUTSIDE_PACKAGE_RUNTIME")
    if resolved.name.endswith(".local.json"):
        raise PostM17ReadinessCliError("M18_SAFE_OUTPUT_LOCAL_SUFFIX_FORBIDDEN")
    return resolved


def _load_master(input_path: Path, repo_root: Path | None):
    payload = load_json_object(input_path)
    master_raw = payload.get("master")
    if not isinstance(master_raw, dict):
        raise PostM17ReadinessCliError("M18_MASTER_INPUT_INVALID")
    contract = load_master_source_contract(repo_root)
    master = master_from_json(
        master_raw,
        expected_document_id=contract.document_id,
        expected_revision_id=contract.revision_id,
        expected_content_hash=contract.content_hash,
        require_paragraphs=True,
    )
    return master, contract


def _assert_master_binding(m11_report: Mapping[str, Any], master, contract) -> None:
    expected = {
        "master_document_id": master.master_doc_id,
        "master_revision_id": master.master_revision_id,
        "master_content_hash": contract.content_hash,
    }
    for name, value in expected.items():
        if m11_report.get(name) != value:
            raise PostM17ReadinessCliError(f"M18_M11_MASTER_IDENTITY_DRIFT:{name}")


def _render(payload: Mapping[str, object]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _safe_item(item) -> dict[str, object]:
    return {
        "opportunity_id": item.opportunity_id,
        "current_plan_origin": item.current_plan_origin,
        "baseline_effective_spec_id": item.baseline_effective_spec_id,
        "baseline_effective_spec_hash": item.baseline_effective_spec_hash,
        "baseline_effective_plan_signature": item.baseline_effective_plan_signature,
        "current_effective_spec_id": item.current_effective_spec_id,
        "current_effective_spec_hash": item.current_effective_spec_hash,
        "current_effective_plan_signature": item.current_effective_plan_signature,
        "current_evidence_digest": item.current_evidence_digest,
        "current_freshness_state": item.current_freshness_state,
        "current_planning_state": item.current_planning_state,
        "current_coverage_gate_state": item.current_coverage_gate_state,
        "current_source_projection_state": item.current_source_projection_state,
        "current_source_projection_hash": item.current_source_projection_hash,
        "native_content_identity_state": item.native_content_identity_state,
        "expected_content_hash": None,
        "inventory_version_identity_state": item.inventory_version_identity_state,
        "write_surface_state": item.write_surface_state,
        "post_write_readback_state": item.post_write_readback_state,
        "authorization_state": item.authorization_state,
        "blockers": [blocker.value for blocker in item.blockers],
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }


def run(
    m11_report_path: Path,
    m17_safe_report_path: Path,
    m17_private_report_path: Path,
    m17_guard_report_path: Path,
    p1_input_path: Path,
    *,
    expected_m11_report_sha256: str | None,
    expected_m17_safe_report_sha256: str | None,
    expected_m17_guard_report_sha256: str | None,
    repo_root: Path | None = None,
) -> dict[str, object]:
    assert_hh_runtime_package_binding(repo_root)
    m11_sha = _assert_expected_sha256(
        m11_report_path, expected_m11_report_sha256, "M11_REPORT"
    )
    m17_safe_sha = _assert_expected_sha256(
        m17_safe_report_path, expected_m17_safe_report_sha256, "M17_SAFE_REPORT"
    )
    m17_guard_sha = _assert_expected_sha256(
        m17_guard_report_path, expected_m17_guard_report_sha256, "M17_GUARD_REPORT"
    )
    m17_private_sha = _file_sha256(m17_private_report_path)

    m11 = load_json_object(m11_report_path)
    m17_safe = load_json_object(m17_safe_report_path)
    m17_private = load_json_object(m17_private_report_path)
    m17_guard = load_json_object(m17_guard_report_path)
    master, master_contract = _load_master(p1_input_path, repo_root)
    _assert_master_binding(m11, master, master_contract)
    if m17_safe.get("source_m11_report_sha256") != m11_sha:
        raise PostM17ReadinessCliError("M18_M17_M11_HASH_MISMATCH")

    ledger = build_post_m17_readiness_ledger(
        m11,
        m17_safe,
        m17_private,
        m17_guard,
        master,
    )
    blocker_counts: Counter[str] = Counter()
    origin_counts: Counter[str] = Counter()
    items: list[dict[str, object]] = []
    for item in ledger:
        blocker_counts.update(blocker.value for blocker in item.blockers)
        origin_counts[item.current_plan_origin] += 1
        items.append(_safe_item(item))

    planning_ready = sum(item.current_planning_ready for item in ledger)
    review_required = sum(
        item.current_coverage_gate_state == "REVIEW_REQUIRED" for item in ledger
    )
    projection_ready = sum(item.current_source_projection_ready for item in ledger)
    current_not_plannable = sum(
        item.current_planning_state == "BLOCKED_NOT_PLANNABLE" for item in ledger
    )
    current_freshness_ready = sum(
        item.current_freshness_state == "PROVEN_BY_ACCEPTED_M17" for item in ledger
    )

    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M18_POST_M17_READINESS_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "source_m11_report_sha256": m11_sha,
        "source_m17_safe_report_sha256": m17_safe_sha,
        "source_m17_private_report_sha256": m17_private_sha,
        "source_m17_guard_report_sha256": m17_guard_sha,
        "accepted_m17_implementation_head": _ACCEPTED_M17_HEAD,
        "candidate_count": len(ledger),
        "current_freshness_ready_count": current_freshness_ready,
        "current_planning_ready_count": planning_ready,
        "current_not_plannable_count": current_not_plannable,
        "current_coverage_review_required_count": review_required,
        "current_coverage_clear_count": planning_ready - review_required,
        "current_source_projection_ready_count": projection_ready,
        "current_source_projection_pending_review_count": review_required,
        "native_content_identity_ready_count": 0,
        "inventory_version_identity_ready_count": 0,
        "write_surface_ready_count": 0,
        "post_write_readback_ready_count": 0,
        "materialization_ready_count": 0,
        "ready_for_explicit_authorization_count": 0,
        "m4_dependency_state": "M4_NOT_ACCEPTED_EXTERNAL_BLOCKER",
        "current_plan_origin_counts": dict(sorted(origin_counts.items())),
        "blocker_counts": dict(sorted(blocker_counts.items())),
        "remaining_independent_blockers": [
            "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
            "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
            "HH_WRITE_SURFACE_UNPROVEN",
            "HH_POST_WRITE_READBACK_UNPROVEN",
        ],
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "items": items,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Integrate accepted M17 current planning into a new zero-write readiness ledger "
            "without rewriting historical M11/M13-M16 artifacts."
        )
    )
    parser.add_argument("m11_report", type=Path)
    parser.add_argument("m17_safe_report", type=Path)
    parser.add_argument("m17_private_report", type=Path)
    parser.add_argument("m17_guard_report", type=Path)
    parser.add_argument("p1_input", type=Path)
    parser.add_argument("--expected-m11-report-sha256", required=True)
    parser.add_argument("--expected-m17-safe-report-sha256", required=True)
    parser.add_argument("--expected-m17-guard-report-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        output = _assert_runtime_output(args.output)
        report = run(
            args.m11_report,
            args.m17_safe_report,
            args.m17_private_report,
            args.m17_guard_report,
            args.p1_input,
            expected_m11_report_sha256=args.expected_m11_report_sha256,
            expected_m17_safe_report_sha256=args.expected_m17_safe_report_sha256,
            expected_m17_guard_report_sha256=args.expected_m17_guard_report_sha256,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(_render(report))
        sys.stdout.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "PASS",
                    "source_contract_ref": M18_POST_M17_READINESS_CONTRACT_REF,
                    "candidate_count": report["candidate_count"],
                    "current_planning_ready_count": report["current_planning_ready_count"],
                    "current_not_plannable_count": report["current_not_plannable_count"],
                    "current_coverage_review_required_count": report[
                        "current_coverage_review_required_count"
                    ],
                    "current_source_projection_ready_count": report[
                        "current_source_projection_ready_count"
                    ],
                    "ready_for_explicit_authorization_count": 0,
                    "external_write_count": 0,
                    "pipeline_write_count": 0,
                    "hh_mutation_count": 0,
                    "materialization_authority": False,
                    "mutation_authority": False,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        )
        return 0
    except (PostM17ReadinessError, PostM17ReadinessCliError, ValueError, OSError) as exc:
        sys.stderr.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "STOPPED_SAFE",
                    "write_mode": "READ_ONLY",
                    "external_write_count": 0,
                    "pipeline_write_count": 0,
                    "hh_mutation_count": 0,
                    "materialization_authority": False,
                    "mutation_authority": False,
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
