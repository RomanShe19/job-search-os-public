from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import HHVerificationAdapterError
from .hh_verification_adapter import (
    HHVerificationContract,
    HHVerificationEvidence,
    current_hh_verification_contract,
    load_hh_verification_evidence,
)
from .input_json import load_json_object
from .materialization_freshness import (
    M13_FRESHNESS_CONTRACT_REF,
    MaterializationFreshnessError,
    build_materialization_freshness_ledger,
)
from .runtime_binding import assert_hh_runtime_package_binding

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROOT = (_PACKAGE_ROOT / ".runtime").resolve()
_NO_CURRENT_CONTRACT_RUN = "HH_CURRENT_CONTRACT_VERIFICATION_RUN_NOT_FOUND"


class MaterializationFreshnessCliError(ValueError):
    """M13 source, time or output binding failed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        raise MaterializationFreshnessCliError(f"M13_EXPECTED_SHA256_REQUIRED:{label}")
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise MaterializationFreshnessCliError(f"M13_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise MaterializationFreshnessCliError(f"M13_SHA256_MISMATCH:{label}")
    return actual


def _assert_runtime_output(path: Path) -> Path:
    resolved = path.resolve(strict=False)
    if resolved == _RUNTIME_ROOT or _RUNTIME_ROOT not in resolved.parents:
        raise MaterializationFreshnessCliError("M13_OUTPUT_OUTSIDE_PACKAGE_RUNTIME")
    if resolved.name.endswith(".local.json"):
        raise MaterializationFreshnessCliError("M13_SAFE_OUTPUT_LOCAL_SUFFIX_FORBIDDEN")
    return resolved


def _required_text(report: dict[str, Any], name: str) -> str:
    value = report.get(name)
    if not isinstance(value, str) or not value.strip():
        raise MaterializationFreshnessCliError(f"M13_SOURCE_IDENTITY_INVALID:{name}")
    return value.strip()


def _parse_as_of(value: str | None) -> tuple[datetime, str]:
    if value is None:
        parsed = datetime.now(UTC)
        return parsed, parsed.isoformat()
    text = value.strip()
    if not text:
        raise MaterializationFreshnessCliError("M13_AS_OF_EMPTY")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise MaterializationFreshnessCliError("M13_AS_OF_INVALID") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise MaterializationFreshnessCliError("M13_AS_OF_OFFSET_REQUIRED")
    utc_value = parsed.astimezone(UTC)
    return utc_value, utc_value.isoformat()


def _load_current_evidence(
    verification_root: Path,
    *,
    contract: HHVerificationContract,
    now: datetime,
) -> tuple[HHVerificationEvidence, ...]:
    """Load current-contract evidence, treating total absence as unproven freshness.

    The freshness ledger already models missing evidence explicitly. Only the adapter's
    sentinel for "no current-contract verification run exists" is converted to an empty
    evidence set. All integrity/safety errors remain fail-closed.
    """
    try:
        return load_hh_verification_evidence(
            verification_root,
            contract=contract,
            now=now,
        )
    except HHVerificationAdapterError as exc:
        if str(exc) == _NO_CURRENT_CONTRACT_RUN:
            return ()
        raise


def run(
    m11_report_path: Path,
    m1_report_path: Path,
    *,
    verification_root: Path,
    expected_m11_report_sha256: str | None = None,
    expected_m1_report_sha256: str | None = None,
    as_of: str | None = None,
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
        raise MaterializationFreshnessCliError("M13_M11_M1_REPORT_HASH_MISMATCH")

    now, as_of_normalized = _parse_as_of(as_of)
    contract = current_hh_verification_contract()
    evidence = _load_current_evidence(
        verification_root,
        contract=contract,
        now=now,
    )
    ledger = build_materialization_freshness_ledger(m11_report, m1_report, evidence)

    effective_candidate_count = m11_report.get("effective_candidate_count")
    if isinstance(effective_candidate_count, bool) or not isinstance(
        effective_candidate_count, int
    ):
        raise MaterializationFreshnessCliError("M13_EFFECTIVE_COUNT_INVALID")
    if len(ledger) != effective_candidate_count:
        raise MaterializationFreshnessCliError("M13_LEDGER_COUNT_MISMATCH")

    blocker_counts: Counter[str] = Counter()
    safe_items: list[dict[str, object]] = []
    current_ready_count = 0
    for item in ledger:
        if item.current_freshness_ready:
            current_ready_count += 1
        blocker_counts.update(blocker.value for blocker in item.blockers)
        safe_items.append(
            {
                "opportunity_id": item.opportunity_id,
                "current_freshness_state": item.current_freshness_state,
                "vacancy_status": item.vacancy_status,
                "checked_at": item.checked_at,
                "evidence_digest": item.evidence_digest,
                "freshness_blockers": [blocker.value for blocker in item.blockers],
                "remaining_materialization_blockers": list(
                    item.remaining_materialization_blockers
                ),
                "external_write_count": 0,
                "materialization_authority": False,
            }
        )

    remaining_universal_blockers = [
        "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
        "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
        "HH_WRITE_SURFACE_UNPROVEN",
        "HH_POST_WRITE_READBACK_UNPROVEN",
    ]
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M13_FRESHNESS_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "source_m11_report_sha256": m11_sha,
        "source_m1_report_sha256": m1_sha,
        "as_of": as_of_normalized,
        "verification_contract": {
            "qualification_adapter_ref": contract.qualification_adapter_ref,
            "qualification_model_ref": contract.qualification_model_ref,
            "qualification_contract_digest": contract.qualification_contract_digest,
            "verification_adapter_ref": contract.verification_adapter_ref,
            "verification_model_ref": contract.verification_model_ref,
            "verification_contract_digest": contract.verification_contract_digest,
            "final_verifier_adapter_ref": contract.final_verifier_adapter_ref,
            "final_verifier_contract_digest": contract.final_verifier_contract_digest,
            "exact_reuse_ttl_hours": contract.exact_reuse_ttl_hours,
        },
        "effective_candidate_count": effective_candidate_count,
        "loaded_current_evidence_count": len(evidence),
        "current_freshness_ready_count": current_ready_count,
        "current_freshness_blocked_count": effective_candidate_count - current_ready_count,
        "freshness_blocker_counts": dict(sorted(blocker_counts.items())),
        "remaining_universal_materialization_blockers": remaining_universal_blockers,
        "materialization_ready_count": 0,
        "items": safe_items,
    }


def _render_json(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Resolve current HH vacancy freshness for the accepted effective cohort from "
            "user-local verification artifacts without network calls or writes."
        )
    )
    parser.add_argument("m11_report", type=Path)
    parser.add_argument("m1_report", type=Path)
    parser.add_argument("--verification-root", type=Path, required=True)
    parser.add_argument("--expected-m11-report-sha256")
    parser.add_argument("--expected-m1-report-sha256")
    parser.add_argument("--as-of")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        output = _assert_runtime_output(args.output)
        report = run(
            args.m11_report,
            args.m1_report,
            verification_root=args.verification_root,
            expected_m11_report_sha256=args.expected_m11_report_sha256,
            expected_m1_report_sha256=args.expected_m1_report_sha256,
            as_of=args.as_of,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(_render_json(report))
        sys.stdout.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "PASS",
                    "source_contract_ref": M13_FRESHNESS_CONTRACT_REF,
                    "effective_candidate_count": report["effective_candidate_count"],
                    "current_freshness_ready_count": report[
                        "current_freshness_ready_count"
                    ],
                    "current_freshness_blocked_count": report[
                        "current_freshness_blocked_count"
                    ],
                    "materialization_ready_count": 0,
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
        HHVerificationAdapterError,
        MaterializationFreshnessError,
        MaterializationFreshnessCliError,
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
