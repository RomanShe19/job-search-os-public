from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .errors import ResumeAdaptationError
from .hh_native_field_contract import (
    HHFieldOwnership,
    HHNativeFieldBlocker,
    assess_hh_native_field_contract,
)
from .input_json import load_json_object, master_from_json
from .master_contract import load_master_source_contract
from .materialization_from_m1 import spec_from_m1_report
from .models import ApplicationChannel, dataclass_to_dict
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_SHARED_OWNERSHIP = {
    HHFieldOwnership.PROFILE_SHARED_WITH_RESUME_VISIBILITY,
    HHFieldOwnership.PROFILE_SHARED,
}


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        return actual
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise ValueError(f"M6_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise ValueError(f"M6_SHA256_MISMATCH:{label}")
    return actual


def _required_text(mapping: dict[str, Any], name: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"M6_REQUIRED_TEXT_INVALID:{name}")
    return value.strip()


def run(
    m1_report_path: Path,
    p1_input_path: Path,
    *,
    expected_candidates: int | None = None,
    expected_m1_report_sha256: str | None = None,
    expected_p1_input_sha256: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, object]:
    report_sha256 = _assert_expected_sha256(
        m1_report_path, expected_m1_report_sha256, "M1_REPORT"
    )
    input_sha256 = _assert_expected_sha256(
        p1_input_path, expected_p1_input_sha256, "P1_INPUT"
    )
    report = load_json_object(m1_report_path)
    if report.get("write_mode") != "READ_ONLY" or report.get("external_write_count") != 0:
        raise ValueError("M6_M1_REPORT_WRITE_BOUNDARY_INVALID")

    p1_input = load_json_object(p1_input_path)
    master_raw = p1_input.get("master")
    if not isinstance(master_raw, dict):
        raise ValueError("M6_MASTER_INPUT_INVALID")
    contract = load_master_source_contract(repo_root)
    master = master_from_json(
        master_raw,
        expected_document_id=contract.document_id,
        expected_revision_id=contract.revision_id,
        expected_content_hash=contract.content_hash,
        require_paragraphs=True,
    )

    items = report.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("M6_M1_ITEMS_INVALID")
    if expected_candidates is not None:
        if expected_candidates <= 0:
            raise ValueError("M6_EXPECTED_CANDIDATES_INVALID")
        if len(items) != expected_candidates:
            raise ValueError(f"M6_CANDIDATE_COUNT_MISMATCH:{len(items)}!={expected_candidates}")

    assessments = []
    seen_opportunities: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("M6_M1_ITEM_INVALID")
        opportunity_id = _required_text(item, "opportunity_id")
        if opportunity_id in seen_opportunities:
            raise ValueError(f"M6_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        seen_opportunities.add(opportunity_id)
        if item.get("state") != "PLANNED":
            raise ValueError(f"M6_ITEM_NOT_PLANNED:{opportunity_id}")

        spec = spec_from_m1_report(item.get("spec"))
        if spec.opportunity_id != opportunity_id:
            raise ValueError(f"M6_SPEC_OPPORTUNITY_MISMATCH:{opportunity_id}")
        if spec.application_channel is not ApplicationChannel.HEADHUNTER:
            raise ValueError(f"M6_NON_HH_SPEC:{opportunity_id}")
        try:
            assert_spec_identity(spec)
        except SpecIdentityError as exc:
            raise ValueError(f"M6_SPEC_IDENTITY_FAILED:{opportunity_id}:{exc}") from exc
        verification = verify_spec(spec, master)
        if not verification.passed:
            raise ValueError(
                f"M6_SPEC_VERIFICATION_FAILED:{opportunity_id}:" + ",".join(verification.errors)
            )
        reported_signature = _required_text(item, "plan_signature")
        if reported_signature != plan_signature(spec):
            raise ValueError(f"M6_PLAN_SIGNATURE_MISMATCH:{opportunity_id}")

        assessments.append(assess_hh_native_field_contract(spec, master))

    assessments.sort(key=lambda item: item.opportunity_id)
    operations = [operation for item in assessments for operation in item.operations]
    operation_blockers = Counter(
        blocker.value for operation in operations for blocker in operation.blockers
    )
    candidate_blockers = Counter(blocker.value for item in assessments for blocker in item.blockers)
    ownership_counts = Counter(operation.ownership.value for operation in operations)

    baseline_sections = assessments[0].sections
    if any(item.sections != baseline_sections for item in assessments[1:]):
        raise ValueError("M6_BASELINE_SECTION_ASSESSMENT_DRIFT")
    section_blockers = Counter(
        blocker.value for section in baseline_sections for blocker in section.blockers
    )
    section_ownership_counts = Counter(section.ownership.value for section in baseline_sections)

    return {
        "schema_version": 1,
        "state": "PASS",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "candidate_count": len(assessments),
        "baseline_section_count": len(baseline_sections),
        "baseline_unresolved_section_count": section_blockers.get(
            HHNativeFieldBlocker.HH_FIELD_TARGET_UNRESOLVED.value, 0
        ),
        "baseline_field_key_unproven_section_count": section_blockers.get(
            HHNativeFieldBlocker.HH_FIELD_KEY_UNPROVEN.value, 0
        ),
        "baseline_section_ownership_counts": dict(sorted(section_ownership_counts.items())),
        "baseline_section_blocker_counts": dict(sorted(section_blockers.items())),
        "operation_count": len(operations),
        "shared_profile_operation_count": sum(
            operation.ownership in _SHARED_OWNERSHIP for operation in operations
        ),
        "unresolved_target_operation_count": operation_blockers.get(
            HHNativeFieldBlocker.HH_FIELD_TARGET_UNRESOLVED.value, 0
        ),
        "field_key_unproven_operation_count": operation_blockers.get(
            HHNativeFieldBlocker.HH_FIELD_KEY_UNPROVEN.value, 0
        ),
        "ownership_counts": dict(sorted(ownership_counts.items())),
        "operation_blocker_counts": dict(sorted(operation_blockers.items())),
        "candidate_blocker_counts": dict(sorted(candidate_blockers.items())),
        "items": [dataclass_to_dict(item) for item in assessments],
        "source_m1_report_sha256": report_sha256,
        "source_p1_input_sha256": input_sha256,
        "master_source_contract": dataclass_to_dict(contract),
    }


def _render_json(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Assess conceptual HH-native field ownership/isolation for accepted M1 specs "
            "without inferring write endpoints, field keys or content identity."
        )
    )
    parser.add_argument("m1_report", type=Path)
    parser.add_argument("p1_input", type=Path)
    parser.add_argument("--expected-candidates", type=int)
    parser.add_argument("--expected-m1-report-sha256")
    parser.add_argument("--expected-p1-input-sha256")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    try:
        result = run(
            args.m1_report,
            args.p1_input,
            expected_candidates=args.expected_candidates,
            expected_m1_report_sha256=args.expected_m1_report_sha256,
            expected_p1_input_sha256=args.expected_p1_input_sha256,
        )
        rendered = _render_json(result)
        if args.output:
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
                    "error": str(exc),
                }
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
