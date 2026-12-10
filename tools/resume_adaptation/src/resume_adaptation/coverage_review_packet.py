from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Sequence

from .hh_verification_adapter import HHVerificationEvidence, hh_vacancy_id_from_url
from .materialization_from_m1 import spec_from_m1_report
from .models import ApplicationChannel, MasterSnapshot, OperationType
from .spec_identity import SpecIdentityError, assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

COVERAGE_REVIEW_PACKET_CONTRACT_REF = "coverage-review-packet-v1"
_COVERAGE_TYPES = {OperationType.SELECT, OperationType.OMIT}
_ALLOWED_DECISIONS = ("APPROVE_COVERAGE", "REJECT_PLAN", "REQUEST_REPLAN")


class CoverageReviewPacketError(ValueError):
    """An accepted M1 report cannot be converted to a safe review packet."""


@dataclass(frozen=True)
class CoverageReviewBuildResult:
    safe_report: dict[str, object]
    private_packet: dict[str, object]


def _required_text(mapping: dict[str, Any], name: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise CoverageReviewPacketError(f"M7_REQUIRED_TEXT_INVALID:{name}")
    return value.strip()


def _string_list(mapping: dict[str, Any], name: str) -> tuple[str, ...]:
    value = mapping.get(name)
    if not isinstance(value, list):
        raise CoverageReviewPacketError(f"M7_STRING_LIST_INVALID:{name}")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise CoverageReviewPacketError(f"M7_STRING_LIST_ITEM_INVALID:{name}")
        output.append(item.strip())
    return tuple(output)


def _reported_review_reasons(item: dict[str, Any]) -> tuple[str, ...]:
    verification = item.get("verification")
    if not isinstance(verification, dict):
        raise CoverageReviewPacketError("M7_REPORTED_VERIFICATION_INVALID")
    if verification.get("passed") is not True:
        raise CoverageReviewPacketError("M7_REPORTED_VERIFICATION_NOT_PASS")
    return _string_list(verification, "review_reasons")


def _material_gaps(item: dict[str, Any]) -> tuple[dict[str, str], ...]:
    raw = item.get("material_gaps")
    if not isinstance(raw, list):
        raise CoverageReviewPacketError("M7_MATERIAL_GAPS_INVALID")
    output: list[dict[str, str]] = []
    for gap in raw:
        if not isinstance(gap, dict):
            raise CoverageReviewPacketError("M7_MATERIAL_GAP_INVALID")
        output.append(
            {
                "requirement_ref": _required_text(gap, "requirement_ref"),
                "severity": _required_text(gap, "severity"),
                "description": _required_text(gap, "description"),
            }
        )
    return tuple(output)


def _coverage_reason_op_ids(review_reasons: Sequence[str]) -> tuple[str, ...]:
    suffix = ":CONTENT_COVERAGE_REVIEW"
    output = []
    for reason in review_reasons:
        if reason.endswith(suffix):
            op_id = reason[: -len(suffix)]
            if not op_id:
                raise CoverageReviewPacketError("M7_COVERAGE_REASON_OP_ID_EMPTY")
            output.append(op_id)
    if len(output) != len(set(output)):
        raise CoverageReviewPacketError("M7_COVERAGE_REASON_DUPLICATE")
    return tuple(output)


def _evidence_by_vacancy(
    evidence: Sequence[HHVerificationEvidence],
) -> dict[str, HHVerificationEvidence]:
    output: dict[str, HHVerificationEvidence] = {}
    for record in evidence:
        if record.vacancy_id in output:
            raise CoverageReviewPacketError("M7_EVIDENCE_DUPLICATE_VACANCY")
        output[record.vacancy_id] = record
    return output


def _assert_evidence_binding(
    *,
    opportunity_id: str,
    vacancy_id: str,
    spec,
    evidence: HHVerificationEvidence,
) -> None:
    if hh_vacancy_id_from_url(spec.vacancy_source_url) != vacancy_id:
        raise CoverageReviewPacketError(
            f"M7_SPEC_VACANCY_MISMATCH:{opportunity_id}:{vacancy_id}"
        )
    if evidence.exact_url != spec.vacancy_source_url:
        raise CoverageReviewPacketError(f"M7_EVIDENCE_URL_MISMATCH:{opportunity_id}")
    if evidence.evidence_digest != spec.vacancy_fingerprint:
        raise CoverageReviewPacketError(f"M7_EVIDENCE_DIGEST_MISMATCH:{opportunity_id}")
    if evidence.verified_at != spec.vacancy_evidence_checked_at:
        raise CoverageReviewPacketError(f"M7_EVIDENCE_TIMESTAMP_MISMATCH:{opportunity_id}")


def _operation_warning(operation_type: OperationType) -> str:
    if operation_type is OperationType.SELECT:
        return (
            "Non-targeted baseline facts are shown for coverage review only and are NOT "
            "presumed omitted by SELECT."
        )
    if operation_type is OperationType.OMIT:
        return (
            "Targeted facts are the explicit OMIT candidates. Non-targeted baseline facts are "
            "shown to verify that the omission would not create misleading coverage."
        )
    raise CoverageReviewPacketError("M7_COVERAGE_OPERATION_TYPE_INVALID")


def build_coverage_review_packet(
    report: dict[str, Any],
    *,
    master: MasterSnapshot,
    verification_evidence: Sequence[HHVerificationEvidence],
) -> CoverageReviewBuildResult:
    """Build a safe summary plus a local-private human coverage-review packet.

    The private packet may contain accepted master/vacancy prose. The safe report never does.
    Neither output records or infers a human approval decision.
    """
    if report.get("write_mode") != "READ_ONLY" or report.get("external_write_count") != 0:
        raise CoverageReviewPacketError("M7_SOURCE_REPORT_WRITE_BOUNDARY_INVALID")
    items = report.get("items")
    if not isinstance(items, list) or not items:
        raise CoverageReviewPacketError("M7_SOURCE_ITEMS_INVALID")

    by_vacancy = _evidence_by_vacancy(verification_evidence)
    seen_opportunities: set[str] = set()
    safe_items: list[dict[str, object]] = []
    private_items: list[dict[str, object]] = []
    triggering_type_counts: Counter[str] = Counter()

    for item in items:
        if not isinstance(item, dict):
            raise CoverageReviewPacketError("M7_SOURCE_ITEM_INVALID")
        opportunity_id = _required_text(item, "opportunity_id")
        if opportunity_id in seen_opportunities:
            raise CoverageReviewPacketError(f"M7_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        seen_opportunities.add(opportunity_id)
        if item.get("state") != "PLANNED":
            raise CoverageReviewPacketError(f"M7_ITEM_NOT_PLANNED:{opportunity_id}")

        spec = spec_from_m1_report(item.get("spec"))
        if spec.opportunity_id != opportunity_id:
            raise CoverageReviewPacketError(f"M7_SPEC_OPPORTUNITY_MISMATCH:{opportunity_id}")
        if spec.application_channel is not ApplicationChannel.HEADHUNTER:
            raise CoverageReviewPacketError(f"M7_NON_HH_SPEC:{opportunity_id}")
        try:
            assert_spec_identity(spec)
        except SpecIdentityError as exc:
            raise CoverageReviewPacketError(
                f"M7_SPEC_IDENTITY_FAILED:{opportunity_id}:{exc}"
            ) from exc
        verification = verify_spec(spec, master)
        if not verification.passed:
            raise CoverageReviewPacketError(
                f"M7_SPEC_VERIFICATION_FAILED:{opportunity_id}:"
                + ",".join(verification.errors)
            )
        reported_reasons = _reported_review_reasons(item)
        if tuple(verification.review_reasons) != reported_reasons:
            raise CoverageReviewPacketError(f"M7_REVIEW_REASON_DRIFT:{opportunity_id}")
        reported_signature = _required_text(item, "plan_signature")
        if reported_signature != plan_signature(spec):
            raise CoverageReviewPacketError(f"M7_PLAN_SIGNATURE_MISMATCH:{opportunity_id}")

        coverage_op_ids = _coverage_reason_op_ids(verification.review_reasons)
        coverage_operations = tuple(
            operation for operation in spec.operations if operation.type in _COVERAGE_TYPES
        )
        operation_ids = tuple(operation.op_id for operation in coverage_operations)
        if set(coverage_op_ids) != set(operation_ids):
            raise CoverageReviewPacketError(f"M7_COVERAGE_REASON_OPERATION_DRIFT:{opportunity_id}")
        if not coverage_operations:
            continue

        vacancy_id = _required_text(item, "vacancy_id")
        evidence = by_vacancy.get(vacancy_id)
        if evidence is None:
            raise CoverageReviewPacketError(
                f"M7_EVIDENCE_MISSING:{opportunity_id}:{vacancy_id}"
            )
        _assert_evidence_binding(
            opportunity_id=opportunity_id,
            vacancy_id=vacancy_id,
            spec=spec,
            evidence=evidence,
        )
        requirements = {entry.requirement_ref: entry for entry in evidence.requirements}
        if len(requirements) != len(evidence.requirements):
            raise CoverageReviewPacketError(f"M7_REQUIREMENT_REF_DUPLICATE:{opportunity_id}")

        safe_operations: list[dict[str, object]] = []
        private_operations: list[dict[str, object]] = []
        for operation in coverage_operations:
            triggering_type_counts[operation.type.value] += 1
            section_facts = tuple(
                fact for fact in master.facts.values() if fact.section_id == operation.section_id
            )
            if not section_facts:
                raise CoverageReviewPacketError(
                    f"M7_SECTION_FACTS_MISSING:{opportunity_id}:{operation.section_id}"
                )
            targeted = []
            for fact_ref in operation.fact_refs:
                fact = master.fact(fact_ref)
                if fact is None or fact.section_id != operation.section_id:
                    raise CoverageReviewPacketError(
                        f"M7_OPERATION_FACT_BINDING_INVALID:{opportunity_id}:{operation.op_id}"
                    )
                targeted.append(fact)
            targeted_ids = set(operation.fact_refs)
            non_targeted = tuple(
                fact for fact in section_facts if fact.fact_id not in targeted_ids
            )

            referenced_requirements = []
            for requirement_ref in operation.vacancy_requirement_refs:
                requirement = requirements.get(requirement_ref)
                if requirement is None:
                    raise CoverageReviewPacketError(
                        f"M7_REQUIREMENT_REF_MISSING:{opportunity_id}:{operation.op_id}"
                    )
                referenced_requirements.append(requirement)

            safe_operations.append(
                {
                    "op_id": operation.op_id,
                    "type": operation.type.value,
                    "section_id": operation.section_id,
                    "fact_refs": list(operation.fact_refs),
                    "vacancy_requirement_refs": list(operation.vacancy_requirement_refs),
                    "targeted_fact_count": len(targeted),
                    "section_fact_count": len(section_facts),
                    "non_targeted_baseline_fact_count": len(non_targeted),
                }
            )
            private_operations.append(
                {
                    "op_id": operation.op_id,
                    "type": operation.type.value,
                    "section_id": operation.section_id,
                    "rationale": operation.rationale,
                    "semantic_warning": _operation_warning(operation.type),
                    "targeted_facts": [
                        {
                            "fact_id": fact.fact_id,
                            "section_id": fact.section_id,
                            "text": fact.text,
                        }
                        for fact in targeted
                    ],
                    "non_targeted_baseline_facts": [
                        {
                            "fact_id": fact.fact_id,
                            "section_id": fact.section_id,
                            "text": fact.text,
                        }
                        for fact in non_targeted
                    ],
                    "vacancy_requirements": [
                        {
                            "requirement_ref": requirement.requirement_ref,
                            "requirement": requirement.requirement,
                            "assessment": requirement.assessment,
                        }
                        for requirement in referenced_requirements
                    ],
                }
            )

        gaps = _material_gaps(item)
        coverage_reasons = tuple(
            reason for reason in verification.review_reasons if reason.endswith(":CONTENT_COVERAGE_REVIEW")
        )
        safe_items.append(
            {
                "opportunity_id": opportunity_id,
                "vacancy_id": vacancy_id,
                "spec_id": spec.spec_id,
                "spec_hash": spec.spec_hash,
                "plan_signature": reported_signature,
                "review_state": "PENDING_HUMAN_REVIEW",
                "review_reasons": list(coverage_reasons),
                "triggering_operation_count": len(safe_operations),
                "material_gap_count": len(gaps),
                "material_or_unknown_gap_count": sum(
                    gap["severity"] in {"MATERIAL", "UNKNOWN"} for gap in gaps
                ),
                "external_write_count": 0,
                "materialization_authority": False,
                "human_approval_authority": False,
                "operations": safe_operations,
            }
        )
        private_items.append(
            {
                "opportunity_id": opportunity_id,
                "vacancy_id": vacancy_id,
                "company_name": evidence.company_name,
                "vacancy_title": evidence.title,
                "spec_id": spec.spec_id,
                "plan_signature": reported_signature,
                "review_state": "PENDING_HUMAN_REVIEW",
                "allowed_decisions": list(_ALLOWED_DECISIONS),
                "external_write_count": 0,
                "materialization_authority": False,
                "human_approval_authority": False,
                "operations": private_operations,
                "material_gaps": list(gaps),
                "checklist": [
                    "Confirm each targeted fact is relevant to the cited vacancy requirement.",
                    "Check whether applying the operation could hide material candidate evidence or create misleading coverage.",
                    "Identify any non-targeted baseline facts that must remain visible in a final artifact.",
                    "Choose APPROVE_COVERAGE, REJECT_PLAN, or REQUEST_REPLAN explicitly; silence is not approval.",
                    "Consider existing MATERIAL/UNKNOWN gaps before approving coverage.",
                ],
            }
        )

    safe_items.sort(key=lambda entry: str(entry["opportunity_id"]))
    private_items.sort(key=lambda entry: str(entry["opportunity_id"]))
    triggering_operation_count = sum(
        int(entry["triggering_operation_count"]) for entry in safe_items
    )

    safe_report: dict[str, object] = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": COVERAGE_REVIEW_PACKET_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "human_approval_authority": False,
        "review_case_count": len(safe_items),
        "triggering_operation_count": triggering_operation_count,
        "triggering_operation_type_counts": dict(sorted(triggering_type_counts.items())),
        "pending_review_case_count": len(safe_items),
        "items": safe_items,
    }
    private_packet: dict[str, object] = {
        "schema_version": 1,
        "source_contract_ref": COVERAGE_REVIEW_PACKET_CONTRACT_REF,
        "classification": "LOCAL_PRIVATE_HUMAN_REVIEW",
        "shareable": False,
        "contains_candidate_resume_content": True,
        "contains_vacancy_requirement_content": True,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "human_approval_authority": False,
        "review_case_count": len(private_items),
        "review_state": "PENDING_HUMAN_REVIEW",
        "items": private_items,
    }
    return CoverageReviewBuildResult(
        safe_report=safe_report,
        private_packet=private_packet,
    )


__all__ = [
    "COVERAGE_REVIEW_PACKET_CONTRACT_REF",
    "CoverageReviewBuildResult",
    "CoverageReviewPacketError",
    "build_coverage_review_packet",
]
