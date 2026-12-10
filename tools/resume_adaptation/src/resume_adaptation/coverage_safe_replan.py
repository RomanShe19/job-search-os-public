from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Mapping

from .hashing import stable_hash
from .models import (
    AdaptationOperation,
    AdaptationSpec,
    MasterSnapshot,
    OperationType,
    dataclass_to_dict,
)
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

M9_REPLAN_CONTRACT_REF = "coverage-safe-replan-v1"
M8_DECISION_CONTRACT_REF = "coverage-review-decision-v1"
M9_PLANNER_RUNTIME_VERSION = "resume-adaptation-m9-coverage-safe-replan-v1"


class CoverageSafeReplanError(ValueError):
    """An explicit REQUEST_REPLAN decision cannot be transformed safely."""


@dataclass(frozen=True)
class CoverageSafeReplanResult:
    original_spec: AdaptationSpec
    replanned_spec: AdaptationSpec
    original_plan_signature: str
    replanned_plan_signature: str
    transformed_operation_count: int
    original_operation_type_counts: dict[str, int]
    replanned_operation_type_counts: dict[str, int]


def _required_text(mapping: Mapping[str, Any], name: str, *, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise CoverageSafeReplanError(f"{code}:{name}")
    return value.strip()


def _semantic_spec_hash(
    original: AdaptationSpec,
    operations: tuple[AdaptationOperation, ...],
) -> str:
    return stable_hash(
        {
            "schema_version": original.schema_version,
            "opportunity_id": original.opportunity_id,
            "vacancy_fingerprint": original.vacancy_fingerprint,
            "master_doc_id": original.master_doc_id,
            "master_revision_id": original.master_revision_id,
            "master_content_hash": original.master_content_hash,
            "decision": original.decision.value,
            "operations": dataclass_to_dict(operations),
            "vacancy_protected_terms": list(original.vacancy_protected_terms),
            "planner_runtime_version": M9_PLANNER_RUNTIME_VERSION,
        }
    )


def _replanned_spec(
    original: AdaptationSpec,
    operations: tuple[AdaptationOperation, ...],
) -> AdaptationSpec:
    digest = _semantic_spec_hash(original, operations)
    return AdaptationSpec(
        schema_version=original.schema_version,
        spec_id=f"RAS-{original.opportunity_id}-{digest[:12]}",
        opportunity_id=original.opportunity_id,
        vacancy_fingerprint=original.vacancy_fingerprint,
        vacancy_source_url=original.vacancy_source_url,
        vacancy_evidence_checked_at=original.vacancy_evidence_checked_at,
        application_channel=original.application_channel,
        master_doc_id=original.master_doc_id,
        master_revision_id=original.master_revision_id,
        master_content_hash=original.master_content_hash,
        decision=original.decision,
        operations=operations,
        vacancy_protected_terms=original.vacancy_protected_terms,
        planner_runtime_version=M9_PLANNER_RUNTIME_VERSION,
        spec_hash=digest,
    )


def _coverage_safe_operations(
    operations: tuple[AdaptationOperation, ...],
) -> tuple[tuple[AdaptationOperation, ...], int]:
    output: list[AdaptationOperation] = []
    transformed = 0
    for operation in operations:
        if operation.type in {OperationType.SELECT, OperationType.OMIT}:
            transformed += 1
            output.append(
                AdaptationOperation(
                    op_id=operation.op_id,
                    type=OperationType.EMPHASIZE,
                    section_id=operation.section_id,
                    fact_refs=operation.fact_refs,
                    vacancy_requirement_refs=operation.vacancy_requirement_refs,
                    rationale=(
                        "Coverage-safe replan: emphasize the same verified facts without "
                        "filtering baseline section content."
                    ),
                    proposed_text=None,
                )
            )
            continue
        output.append(operation)
    if transformed == 0:
        raise CoverageSafeReplanError("M9_REPLAN_HAS_NO_COVERAGE_SENSITIVE_OPERATION")
    return tuple(output), transformed


def _type_counts(operations: tuple[AdaptationOperation, ...]) -> dict[str, int]:
    counts = Counter(operation.type.value for operation in operations)
    return dict(sorted(counts.items()))


def validate_m8_safe_report(report: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    if report.get("schema_version") != 1 or report.get("state") != "PASS":
        raise CoverageSafeReplanError("M9_M8_REPORT_STATE_INVALID")
    if report.get("source_contract_ref") != M8_DECISION_CONTRACT_REF:
        raise CoverageSafeReplanError("M9_M8_REPORT_CONTRACT_INVALID")
    if report.get("write_mode") != "READ_ONLY":
        raise CoverageSafeReplanError("M9_M8_WRITE_MODE_INVALID")
    if report.get("authorization_state") != "ZERO_WRITE_ONLY":
        raise CoverageSafeReplanError("M9_M8_AUTHORIZATION_STATE_INVALID")
    if report.get("external_write_count") != 0:
        raise CoverageSafeReplanError("M9_M8_EXTERNAL_WRITE_COUNT_INVALID")
    if report.get("materialization_authority") is not False:
        raise CoverageSafeReplanError("M9_M8_MATERIALIZATION_AUTHORITY_INVALID")
    if report.get("coverage_review_decision_authority") is not True:
        raise CoverageSafeReplanError("M9_M8_DECISION_AUTHORITY_INVALID")
    if report.get("all_cases_decided") is not True:
        raise CoverageSafeReplanError("M9_M8_ALL_CASES_DECIDED_INVALID")

    items = report.get("items")
    if not isinstance(items, list) or not items:
        raise CoverageSafeReplanError("M9_M8_ITEMS_INVALID")
    request_replans: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise CoverageSafeReplanError("M9_M8_ITEM_INVALID")
        opportunity_id = _required_text(
            item,
            "opportunity_id",
            code="M9_M8_ITEM_IDENTITY_INVALID",
        )
        if opportunity_id in seen:
            raise CoverageSafeReplanError(f"M9_M8_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        seen.add(opportunity_id)
        decision = _required_text(item, "decision", code="M9_M8_ITEM_DECISION_INVALID")
        approved = item.get("coverage_review_approved")
        if decision == "APPROVE_COVERAGE":
            if approved is not True:
                raise CoverageSafeReplanError(
                    f"M9_M8_APPROVAL_BINDING_INVALID:{opportunity_id}"
                )
        elif decision in {"REJECT_PLAN", "REQUEST_REPLAN"}:
            if approved is not False:
                raise CoverageSafeReplanError(
                    f"M9_M8_NONAPPROVAL_BINDING_INVALID:{opportunity_id}"
                )
        else:
            raise CoverageSafeReplanError(f"M9_M8_DECISION_INVALID:{opportunity_id}")
        if decision == "REQUEST_REPLAN":
            request_replans.append(item)

    declared_replans = report.get("request_replan_count")
    if isinstance(declared_replans, bool) or not isinstance(declared_replans, int):
        raise CoverageSafeReplanError("M9_M8_REPLAN_COUNT_INVALID")
    if declared_replans != len(request_replans):
        raise CoverageSafeReplanError("M9_M8_REPLAN_COUNT_MISMATCH")
    return tuple(request_replans)


def build_coverage_safe_replan(
    original_spec: AdaptationSpec,
    *,
    master: MasterSnapshot,
    m8_decision_item: Mapping[str, Any],
) -> CoverageSafeReplanResult:
    try:
        assert_spec_identity(original_spec)
    except SpecIdentityError as exc:
        raise CoverageSafeReplanError(
            f"M9_ORIGINAL_SPEC_IDENTITY_FAILED:{original_spec.opportunity_id}:{exc}"
        ) from exc
    original_verification = verify_spec(original_spec, master)
    if not original_verification.passed:
        raise CoverageSafeReplanError(
            f"M9_ORIGINAL_SPEC_VERIFICATION_FAILED:{original_spec.opportunity_id}:"
            + ",".join(original_verification.errors)
        )

    opportunity_id = _required_text(
        m8_decision_item,
        "opportunity_id",
        code="M9_M8_ITEM_IDENTITY_INVALID",
    )
    if opportunity_id != original_spec.opportunity_id:
        raise CoverageSafeReplanError("M9_DECISION_SPEC_OPPORTUNITY_MISMATCH")
    if m8_decision_item.get("decision") != "REQUEST_REPLAN":
        raise CoverageSafeReplanError("M9_DECISION_NOT_REQUEST_REPLAN")
    if m8_decision_item.get("coverage_review_approved") is not False:
        raise CoverageSafeReplanError("M9_REPLAN_DECISION_CANNOT_BE_APPROVED")
    if _required_text(
        m8_decision_item,
        "spec_id",
        code="M9_M8_ITEM_IDENTITY_INVALID",
    ) != original_spec.spec_id:
        raise CoverageSafeReplanError("M9_DECISION_SPEC_ID_MISMATCH")
    if _required_text(
        m8_decision_item,
        "spec_hash",
        code="M9_M8_ITEM_IDENTITY_INVALID",
    ) != original_spec.spec_hash:
        raise CoverageSafeReplanError("M9_DECISION_SPEC_HASH_MISMATCH")

    original_signature = plan_signature(original_spec)
    if _required_text(
        m8_decision_item,
        "plan_signature",
        code="M9_M8_ITEM_IDENTITY_INVALID",
    ) != original_signature:
        raise CoverageSafeReplanError("M9_DECISION_PLAN_SIGNATURE_MISMATCH")

    operations, transformed = _coverage_safe_operations(original_spec.operations)
    replanned = _replanned_spec(original_spec, operations)
    try:
        assert_spec_identity(replanned)
    except SpecIdentityError as exc:
        raise CoverageSafeReplanError(
            f"M9_REPLANNED_SPEC_IDENTITY_FAILED:{original_spec.opportunity_id}:{exc}"
        ) from exc
    verification = verify_spec(replanned, master)
    if not verification.passed:
        raise CoverageSafeReplanError(
            f"M9_REPLANNED_SPEC_VERIFICATION_FAILED:{original_spec.opportunity_id}:"
            + ",".join(verification.errors)
        )
    if any("CONTENT_COVERAGE_REVIEW" in reason for reason in verification.review_reasons):
        raise CoverageSafeReplanError("M9_REPLANNED_SPEC_STILL_REQUIRES_COVERAGE_REVIEW")
    if any(operation.type in {OperationType.SELECT, OperationType.OMIT} for operation in replanned.operations):
        raise CoverageSafeReplanError("M9_REPLANNED_SPEC_COVERAGE_OPERATION_REMAINS")
    if replanned.spec_hash == original_spec.spec_hash:
        raise CoverageSafeReplanError("M9_REPLANNED_SPEC_IDENTITY_DID_NOT_CHANGE")

    replanned_signature = plan_signature(replanned)
    if replanned_signature == original_signature:
        raise CoverageSafeReplanError("M9_REPLANNED_PLAN_SIGNATURE_DID_NOT_CHANGE")

    return CoverageSafeReplanResult(
        original_spec=original_spec,
        replanned_spec=replanned,
        original_plan_signature=original_signature,
        replanned_plan_signature=replanned_signature,
        transformed_operation_count=transformed,
        original_operation_type_counts=_type_counts(original_spec.operations),
        replanned_operation_type_counts=_type_counts(replanned.operations),
    )


__all__ = [
    "M9_PLANNER_RUNTIME_VERSION",
    "M9_REPLAN_CONTRACT_REF",
    "CoverageSafeReplanError",
    "CoverageSafeReplanResult",
    "build_coverage_safe_replan",
    "validate_m8_safe_report",
]
