from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .effective_readiness import (
    M11_READINESS_CONTRACT_REF,
    EffectiveReadinessError,
    build_effective_readiness_ledger,
)
from .input_json import load_json_object
from .runtime_binding import assert_hh_runtime_package_binding

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROOT = (_PACKAGE_ROOT / ".runtime").resolve()


class EffectiveReadinessCliError(ValueError):
    """M11 source/output binding failed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None) -> str:
    actual = _file_sha256(path)
    if expected is None:
        raise EffectiveReadinessCliError("M11_EXPECTED_M10_SHA256_REQUIRED")
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise EffectiveReadinessCliError("M11_EXPECTED_M10_SHA256_INVALID")
    if actual != normalized:
        raise EffectiveReadinessCliError("M11_M10_SHA256_MISMATCH")
    return actual


def _assert_runtime_output(path: Path) -> Path:
    resolved = path.resolve(strict=False)
    if resolved == _RUNTIME_ROOT or _RUNTIME_ROOT not in resolved.parents:
        raise EffectiveReadinessCliError("M11_OUTPUT_OUTSIDE_PACKAGE_RUNTIME")
    if resolved.name.endswith(".local.json"):
        raise EffectiveReadinessCliError("M11_SAFE_OUTPUT_LOCAL_SUFFIX_FORBIDDEN")
    return resolved


def _required_source_hash(report: dict[str, Any], name: str) -> str:
    value = report.get(name)
    if not isinstance(value, str) or _SHA256_HEX.fullmatch(value.casefold()) is None:
        raise EffectiveReadinessCliError(f"M11_M10_SOURCE_HASH_INVALID:{name}")
    return value.casefold()


def _required_text(report: dict[str, Any], name: str) -> str:
    value = report.get(name)
    if not isinstance(value, str) or not value.strip():
        raise EffectiveReadinessCliError(f"M11_M10_SOURCE_IDENTITY_INVALID:{name}")
    return value.strip()


def run(
    m10_report_path: Path,
    *,
    expected_m10_report_sha256: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, object]:
    assert_hh_runtime_package_binding(repo_root)
    m10_sha = _assert_expected_sha256(m10_report_path, expected_m10_report_sha256)
    m10_report = load_json_object(m10_report_path)
    ledger = build_effective_readiness_ledger(m10_report)

    source_hashes = {
        name: _required_source_hash(m10_report, name)
        for name in (
            "source_m1_report_sha256",
            "source_p1_input_sha256",
            "source_m8_safe_report_sha256",
            "source_m9_safe_report_sha256",
            "source_m9_private_replan_sha256",
        )
    }
    master_identity = {
        name: _required_text(m10_report, name)
        for name in (
            "master_document_id",
            "master_revision_id",
            "master_content_hash",
        )
    }

    coverage_states = Counter(item.coverage_gate_state for item in ledger)
    blocker_counts: Counter[str] = Counter()
    safe_items: list[dict[str, object]] = []
    for item in ledger:
        blockers = [blocker.value for blocker in item.blockers]
        blocker_counts.update(blockers)
        safe_items.append(
            {
                "opportunity_id": item.opportunity_id,
                "spec_origin": item.spec_origin,
                "effective_spec_id": item.effective_spec_id,
                "effective_spec_hash": item.effective_spec_hash,
                "effective_plan_signature": item.effective_plan_signature,
                "source_projection_hash": item.source_projection_hash,
                "semantic_identity_state": item.semantic_identity_state,
                "coverage_gate_state": item.coverage_gate_state,
                "source_projection_state": item.source_projection_state,
                "current_freshness_state": item.current_freshness_state,
                "native_content_identity_state": item.native_content_identity_state,
                "inventory_version_identity_state": item.inventory_version_identity_state,
                "reusable_variant_state": item.reusable_variant_state,
                "write_surface_state": item.write_surface_state,
                "post_write_readback_state": item.post_write_readback_state,
                "materialization_state": item.materialization_state,
                "blockers": blockers,
                "external_write_count": 0,
                "materialization_authority": False,
            }
        )

    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M11_READINESS_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "source_m10_report_sha256": m10_sha,
        **source_hashes,
        **master_identity,
        "effective_candidate_count": len(ledger),
        "semantic_identity_proven_count": len(ledger),
        "coverage_gate_clear_count": len(ledger),
        "coverage_gate_satisfied_count": coverage_states["SATISFIED"],
        "coverage_gate_not_required_count": coverage_states["NOT_REQUIRED"],
        "source_projection_ready_count": len(ledger),
        "current_freshness_ready_count": 0,
        "native_content_identity_ready_count": 0,
        "inventory_version_identity_ready_count": 0,
        "reusable_variant_approved_count": 0,
        "write_surface_ready_count": 0,
        "post_write_readback_ready_count": 0,
        "materialization_ready_count": 0,
        "m4_dependency_state": "M4_NOT_ACCEPTED_EXTERNAL_BLOCKER",
        "blocker_counts": dict(sorted(blocker_counts.items())),
        "items": safe_items,
    }


def _render_json(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build a zero-write effective materialization-readiness ledger from the accepted "
            "M10 source-presentation report."
        )
    )
    parser.add_argument("m10_report", type=Path)
    parser.add_argument("--expected-m10-report-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        output = _assert_runtime_output(args.output)
        report = run(
            args.m10_report,
            expected_m10_report_sha256=args.expected_m10_report_sha256,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(_render_json(report))
        sys.stdout.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "PASS",
                    "source_contract_ref": M11_READINESS_CONTRACT_REF,
                    "effective_candidate_count": report["effective_candidate_count"],
                    "coverage_gate_clear_count": report["coverage_gate_clear_count"],
                    "materialization_ready_count": report["materialization_ready_count"],
                    "external_write_count": 0,
                    "materialization_authority": False,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        )
        return 0
    except (EffectiveReadinessError, EffectiveReadinessCliError, ValueError, OSError) as exc:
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
