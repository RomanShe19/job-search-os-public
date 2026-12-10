from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from .input_json import load_json_object
from .reusable_variant_proposal import (
    M12_VARIANT_PROPOSAL_CONTRACT_REF,
    ReusableVariantProposalError,
    build_reusable_variant_groups,
)
from .runtime_binding import assert_hh_runtime_package_binding

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROOT = (_PACKAGE_ROOT / ".runtime").resolve()


class ReusableVariantProposalCliError(ValueError):
    """M12 source/output binding failed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        raise ReusableVariantProposalCliError(f"M12_EXPECTED_SHA256_REQUIRED:{label}")
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise ReusableVariantProposalCliError(f"M12_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise ReusableVariantProposalCliError(f"M12_SHA256_MISMATCH:{label}")
    return actual


def _assert_runtime_output(path: Path) -> Path:
    resolved = path.resolve(strict=False)
    if resolved == _RUNTIME_ROOT or _RUNTIME_ROOT not in resolved.parents:
        raise ReusableVariantProposalCliError("M12_OUTPUT_OUTSIDE_PACKAGE_RUNTIME")
    if resolved.name.endswith(".local.json"):
        raise ReusableVariantProposalCliError("M12_SAFE_OUTPUT_LOCAL_SUFFIX_FORBIDDEN")
    return resolved


def _required_text(report: dict[str, Any], name: str) -> str:
    value = report.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ReusableVariantProposalCliError(f"M12_SOURCE_IDENTITY_INVALID:{name}")
    return value.strip()


def run(
    m11_report_path: Path,
    m1_report_path: Path,
    *,
    expected_m11_report_sha256: str | None = None,
    expected_m1_report_sha256: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, object]:
    assert_hh_runtime_package_binding(repo_root)
    m11_sha = _assert_expected_sha256(
        m11_report_path,
        expected_m11_report_sha256,
        "M11_REPORT",
    )
    m1_sha = _assert_expected_sha256(
        m1_report_path,
        expected_m1_report_sha256,
        "M1_REPORT",
    )
    m11_report = load_json_object(m11_report_path)
    m1_report = load_json_object(m1_report_path)

    if _required_text(m11_report, "source_m1_report_sha256").casefold() != m1_sha:
        raise ReusableVariantProposalCliError("M12_M11_M1_REPORT_HASH_MISMATCH")

    groups = build_reusable_variant_groups(m11_report, m1_report)
    effective_candidate_count = m11_report.get("effective_candidate_count")
    if isinstance(effective_candidate_count, bool) or not isinstance(
        effective_candidate_count, int
    ):
        raise ReusableVariantProposalCliError("M12_EFFECTIVE_COUNT_INVALID")

    grouped_opportunity_count = sum(group.member_count for group in groups)
    if grouped_opportunity_count != effective_candidate_count:
        raise ReusableVariantProposalCliError("M12_GROUPED_OPPORTUNITY_COUNT_MISMATCH")

    singleton_group_count = sum(1 for group in groups if not group.repeated_transform)
    repeated_groups = tuple(group for group in groups if group.repeated_transform)
    review_candidates = tuple(
        group for group in groups if group.eligible_for_human_variant_review
    )
    blocked_repeated = tuple(
        group
        for group in repeated_groups
        if not group.eligible_for_human_variant_review
    )

    safe_groups: list[dict[str, object]] = []
    for group in groups:
        safe_groups.append(
            {
                "group_id": group.group_id,
                "effective_plan_signature": group.effective_plan_signature,
                "opportunity_ids": list(group.opportunity_ids),
                "member_count": group.member_count,
                "repeated_transform": group.repeated_transform,
                "material_or_unknown_gap_member_count": (
                    group.material_or_unknown_gap_member_count
                ),
                "coverage_gate_clear_count": group.coverage_gate_clear_count,
                "eligible_for_human_variant_review": (
                    group.eligible_for_human_variant_review
                ),
                "blockers": list(group.blockers),
                "proposal_id": group.proposal_id,
                "requires_human_approval": group.requires_human_approval,
                "reusable_variant_approved": False,
                "approved_variant_ref": None,
                "external_write_count": 0,
                "materialization_authority": False,
            }
        )

    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M12_VARIANT_PROPOSAL_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "human_variant_approval_authority": False,
        "external_write_count": 0,
        "materialization_authority": False,
        "source_m11_report_sha256": m11_sha,
        "source_m1_report_sha256": m1_sha,
        "master_document_id": _required_text(m11_report, "master_document_id"),
        "master_revision_id": _required_text(m11_report, "master_revision_id"),
        "master_content_hash": _required_text(m11_report, "master_content_hash"),
        "effective_candidate_count": effective_candidate_count,
        "grouped_opportunity_count": grouped_opportunity_count,
        "reuse_group_count": len(groups),
        "singleton_group_count": singleton_group_count,
        "repeated_group_count": len(repeated_groups),
        "repeated_member_count": sum(group.member_count for group in repeated_groups),
        "human_review_candidate_group_count": len(review_candidates),
        "human_review_candidate_member_count": sum(
            group.member_count for group in review_candidates
        ),
        "blocked_repeated_group_count": len(blocked_repeated),
        "reusable_variant_approved_count": 0,
        "approved_variant_ref_count": 0,
        "groups": safe_groups,
    }


def _render_json(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Group exact effective transformations into zero-write reusable-variant "
            "proposal candidates without approving a VariantSpec."
        )
    )
    parser.add_argument("m11_report", type=Path)
    parser.add_argument("m1_report", type=Path)
    parser.add_argument("--expected-m11-report-sha256")
    parser.add_argument("--expected-m1-report-sha256")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        output = _assert_runtime_output(args.output)
        report = run(
            args.m11_report,
            args.m1_report,
            expected_m11_report_sha256=args.expected_m11_report_sha256,
            expected_m1_report_sha256=args.expected_m1_report_sha256,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(_render_json(report))
        sys.stdout.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "PASS",
                    "source_contract_ref": M12_VARIANT_PROPOSAL_CONTRACT_REF,
                    "effective_candidate_count": report["effective_candidate_count"],
                    "reuse_group_count": report["reuse_group_count"],
                    "human_review_candidate_group_count": report[
                        "human_review_candidate_group_count"
                    ],
                    "reusable_variant_approved_count": 0,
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
        ReusableVariantProposalError,
        ReusableVariantProposalCliError,
        ValueError,
        OSError,
    ) as exc:
        sys.stderr.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "STOPPED_SAFE",
                    "write_mode": "READ_ONLY",
                    "human_variant_approval_authority": False,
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
