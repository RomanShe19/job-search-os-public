from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

from .coverage_safe_replan import M9_REPLAN_CONTRACT_REF
from .input_json import load_json_object, master_from_json
from .master_contract import load_master_source_contract
from .materialization_from_m1 import spec_from_m1_report
from .models import AdaptationSpec, OperationType
from .presentation_semantics import (
    M10_PRESENTATION_CONTRACT_REF,
    PresentationSemanticsError,
    assess_presentation_projection,
)
from .runtime_binding import assert_hh_runtime_package_binding
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
M8_DECISION_CONTRACT_REF = "coverage-review-decision-v1"
_NATIVE_BLOCKERS = (
    "HH_NATIVE_FIELD_MAPPING_UNRESOLVED",
    "HH_NATIVE_PRESENTATION_MAPPING_UNRESOLVED",
    "HH_NATIVE_SERIALIZATION_UNRESOLVED",
)


class PresentationSemanticsCliError(ValueError):
    """M10 cohort/source binding failed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_expected_sha256(path: Path, expected: str | None, label: str) -> str:
    actual = _file_sha256(path)
    if expected is None:
        return actual
    normalized = expected.strip().casefold()
    if _SHA256_HEX.fullmatch(normalized) is None:
        raise PresentationSemanticsCliError(f"M10_EXPECTED_SHA256_INVALID:{label}")
    if actual != normalized:
        raise PresentationSemanticsCliError(f"M10_SHA256_MISMATCH:{label}")
    return actual


def _required_text(mapping: Mapping[str, Any], name: str, *, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise PresentationSemanticsCliError(f"{code}:{name}")
    return value.strip()


def _required_int(mapping: Mapping[str, Any], name: str, *, code: str) -> int:
    value = mapping.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise PresentationSemanticsCliError(f"{code}:{name}")
    return value


def _validate_m8(
    report: Mapping[str, Any],
) -> dict[str, Mapping[str, Any]]:
    if report.get("schema_version") != 1 or report.get("state") != "PASS":
        raise PresentationSemanticsCliError("M10_M8_STATE_INVALID")
    if report.get("source_contract_ref") != M8_DECISION_CONTRACT_REF:
        raise PresentationSemanticsCliError("M10_M8_CONTRACT_INVALID")
    if report.get("write_mode") != "READ_ONLY":
        raise PresentationSemanticsCliError("M10_M8_WRITE_MODE_INVALID")
    if report.get("authorization_state") != "ZERO_WRITE_ONLY":
        raise PresentationSemanticsCliError("M10_M8_AUTHORIZATION_INVALID")
    if report.get("external_write_count") != 0:
        raise PresentationSemanticsCliError("M10_M8_EXTERNAL_WRITE_INVALID")
    if report.get("materialization_authority") is not False:
        raise PresentationSemanticsCliError("M10_M8_MATERIALIZATION_AUTHORITY_INVALID")
    if report.get("coverage_review_decision_authority") is not True:
        raise PresentationSemanticsCliError("M10_M8_DECISION_AUTHORITY_INVALID")
    if report.get("all_cases_decided") is not True:
        raise PresentationSemanticsCliError("M10_M8_ALL_CASES_DECIDED_INVALID")

    items = report.get("items")
    if not isinstance(items, list) or not items:
        raise PresentationSemanticsCliError("M10_M8_ITEMS_INVALID")
    output: dict[str, Mapping[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise PresentationSemanticsCliError("M10_M8_ITEM_INVALID")
        opportunity_id = _required_text(
            item,
            "opportunity_id",
            code="M10_M8_ITEM_IDENTITY_INVALID",
        )
        if opportunity_id in output:
            raise PresentationSemanticsCliError(
                f"M10_M8_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        decision = _required_text(item, "decision", code="M10_M8_DECISION_INVALID")
        approved = item.get("coverage_review_approved")
        if decision == "APPROVE_COVERAGE" and approved is not True:
            raise PresentationSemanticsCliError(
                f"M10_M8_APPROVAL_BINDING_INVALID:{opportunity_id}"
            )
        if decision in {"REJECT_PLAN", "REQUEST_REPLAN"} and approved is not False:
            raise PresentationSemanticsCliError(
                f"M10_M8_NONAPPROVAL_BINDING_INVALID:{opportunity_id}"
            )
        if decision not in {"APPROVE_COVERAGE", "REJECT_PLAN", "REQUEST_REPLAN"}:
            raise PresentationSemanticsCliError(
                f"M10_M8_DECISION_INVALID:{opportunity_id}"
            )
        output[opportunity_id] = item
    return output


def _validate_spec(spec: AdaptationSpec, master: Any) -> None:
    try:
        assert_spec_identity(spec)
    except SpecIdentityError as exc:
        raise PresentationSemanticsCliError(
            f"M10_SPEC_IDENTITY_FAILED:{spec.opportunity_id}:{exc}"
        ) from exc
    verification = verify_spec(spec, master)
    if not verification.passed:
        raise PresentationSemanticsCliError(
            f"M10_SPEC_VERIFICATION_FAILED:{spec.opportunity_id}:"
            + ",".join(verification.errors)
        )


def _m1_specs(report: Mapping[str, Any], master: Any) -> dict[str, AdaptationSpec]:
    if report.get("write_mode") != "READ_ONLY" or report.get("external_write_count") != 0:
        raise PresentationSemanticsCliError("M10_M1_WRITE_BOUNDARY_INVALID")
    items = report.get("items")
    if not isinstance(items, list) or not items:
        raise PresentationSemanticsCliError("M10_M1_ITEMS_INVALID")
    output: dict[str, AdaptationSpec] = {}
    for item in items:
        if not isinstance(item, dict):
            raise PresentationSemanticsCliError("M10_M1_ITEM_INVALID")
        opportunity_id = _required_text(
            item,
            "opportunity_id",
            code="M10_M1_ITEM_IDENTITY_INVALID",
        )
        if opportunity_id in output:
            raise PresentationSemanticsCliError(
                f"M10_M1_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        if item.get("state") != "PLANNED":
            raise PresentationSemanticsCliError(
                f"M10_M1_ITEM_NOT_PLANNED:{opportunity_id}"
            )
        spec = spec_from_m1_report(item.get("spec"))
        if spec.opportunity_id != opportunity_id:
            raise PresentationSemanticsCliError(
                f"M10_M1_SPEC_OPPORTUNITY_MISMATCH:{opportunity_id}"
            )
        _validate_spec(spec, master)
        reported_signature = _required_text(
            item,
            "plan_signature",
            code="M10_M1_PLAN_SIGNATURE_INVALID",
        )
        if reported_signature != plan_signature(spec):
            raise PresentationSemanticsCliError(
                f"M10_M1_PLAN_SIGNATURE_MISMATCH:{opportunity_id}"
            )
        output[opportunity_id] = spec
    return output


def _m9_replacements(
    safe_report: Mapping[str, Any],
    private_report: Mapping[str, Any],
    *,
    actual_private_sha256: str,
    master: Any,
) -> dict[str, AdaptationSpec]:
    if safe_report.get("schema_version") != 1 or safe_report.get("state") != "PASS":
        raise PresentationSemanticsCliError("M10_M9_SAFE_STATE_INVALID")
    if safe_report.get("source_contract_ref") != M9_REPLAN_CONTRACT_REF:
        raise PresentationSemanticsCliError("M10_M9_SAFE_CONTRACT_INVALID")
    if safe_report.get("write_mode") != "READ_ONLY":
        raise PresentationSemanticsCliError("M10_M9_SAFE_WRITE_MODE_INVALID")
    if safe_report.get("external_write_count") != 0:
        raise PresentationSemanticsCliError("M10_M9_SAFE_EXTERNAL_WRITE_INVALID")
    if safe_report.get("materialization_authority") is not False:
        raise PresentationSemanticsCliError("M10_M9_SAFE_MATERIALIZATION_INVALID")
    expected_private_sha = _required_text(
        safe_report,
        "private_replan_artifact_sha256",
        code="M10_M9_SAFE_IDENTITY_INVALID",
    )
    if expected_private_sha.casefold() != actual_private_sha256.casefold():
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_HASH_MISMATCH")

    if private_report.get("schema_version") != 1:
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_SCHEMA_INVALID")
    if private_report.get("source_contract_ref") != M9_REPLAN_CONTRACT_REF:
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_CONTRACT_INVALID")
    if private_report.get("classification") != "LOCAL_PRIVATE_REPLANNED_SPEC":
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_CLASSIFICATION_INVALID")
    if private_report.get("shareable") is not False:
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_SHAREABLE_INVALID")
    if private_report.get("write_mode") != "READ_ONLY":
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_WRITE_MODE_INVALID")
    if private_report.get("external_write_count") != 0:
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_EXTERNAL_WRITE_INVALID")
    if private_report.get("materialization_authority") is not False:
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_MATERIALIZATION_INVALID")

    safe_items = safe_report.get("items")
    private_items = private_report.get("items")
    if not isinstance(safe_items, list) or not isinstance(private_items, list):
        raise PresentationSemanticsCliError("M10_M9_ITEMS_INVALID")
    if len(safe_items) != len(private_items):
        raise PresentationSemanticsCliError("M10_M9_ITEM_COUNT_MISMATCH")
    if _required_int(
        safe_report,
        "replan_case_count",
        code="M10_M9_SAFE_COUNT_INVALID",
    ) != len(safe_items):
        raise PresentationSemanticsCliError("M10_M9_SAFE_COUNT_MISMATCH")

    private_by_opportunity: dict[str, Mapping[str, Any]] = {}
    for item in private_items:
        if not isinstance(item, dict):
            raise PresentationSemanticsCliError("M10_M9_PRIVATE_ITEM_INVALID")
        opportunity_id = _required_text(
            item,
            "opportunity_id",
            code="M10_M9_PRIVATE_ITEM_IDENTITY_INVALID",
        )
        if opportunity_id in private_by_opportunity:
            raise PresentationSemanticsCliError(
                f"M10_M9_PRIVATE_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        private_by_opportunity[opportunity_id] = item

    output: dict[str, AdaptationSpec] = {}
    for safe_item in safe_items:
        if not isinstance(safe_item, dict):
            raise PresentationSemanticsCliError("M10_M9_SAFE_ITEM_INVALID")
        opportunity_id = _required_text(
            safe_item,
            "opportunity_id",
            code="M10_M9_SAFE_ITEM_IDENTITY_INVALID",
        )
        private_item = private_by_opportunity.get(opportunity_id)
        if private_item is None:
            raise PresentationSemanticsCliError(
                f"M10_M9_PRIVATE_ITEM_MISSING:{opportunity_id}"
            )
        spec = spec_from_m1_report(private_item.get("replanned_spec"))
        _validate_spec(spec, master)
        if spec.spec_id != _required_text(
            safe_item,
            "replanned_spec_id",
            code="M10_M9_SAFE_ITEM_IDENTITY_INVALID",
        ):
            raise PresentationSemanticsCliError(
                f"M10_M9_REPLANNED_SPEC_ID_MISMATCH:{opportunity_id}"
            )
        if spec.spec_hash != _required_text(
            safe_item,
            "replanned_spec_hash",
            code="M10_M9_SAFE_ITEM_IDENTITY_INVALID",
        ):
            raise PresentationSemanticsCliError(
                f"M10_M9_REPLANNED_SPEC_HASH_MISMATCH:{opportunity_id}"
            )
        if plan_signature(spec) != _required_text(
            safe_item,
            "replanned_plan_signature",
            code="M10_M9_SAFE_ITEM_IDENTITY_INVALID",
        ):
            raise PresentationSemanticsCliError(
                f"M10_M9_REPLANNED_PLAN_SIGNATURE_MISMATCH:{opportunity_id}"
            )
        output[opportunity_id] = spec
    return output


def _coverage_approval_bound(
    spec: AdaptationSpec,
    m8_items: Mapping[str, Mapping[str, Any]],
) -> bool:
    coverage_sensitive = any(
        operation.type in {OperationType.SELECT, OperationType.OMIT}
        for operation in spec.operations
    )
    decision = m8_items.get(spec.opportunity_id)
    if not coverage_sensitive:
        if decision is not None and decision.get("decision") == "REJECT_PLAN":
            raise PresentationSemanticsCliError(
                f"M10_REJECTED_PLAN_PRESENT:{spec.opportunity_id}"
            )
        return False
    if decision is None or decision.get("decision") != "APPROVE_COVERAGE":
        raise PresentationSemanticsCliError(
            f"M10_EXACT_COVERAGE_APPROVAL_MISSING:{spec.opportunity_id}"
        )
    if decision.get("coverage_review_approved") is not True:
        raise PresentationSemanticsCliError(
            f"M10_EXACT_COVERAGE_APPROVAL_FALSE:{spec.opportunity_id}"
        )
    if _required_text(
        decision,
        "spec_id",
        code="M10_M8_ITEM_IDENTITY_INVALID",
    ) != spec.spec_id:
        raise PresentationSemanticsCliError(
            f"M10_COVERAGE_APPROVAL_SPEC_ID_MISMATCH:{spec.opportunity_id}"
        )
    if _required_text(
        decision,
        "spec_hash",
        code="M10_M8_ITEM_IDENTITY_INVALID",
    ) != spec.spec_hash:
        raise PresentationSemanticsCliError(
            f"M10_COVERAGE_APPROVAL_SPEC_HASH_MISMATCH:{spec.opportunity_id}"
        )
    if _required_text(
        decision,
        "plan_signature",
        code="M10_M8_ITEM_IDENTITY_INVALID",
    ) != plan_signature(spec):
        raise PresentationSemanticsCliError(
            f"M10_COVERAGE_APPROVAL_PLAN_SIGNATURE_MISMATCH:{spec.opportunity_id}"
        )
    return True


def run(
    m1_report_path: Path,
    p1_input_path: Path,
    m8_safe_report_path: Path,
    m9_safe_report_path: Path,
    m9_private_replan_path: Path,
    *,
    expected_m1_report_sha256: str | None = None,
    expected_p1_input_sha256: str | None = None,
    expected_m8_safe_report_sha256: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, object]:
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
    m9_safe_sha = _file_sha256(m9_safe_report_path)
    m9_private_sha = _file_sha256(m9_private_replan_path)

    p1_input = load_json_object(p1_input_path)
    master_raw = p1_input.get("master")
    if not isinstance(master_raw, dict):
        raise PresentationSemanticsCliError("M10_MASTER_INPUT_INVALID")
    contract = load_master_source_contract(repo_root)
    master = master_from_json(
        master_raw,
        expected_document_id=contract.document_id,
        expected_revision_id=contract.revision_id,
        expected_content_hash=contract.content_hash,
        require_paragraphs=True,
    )

    m1_report = load_json_object(m1_report_path)
    m8_report = load_json_object(m8_safe_report_path)
    m9_safe_report = load_json_object(m9_safe_report_path)
    m9_private_report = load_json_object(m9_private_replan_path)

    for name, actual in (
        ("source_m1_report_sha256", m1_sha),
        ("source_p1_input_sha256", p1_sha),
    ):
        if m8_report.get(name) != actual:
            raise PresentationSemanticsCliError(f"M10_M8_SOURCE_MISMATCH:{name}")
        if m9_safe_report.get(name) != actual:
            raise PresentationSemanticsCliError(f"M10_M9_SOURCE_MISMATCH:{name}")
        if m9_private_report.get(name) != actual:
            raise PresentationSemanticsCliError(f"M10_M9_PRIVATE_SOURCE_MISMATCH:{name}")
    if m9_safe_report.get("source_m8_safe_report_sha256") != m8_sha:
        raise PresentationSemanticsCliError("M10_M9_M8_SAFE_HASH_MISMATCH")
    if m9_private_report.get("source_m8_safe_report_sha256") != m8_sha:
        raise PresentationSemanticsCliError("M10_M9_PRIVATE_M8_SAFE_HASH_MISMATCH")

    m8_items = _validate_m8(m8_report)
    specs = _m1_specs(m1_report, master)
    replacements = _m9_replacements(
        m9_safe_report,
        m9_private_report,
        actual_private_sha256=m9_private_sha,
        master=master,
    )
    for opportunity_id, replacement in replacements.items():
        if opportunity_id not in specs:
            raise PresentationSemanticsCliError(
                f"M10_REPLACEMENT_UNKNOWN_OPPORTUNITY:{opportunity_id}"
            )
        specs[opportunity_id] = replacement

    safe_items: list[dict[str, object]] = []
    cohort_counts: Counter[str] = Counter()
    approval_bound_count = 0
    for opportunity_id in sorted(specs):
        spec = specs[opportunity_id]
        approval_bound = _coverage_approval_bound(spec, m8_items)
        if approval_bound:
            approval_bound_count += 1
        assessment = assess_presentation_projection(
            spec,
            master,
            coverage_approval_bound=approval_bound,
        )
        cohort_counts.update(assessment.operation_type_counts)
        safe_items.append(
            {
                "opportunity_id": opportunity_id,
                "spec_origin": "M9_REPLANNED" if opportunity_id in replacements else "M1_ACCEPTED",
                "effective_spec_id": assessment.spec_id,
                "effective_spec_hash": assessment.spec_hash,
                "effective_plan_signature": assessment.plan_signature,
                "source_projection_hash": assessment.projection_hash,
                "fact_count": assessment.fact_count,
                "selected_fact_count": assessment.selected_fact_count,
                "emphasized_fact_count": assessment.emphasized_fact_count,
                "reordered_fact_count": assessment.reordered_fact_count,
                "coverage_approval_bound": assessment.coverage_approval_bound,
                "operation_type_counts": assessment.operation_type_counts,
                "expected_content_hash": None,
                "native_content_identity_ready": False,
                "native_blockers": list(_NATIVE_BLOCKERS),
                "external_write_count": 0,
                "materialization_authority": False,
            }
        )

    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M10_PRESENTATION_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "source_m1_report_sha256": m1_sha,
        "source_p1_input_sha256": p1_sha,
        "source_m8_safe_report_sha256": m8_sha,
        "source_m9_safe_report_sha256": m9_safe_sha,
        "source_m9_private_replan_sha256": m9_private_sha,
        "master_document_id": contract.document_id,
        "master_revision_id": contract.revision_id,
        "master_content_hash": contract.content_hash,
        "effective_candidate_count": len(safe_items),
        "m9_replacement_count": len(replacements),
        "coverage_approval_bound_count": approval_bound_count,
        "source_projection_resolved_count": len(safe_items),
        "native_content_identity_ready_count": 0,
        "unresolved_expected_content_hash_count": len(safe_items),
        "operation_type_counts": dict(sorted(cohort_counts.items())),
        "items": safe_items,
    }


def _render_json(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Assess deterministic source-presentation semantics for the effective HH cohort."
    )
    parser.add_argument("m1_report", type=Path)
    parser.add_argument("p1_input", type=Path)
    parser.add_argument("m8_safe_report", type=Path)
    parser.add_argument("m9_safe_report", type=Path)
    parser.add_argument("m9_private_replan", type=Path)
    parser.add_argument("--expected-m1-report-sha256")
    parser.add_argument("--expected-p1-input-sha256")
    parser.add_argument("--expected-m8-safe-report-sha256")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        report = run(
            args.m1_report,
            args.p1_input,
            args.m8_safe_report,
            args.m9_safe_report,
            args.m9_private_replan,
            expected_m1_report_sha256=args.expected_m1_report_sha256,
            expected_p1_input_sha256=args.expected_p1_input_sha256,
            expected_m8_safe_report_sha256=args.expected_m8_safe_report_sha256,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(_render_json(report))
        sys.stdout.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "PASS",
                    "source_contract_ref": M10_PRESENTATION_CONTRACT_REF,
                    "effective_candidate_count": report["effective_candidate_count"],
                    "source_projection_resolved_count": report[
                        "source_projection_resolved_count"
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
    except (PresentationSemanticsError, PresentationSemanticsCliError, ValueError, OSError) as exc:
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
