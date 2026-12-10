from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .first_write_authorization import (
    M16_FIRST_WRITE_AUTHORIZATION_CONTRACT_REF,
    FirstWriteAuthorizationError,
    build_first_write_authorization_package,
)
from .input_json import load_json_object
from .native_serialization_foundation import (
    M14_NATIVE_SERIALIZATION_CONTRACT_REF,
    NativeSerializationFoundationError,
    build_native_serialization_foundation,
)
from .runtime_binding import assert_hh_runtime_package_binding
from .write_readback_foundation import (
    M15_WRITE_READBACK_CONTRACT_REF,
    WriteReadbackFoundationError,
    build_write_readback_foundation,
)

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROOT = (_PACKAGE_ROOT / ".runtime").resolve()


class FirstWriteFoundationsCliError(ValueError):
    """M14-M16 source or output binding failed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        raise FirstWriteFoundationsCliError(f"FOUNDATIONS_EXPECTED_SHA256_REQUIRED:{label}")
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise FirstWriteFoundationsCliError(f"FOUNDATIONS_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise FirstWriteFoundationsCliError(f"FOUNDATIONS_SHA256_MISMATCH:{label}")
    return actual


def _assert_runtime_output_root(path: Path) -> Path:
    resolved = path.resolve(strict=False)
    if resolved == _RUNTIME_ROOT:
        return resolved
    if _RUNTIME_ROOT not in resolved.parents:
        raise FirstWriteFoundationsCliError("FOUNDATIONS_OUTPUT_OUTSIDE_PACKAGE_RUNTIME")
    return resolved


def _render(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _m14_report(m11_sha: str, foundation: Any) -> dict[str, object]:
    blocker_counts: Counter[str] = Counter()
    items: list[dict[str, object]] = []
    for item in foundation.items:
        blocker_counts.update(blocker.value for blocker in item.blockers)
        items.append(
            {
                "opportunity_id": item.opportunity_id,
                "effective_spec_id": item.effective_spec_id,
                "effective_spec_hash": item.effective_spec_hash,
                "effective_plan_signature": item.effective_plan_signature,
                "source_projection_hash": item.source_projection_hash,
                "native_evidence_binding_key": item.native_evidence_binding_key,
                "native_content_identity_state": item.native_content_identity_state,
                "expected_content_hash": None,
                "blockers": [blocker.value for blocker in item.blockers],
                "external_write_count": 0,
                "materialization_authority": False,
            }
        )
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M14_NATIVE_SERIALIZATION_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "source_m11_report_sha256": m11_sha,
        "candidate_count": len(items),
        "native_content_identity_ready_count": 0,
        "native_content_identity_blocked_count": len(items),
        "blocker_counts": dict(sorted(blocker_counts.items())),
        "external_write_count": 0,
        "materialization_authority": False,
        "items": items,
    }


def _m15_report(m14_sha: str, foundation: Any) -> dict[str, object]:
    blocker_counts: Counter[str] = Counter()
    items: list[dict[str, object]] = []
    for item in foundation.items:
        blocker_counts.update(blocker.value for blocker in item.blockers)
        items.append(
            {
                "opportunity_id": item.opportunity_id,
                "effective_spec_id": item.effective_spec_id,
                "native_evidence_binding_key": item.native_evidence_binding_key,
                "write_readback_binding_key": item.write_readback_binding_key,
                "inventory_version_identity_state": item.inventory_version_identity_state,
                "write_surface_state": item.write_surface_state,
                "post_write_readback_state": item.post_write_readback_state,
                "mutation_method": None,
                "mutation_target": None,
                "version_precondition": None,
                "readback_target": None,
                "blockers": [blocker.value for blocker in item.blockers],
                "external_write_count": 0,
                "materialization_authority": False,
                "mutation_authority": False,
            }
        )
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M15_WRITE_READBACK_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "source_m14_report_sha256": m14_sha,
        "candidate_count": len(items),
        "inventory_version_identity_ready_count": 0,
        "write_surface_ready_count": 0,
        "post_write_readback_ready_count": 0,
        "blocker_counts": dict(sorted(blocker_counts.items())),
        "external_write_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "items": items,
    }


def _m16_report(
    m11_sha: str,
    m13_sha: str,
    m14_sha: str,
    m15_sha: str,
    package: Any,
) -> dict[str, object]:
    blocker_counts: Counter[str] = Counter()
    items: list[dict[str, object]] = []
    for item in package.items:
        blocker_counts.update(blocker.value for blocker in item.blockers)
        items.append(
            {
                "opportunity_id": item.opportunity_id,
                "effective_spec_id": item.effective_spec_id,
                "package_id": item.package_id,
                "current_freshness_state": item.current_freshness_state,
                "native_content_identity_state": item.native_content_identity_state,
                "inventory_version_identity_state": item.inventory_version_identity_state,
                "write_surface_state": item.write_surface_state,
                "post_write_readback_state": item.post_write_readback_state,
                "authorization_state": item.authorization_state,
                "explicit_user_authorization_required": True,
                "blockers": [blocker.value for blocker in item.blockers],
                "external_write_count": 0,
                "materialization_authority": False,
                "mutation_authority": False,
            }
        )
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M16_FIRST_WRITE_AUTHORIZATION_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "source_m11_report_sha256": m11_sha,
        "source_m13_report_sha256": m13_sha,
        "source_m14_report_sha256": m14_sha,
        "source_m15_report_sha256": m15_sha,
        "candidate_count": len(items),
        "ready_for_explicit_authorization_count": package.ready_for_explicit_authorization_count,
        "blocked_count": package.blocked_count,
        "external_write_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "items": items,
    }


def run(
    m11_report_path: Path,
    m13_report_path: Path,
    *,
    expected_m11_report_sha256: str | None,
    expected_m13_report_sha256: str | None,
    output_root: Path,
    repo_root: Path | None = None,
) -> dict[str, object]:
    assert_hh_runtime_package_binding(repo_root)
    m11_sha = _assert_expected_sha256(
        m11_report_path, expected_m11_report_sha256, "M11_REPORT"
    )
    m13_sha = _assert_expected_sha256(
        m13_report_path, expected_m13_report_sha256, "M13_REPORT"
    )
    m11_report = load_json_object(m11_report_path)
    m13_report = load_json_object(m13_report_path)
    if m13_report.get("source_m11_report_sha256") != m11_sha:
        raise FirstWriteFoundationsCliError("FOUNDATIONS_M13_M11_HASH_MISMATCH")

    root = _assert_runtime_output_root(output_root)
    root.mkdir(parents=True, exist_ok=True)
    m14_path = root / "m14_native_serialization_foundation_report.json"
    m15_path = root / "m15_write_readback_foundation_report.json"
    m16_path = root / "m16_first_write_authorization_report.json"

    m14 = build_native_serialization_foundation(m11_report)
    m14_report = _m14_report(m11_sha, m14)
    m14_path.write_bytes(_render(m14_report))
    m14_sha = _file_sha256(m14_path)

    m15 = build_write_readback_foundation(m14)
    m15_report = _m15_report(m14_sha, m15)
    m15_path.write_bytes(_render(m15_report))
    m15_sha = _file_sha256(m15_path)

    m16 = build_first_write_authorization_package(m11_report, m13_report, m14, m15)
    m16_report = _m16_report(m11_sha, m13_sha, m14_sha, m15_sha, m16)
    m16_path.write_bytes(_render(m16_report))
    m16_sha = _file_sha256(m16_path)

    return {
        "schema_version": 1,
        "state": "PASS",
        "candidate_count": len(m16.items),
        "m14_report_sha256": m14_sha,
        "m15_report_sha256": m15_sha,
        "m16_report_sha256": m16_sha,
        "ready_for_explicit_authorization_count": m16.ready_for_explicit_authorization_count,
        "blocked_count": m16.blocked_count,
        "external_write_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build M14-M16 HH native/write/read-back/first-write authorization foundations "
            "from accepted local reports without network calls or mutations."
        )
    )
    parser.add_argument("m11_report", type=Path)
    parser.add_argument("m13_report", type=Path)
    parser.add_argument("--expected-m11-report-sha256", required=True)
    parser.add_argument("--expected-m13-report-sha256", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()

    try:
        result = run(
            args.m11_report,
            args.m13_report,
            expected_m11_report_sha256=args.expected_m11_report_sha256,
            expected_m13_report_sha256=args.expected_m13_report_sha256,
            output_root=args.output_root,
        )
        sys.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n")
        return 0
    except (
        FirstWriteAuthorizationError,
        FirstWriteFoundationsCliError,
        NativeSerializationFoundationError,
        WriteReadbackFoundationError,
        ValueError,
        OSError,
    ) as exc:
        sys.stderr.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "STOPPED_SAFE",
                    "external_write_count": 0,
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
