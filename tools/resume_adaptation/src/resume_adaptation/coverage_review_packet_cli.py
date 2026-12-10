from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from .coverage_review_packet import build_coverage_review_packet
from .errors import ResumeAdaptationError
from .hh_verification_adapter import load_hh_verification_evidence
from .input_json import load_json_object, master_from_json
from .master_contract import load_master_source_contract
from .runtime_binding import assert_hh_runtime_package_binding

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        return actual
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise ValueError(f"M7_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise ValueError(f"M7_SHA256_MISMATCH:{label}")
    return actual


def _render_json(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _runtime_root() -> Path:
    return Path(__file__).resolve().parents[2] / ".runtime"


def _assert_private_output_path(path: Path, *, runtime_root: Path | None = None) -> None:
    if not path.name.endswith(".local.json"):
        raise ValueError("M7_PRIVATE_OUTPUT_SUFFIX_REQUIRED")
    root = (runtime_root or _runtime_root()).resolve()
    candidate = path.resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("M7_PRIVATE_OUTPUT_RUNTIME_REQUIRED")


def run(
    m1_report_path: Path,
    p1_input_path: Path,
    *,
    verification_root: Path,
    verification_ids: tuple[str, ...] | None = None,
    expected_candidates: int | None = None,
    expected_m1_report_sha256: str | None = None,
    expected_p1_input_sha256: str | None = None,
    repo_root: Path | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    assert_hh_runtime_package_binding(repo_root)
    report_sha256 = _assert_expected_sha256(
        m1_report_path, expected_m1_report_sha256, "M1_REPORT"
    )
    input_sha256 = _assert_expected_sha256(
        p1_input_path, expected_p1_input_sha256, "P1_INPUT"
    )

    report = load_json_object(m1_report_path)
    p1_input = load_json_object(p1_input_path)
    master_raw = p1_input.get("master")
    if not isinstance(master_raw, dict):
        raise ValueError("M7_MASTER_INPUT_INVALID")
    contract = load_master_source_contract(repo_root)
    master = master_from_json(
        master_raw,
        expected_document_id=contract.document_id,
        expected_revision_id=contract.revision_id,
        expected_content_hash=contract.content_hash,
        require_paragraphs=True,
    )

    evidence = load_hh_verification_evidence(
        verification_root,
        verification_ids=verification_ids,
    )
    result = build_coverage_review_packet(
        report,
        master=master,
        verification_evidence=evidence,
    )
    safe_report = dict(result.safe_report)
    private_packet = dict(result.private_packet)
    safe_report.update(
        {
            "source_m1_report_sha256": report_sha256,
            "source_p1_input_sha256": input_sha256,
            "verification_evidence_count": len(evidence),
            "master_document_id": contract.document_id,
            "master_revision_id": contract.revision_id,
            "master_content_hash": contract.content_hash,
        }
    )
    private_packet.update(
        {
            "source_m1_report_sha256": report_sha256,
            "source_p1_input_sha256": input_sha256,
            "master_document_id": contract.document_id,
            "master_revision_id": contract.revision_id,
            "master_content_hash": contract.content_hash,
        }
    )
    if expected_candidates is not None:
        if expected_candidates <= 0:
            raise ValueError("M7_EXPECTED_CANDIDATES_INVALID")
        items = report.get("items")
        if not isinstance(items, list):
            raise ValueError("M7_SOURCE_ITEMS_INVALID")
        if len(items) != expected_candidates:
            raise ValueError(
                f"M7_CANDIDATE_COUNT_MISMATCH:{len(items)}!={expected_candidates}"
            )
    return safe_report, private_packet


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build a repository-safe coverage-review summary and a local-private human "
            "review packet from the accepted M1 HH planning report."
        )
    )
    parser.add_argument("m1_report", type=Path)
    parser.add_argument("p1_input", type=Path)
    parser.add_argument("--verification-root", type=Path, required=True)
    parser.add_argument("--verification-id", action="append", dest="verification_ids")
    parser.add_argument("--expected-candidates", type=int)
    parser.add_argument("--expected-m1-report-sha256")
    parser.add_argument("--expected-p1-input-sha256")
    parser.add_argument("--private-output", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    try:
        _assert_private_output_path(args.private_output)
        safe_report, private_packet = run(
            args.m1_report,
            args.p1_input,
            verification_root=args.verification_root,
            verification_ids=(
                tuple(args.verification_ids) if args.verification_ids is not None else None
            ),
            expected_candidates=args.expected_candidates,
            expected_m1_report_sha256=args.expected_m1_report_sha256,
            expected_p1_input_sha256=args.expected_p1_input_sha256,
        )
        private_rendered = _render_json(private_packet)
        args.private_output.parent.mkdir(parents=True, exist_ok=True)
        args.private_output.write_text(private_rendered, encoding="utf-8")
        private_hash = _file_sha256(args.private_output)
        safe_report["private_packet_sha256"] = private_hash
        safe_report["private_packet_persisted_under_runtime"] = True
        rendered = _render_json(safe_report)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 0
    except (ResumeAdaptationError, ValueError, OSError) as exc:
        sys.stderr.write(
            _render_json(
                {
                    "schema_version": 1,
                    "state": "STOPPED_SAFE",
                    "write_mode": "READ_ONLY",
                    "authorization_state": "ZERO_WRITE_ONLY",
                    "external_write_count": 0,
                    "materialization_authority": False,
                    "human_approval_authority": False,
                    "error": str(exc),
                }
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
