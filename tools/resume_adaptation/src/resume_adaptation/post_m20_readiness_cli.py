from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Mapping

from .input_json import load_json_object, master_from_json
from .master_contract import load_master_source_contract
from .post_m20_readiness import (
    M21_POST_M20_READINESS_CONTRACT_REF,
    PostM20ReadinessError,
    build_post_m20_readiness_report,
)
from .runtime_binding import assert_hh_runtime_package_binding

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROOT = (_PACKAGE_ROOT / ".runtime").resolve()


class PostM20ReadinessCliError(ValueError):
    """M21 source or output binding failed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        raise PostM20ReadinessCliError(f"M21_EXPECTED_SHA256_REQUIRED:{label}")
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise PostM20ReadinessCliError(f"M21_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise PostM20ReadinessCliError(f"M21_SHA256_MISMATCH:{label}")
    return actual


def _assert_runtime_output(path: Path) -> Path:
    resolved = path.resolve(strict=False)
    if resolved == _RUNTIME_ROOT or _RUNTIME_ROOT not in resolved.parents:
        raise PostM20ReadinessCliError("M21_OUTPUT_OUTSIDE_PACKAGE_RUNTIME")
    if resolved.name.endswith(".local.json"):
        raise PostM20ReadinessCliError("M21_SAFE_OUTPUT_LOCAL_SUFFIX_FORBIDDEN")
    return resolved


def _load_master(input_path: Path, repo_root: Path | None):
    payload = load_json_object(input_path)
    master_raw = payload.get("master")
    if not isinstance(master_raw, dict):
        raise PostM20ReadinessCliError("M21_MASTER_INPUT_INVALID")
    contract = load_master_source_contract(repo_root)
    master = master_from_json(
        master_raw,
        expected_document_id=contract.document_id,
        expected_revision_id=contract.revision_id,
        expected_content_hash=contract.content_hash,
        require_paragraphs=True,
    )
    return master, contract


def _render(payload: Mapping[str, object]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def run(
    m18_report_path: Path,
    m17_private_report_path: Path,
    m19_safe_report_path: Path,
    m20_decision_path: Path,
    p1_input_path: Path,
    *,
    expected_m18_report_sha256: str | None,
    expected_m17_private_report_sha256: str | None,
    expected_m19_safe_report_sha256: str | None,
    repo_root: Path | None = None,
) -> dict[str, object]:
    assert_hh_runtime_package_binding(repo_root)
    m18_sha = _assert_expected_sha256(
        m18_report_path, expected_m18_report_sha256, "M18_REPORT"
    )
    m17_sha = _assert_expected_sha256(
        m17_private_report_path,
        expected_m17_private_report_sha256,
        "M17_PRIVATE_REPORT",
    )
    m19_sha = _assert_expected_sha256(
        m19_safe_report_path,
        expected_m19_safe_report_sha256,
        "M19_SAFE_REPORT",
    )
    m20_sha = _file_sha256(m20_decision_path)

    m18_report = load_json_object(m18_report_path)
    m17_private = load_json_object(m17_private_report_path)
    m19_safe = load_json_object(m19_safe_report_path)
    m20_decisions = load_json_object(m20_decision_path)
    master, contract = _load_master(p1_input_path, repo_root)

    report = build_post_m20_readiness_report(
        m18_report,
        m17_private,
        m19_safe,
        m20_decisions,
        master=master,
        actual_m19_safe_sha256=m19_sha,
    )
    report.update(
        {
            "source_m18_report_sha256": m18_sha,
            "source_m17_private_report_sha256": m17_sha,
            "source_m19_safe_report_sha256": m19_sha,
            "source_m20_decision_manifest_sha256": m20_sha,
            "master_document_id": contract.document_id,
            "master_revision_id": contract.revision_id,
            "master_content_hash": contract.content_hash,
        }
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Integrate exact M20 current coverage approvals into accepted M18 current readiness "
            "and recompute only the three approved replacement source projections."
        )
    )
    parser.add_argument("m18_report", type=Path)
    parser.add_argument("m17_private_report", type=Path)
    parser.add_argument("m19_safe_report", type=Path)
    parser.add_argument("m20_decision_manifest", type=Path)
    parser.add_argument("p1_input", type=Path)
    parser.add_argument("--expected-m18-report-sha256", required=True)
    parser.add_argument("--expected-m17-private-report-sha256", required=True)
    parser.add_argument("--expected-m19-safe-report-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        output = _assert_runtime_output(args.output)
        report = run(
            args.m18_report,
            args.m17_private_report,
            args.m19_safe_report,
            args.m20_decision_manifest,
            args.p1_input,
            expected_m18_report_sha256=args.expected_m18_report_sha256,
            expected_m17_private_report_sha256=args.expected_m17_private_report_sha256,
            expected_m19_safe_report_sha256=args.expected_m19_safe_report_sha256,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(_render(report))
        sys.stdout.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "PASS",
                    "source_contract_ref": M21_POST_M20_READINESS_CONTRACT_REF,
                    "candidate_count": report["candidate_count"],
                    "current_planning_ready_count": report["current_planning_ready_count"],
                    "current_not_plannable_count": report["current_not_plannable_count"],
                    "current_coverage_review_required_count": report[
                        "current_coverage_review_required_count"
                    ],
                    "current_source_projection_ready_count": report[
                        "current_source_projection_ready_count"
                    ],
                    "ready_for_explicit_authorization_count": report[
                        "ready_for_explicit_authorization_count"
                    ],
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
    except (
        PostM20ReadinessError,
        PostM20ReadinessCliError,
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
