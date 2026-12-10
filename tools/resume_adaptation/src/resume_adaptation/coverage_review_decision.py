from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

M8_COVERAGE_DECISION_CONTRACT_REF = "coverage-review-decision-v1"
M7_COVERAGE_PACKET_CONTRACT_REF = "coverage-review-packet-v1"


class CoverageReviewDecision(StrEnum):
    APPROVE_COVERAGE = "APPROVE_COVERAGE"
    REJECT_PLAN = "REJECT_PLAN"
    REQUEST_REPLAN = "REQUEST_REPLAN"


class CoverageReviewDecisionError(ValueError):
    """M7 review artifacts or explicit M8 decisions are not safely bindable."""


@dataclass(frozen=True)
class CoverageDecisionInput:
    opportunity_id: str
    decision: CoverageReviewDecision
    decided_at: str


@dataclass(frozen=True)
class CoverageDecisionBuildResult:
    safe_report: dict[str, object]
    private_record: dict[str, object]


def _required_text(mapping: Mapping[str, Any], name: str, *, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise CoverageReviewDecisionError(f"{code}:{name}")
    return value.strip()


def _required_int(mapping: Mapping[str, Any], name: str, *, code: str) -> int:
    value = mapping.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CoverageReviewDecisionError(f"{code}:{name}")
    return value


def _safe_items_by_opportunity(safe_report: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    items = safe_report.get("items")
    if not isinstance(items, list) or not items:
        raise CoverageReviewDecisionError("M8_M7_SAFE_ITEMS_INVALID")
    output: dict[str, Mapping[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise CoverageReviewDecisionError("M8_M7_SAFE_ITEM_INVALID")
        opportunity_id = _required_text(
            item, "opportunity_id", code="M8_M7_SAFE_REQUIRED_TEXT_INVALID"
        )
        if opportunity_id in output:
            raise CoverageReviewDecisionError(
                f"M8_M7_SAFE_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        if item.get("review_state") != "PENDING_HUMAN_REVIEW":
            raise CoverageReviewDecisionError(
                f"M8_M7_SAFE_CASE_NOT_PENDING:{opportunity_id}"
            )
        output[opportunity_id] = item
    return output


def _private_items_by_opportunity(
    private_packet: Mapping[str, Any],
) -> dict[str, Mapping[str, Any]]:
    items = private_packet.get("items")
    if not isinstance(items, list) or not items:
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_ITEMS_INVALID")
    output: dict[str, Mapping[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise CoverageReviewDecisionError("M8_M7_PRIVATE_ITEM_INVALID")
        opportunity_id = _required_text(
            item, "opportunity_id", code="M8_M7_PRIVATE_REQUIRED_TEXT_INVALID"
        )
        if opportunity_id in output:
            raise CoverageReviewDecisionError(
                f"M8_M7_PRIVATE_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        if item.get("review_state") != "PENDING_HUMAN_REVIEW":
            raise CoverageReviewDecisionError(
                f"M8_M7_PRIVATE_CASE_NOT_PENDING:{opportunity_id}"
            )
        output[opportunity_id] = item
    return output


def validate_m7_review_artifacts(
    safe_report: Mapping[str, Any],
    private_packet: Mapping[str, Any],
    *,
    actual_private_packet_sha256: str,
) -> tuple[str, ...]:
    """Validate the exact M7 safe/private binding before any human decision is read."""
    if safe_report.get("schema_version") != 1 or safe_report.get("state") != "PASS":
        raise CoverageReviewDecisionError("M8_M7_SAFE_REPORT_STATE_INVALID")
    if safe_report.get("source_contract_ref") != M7_COVERAGE_PACKET_CONTRACT_REF:
        raise CoverageReviewDecisionError("M8_M7_SAFE_CONTRACT_INVALID")
    if safe_report.get("write_mode") != "READ_ONLY":
        raise CoverageReviewDecisionError("M8_M7_SAFE_WRITE_MODE_INVALID")
    if safe_report.get("authorization_state") != "ZERO_WRITE_ONLY":
        raise CoverageReviewDecisionError("M8_M7_SAFE_AUTHORIZATION_STATE_INVALID")
    if safe_report.get("external_write_count") != 0:
        raise CoverageReviewDecisionError("M8_M7_SAFE_EXTERNAL_WRITE_COUNT_INVALID")
    if safe_report.get("materialization_authority") is not False:
        raise CoverageReviewDecisionError("M8_M7_SAFE_MATERIALIZATION_AUTHORITY_INVALID")
    if safe_report.get("human_approval_authority") is not False:
        raise CoverageReviewDecisionError("M8_M7_SAFE_HUMAN_AUTHORITY_INVALID")

    if private_packet.get("schema_version") != 1:
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_SCHEMA_INVALID")
    if private_packet.get("source_contract_ref") != M7_COVERAGE_PACKET_CONTRACT_REF:
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_CONTRACT_INVALID")
    if private_packet.get("classification") != "LOCAL_PRIVATE_HUMAN_REVIEW":
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_CLASSIFICATION_INVALID")
    if private_packet.get("shareable") is not False:
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_SHAREABLE_INVALID")
    if private_packet.get("write_mode") != "READ_ONLY":
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_WRITE_MODE_INVALID")
    if private_packet.get("external_write_count") != 0:
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_EXTERNAL_WRITE_COUNT_INVALID")
    if private_packet.get("materialization_authority") is not False:
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_MATERIALIZATION_AUTHORITY_INVALID")
    if private_packet.get("human_approval_authority") is not False:
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_HUMAN_AUTHORITY_INVALID")
    if private_packet.get("review_state") != "PENDING_HUMAN_REVIEW":
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_REVIEW_STATE_INVALID")

    expected_private_sha = _required_text(
        safe_report,
        "private_packet_sha256",
        code="M8_M7_SAFE_REQUIRED_TEXT_INVALID",
    )
    normalized_actual = actual_private_packet_sha256.strip().casefold()
    if expected_private_sha.casefold() != normalized_actual:
        raise CoverageReviewDecisionError("M8_M7_PRIVATE_PACKET_HASH_MISMATCH")

    safe_items = _safe_items_by_opportunity(safe_report)
    private_items = _private_items_by_opportunity(private_packet)
    if set(safe_items) != set(private_items):
        raise CoverageReviewDecisionError("M8_M7_CASE_SET_MISMATCH")

    safe_case_count = _required_int(
        safe_report, "review_case_count", code="M8_M7_SAFE_REQUIRED_INT_INVALID"
    )
    private_case_count = _required_int(
        private_packet, "review_case_count", code="M8_M7_PRIVATE_REQUIRED_INT_INVALID"
    )
    if safe_case_count != len(safe_items) or private_case_count != len(private_items):
        raise CoverageReviewDecisionError("M8_M7_CASE_COUNT_MISMATCH")
    if _required_int(
        safe_report,
        "pending_review_case_count",
        code="M8_M7_SAFE_REQUIRED_INT_INVALID",
    ) != safe_case_count:
        raise CoverageReviewDecisionError("M8_M7_PENDING_CASE_COUNT_MISMATCH")

    for identity_name in (
        "source_m1_report_sha256",
        "source_p1_input_sha256",
        "master_document_id",
        "master_revision_id",
        "master_content_hash",
    ):
        safe_value = _required_text(
            safe_report, identity_name, code="M8_M7_SAFE_REQUIRED_TEXT_INVALID"
        )
        private_value = _required_text(
            private_packet, identity_name, code="M8_M7_PRIVATE_REQUIRED_TEXT_INVALID"
        )
        if safe_value != private_value:
            raise CoverageReviewDecisionError(f"M8_M7_SOURCE_IDENTITY_MISMATCH:{identity_name}")

    for opportunity_id, safe_item in safe_items.items():
        private_item = private_items[opportunity_id]
        for name in ("vacancy_id", "spec_id", "plan_signature"):
            safe_value = _required_text(
                safe_item, name, code="M8_M7_SAFE_ITEM_IDENTITY_INVALID"
            )
            private_value = _required_text(
                private_item, name, code="M8_M7_PRIVATE_ITEM_IDENTITY_INVALID"
            )
            if safe_value != private_value:
                raise CoverageReviewDecisionError(
                    f"M8_M7_CASE_IDENTITY_MISMATCH:{opportunity_id}:{name}"
                )

    return tuple(sorted(safe_items))


def build_coverage_decision_artifacts(
    safe_report: Mapping[str, Any],
    private_packet: Mapping[str, Any],
    *,
    actual_private_packet_sha256: str,
    decisions: tuple[CoverageDecisionInput, ...],
    source_m7_safe_report_sha256: str,
) -> CoverageDecisionBuildResult:
    opportunity_ids = validate_m7_review_artifacts(
        safe_report,
        private_packet,
        actual_private_packet_sha256=actual_private_packet_sha256,
    )
    if len(decisions) != len(opportunity_ids):
        raise CoverageReviewDecisionError("M8_DECISION_COUNT_MISMATCH")
    by_opportunity: dict[str, CoverageDecisionInput] = {}
    for decision in decisions:
        if decision.opportunity_id in by_opportunity:
            raise CoverageReviewDecisionError(
                f"M8_DUPLICATE_DECISION:{decision.opportunity_id}"
            )
        if decision.opportunity_id not in opportunity_ids:
            raise CoverageReviewDecisionError(
                f"M8_UNKNOWN_DECISION_OPPORTUNITY:{decision.opportunity_id}"
            )
        if not decision.decided_at.strip():
            raise CoverageReviewDecisionError(
                f"M8_DECIDED_AT_EMPTY:{decision.opportunity_id}"
            )
        by_opportunity[decision.opportunity_id] = decision
    if set(by_opportunity) != set(opportunity_ids):
        raise CoverageReviewDecisionError("M8_DECISION_SET_INCOMPLETE")

    safe_items = _safe_items_by_opportunity(safe_report)
    private_items = _private_items_by_opportunity(private_packet)
    safe_decisions: list[dict[str, object]] = []
    private_decisions: list[dict[str, object]] = []
    approved = rejected = replans = 0

    for opportunity_id in opportunity_ids:
        decision_input = by_opportunity[opportunity_id]
        safe_item = safe_items[opportunity_id]
        private_item = private_items[opportunity_id]
        decision = decision_input.decision
        gate_clear = decision is CoverageReviewDecision.APPROVE_COVERAGE
        if decision is CoverageReviewDecision.APPROVE_COVERAGE:
            approved += 1
        elif decision is CoverageReviewDecision.REJECT_PLAN:
            rejected += 1
        else:
            replans += 1

        common = {
            "opportunity_id": opportunity_id,
            "vacancy_id": _required_text(
                safe_item, "vacancy_id", code="M8_M7_SAFE_ITEM_IDENTITY_INVALID"
            ),
            "spec_id": _required_text(
                safe_item, "spec_id", code="M8_M7_SAFE_ITEM_IDENTITY_INVALID"
            ),
            "spec_hash": _required_text(
                safe_item, "spec_hash", code="M8_M7_SAFE_ITEM_IDENTITY_INVALID"
            ),
            "plan_signature": _required_text(
                safe_item, "plan_signature", code="M8_M7_SAFE_ITEM_IDENTITY_INVALID"
            ),
            "decision": decision.value,
            "decided_at": decision_input.decided_at,
            "coverage_review_approved": gate_clear,
        }
        safe_decisions.append(dict(common))
        private_decisions.append(
            {
                **common,
                "company_name": _required_text(
                    private_item,
                    "company_name",
                    code="M8_M7_PRIVATE_ITEM_REQUIRED_TEXT_INVALID",
                ),
                "vacancy_title": _required_text(
                    private_item,
                    "vacancy_title",
                    code="M8_M7_PRIVATE_ITEM_REQUIRED_TEXT_INVALID",
                ),
            }
        )

    base_identity = {
        "source_m7_safe_report_sha256": source_m7_safe_report_sha256,
        "source_m7_private_packet_sha256": actual_private_packet_sha256,
        "source_m1_report_sha256": _required_text(
            safe_report, "source_m1_report_sha256", code="M8_M7_SAFE_REQUIRED_TEXT_INVALID"
        ),
        "source_p1_input_sha256": _required_text(
            safe_report, "source_p1_input_sha256", code="M8_M7_SAFE_REQUIRED_TEXT_INVALID"
        ),
        "master_document_id": _required_text(
            safe_report, "master_document_id", code="M8_M7_SAFE_REQUIRED_TEXT_INVALID"
        ),
        "master_revision_id": _required_text(
            safe_report, "master_revision_id", code="M8_M7_SAFE_REQUIRED_TEXT_INVALID"
        ),
        "master_content_hash": _required_text(
            safe_report, "master_content_hash", code="M8_M7_SAFE_REQUIRED_TEXT_INVALID"
        ),
    }
    counts = {
        "decision_count": len(safe_decisions),
        "approved_coverage_count": approved,
        "rejected_plan_count": rejected,
        "request_replan_count": replans,
        "coverage_gate_clear_count": approved,
    }
    safe_output: dict[str, object] = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M8_COVERAGE_DECISION_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "coverage_review_decision_authority": True,
        "all_cases_decided": True,
        **base_identity,
        **counts,
        "items": safe_decisions,
    }
    private_output: dict[str, object] = {
        "schema_version": 1,
        "source_contract_ref": M8_COVERAGE_DECISION_CONTRACT_REF,
        "classification": "LOCAL_PRIVATE_HUMAN_DECISION",
        "shareable": False,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "coverage_review_decision_authority": True,
        "all_cases_decided": True,
        **base_identity,
        **counts,
        "items": private_decisions,
    }
    return CoverageDecisionBuildResult(
        safe_report=safe_output,
        private_record=private_output,
    )


__all__ = [
    "M8_COVERAGE_DECISION_CONTRACT_REF",
    "CoverageDecisionBuildResult",
    "CoverageDecisionInput",
    "CoverageReviewDecision",
    "CoverageReviewDecisionError",
    "build_coverage_decision_artifacts",
    "validate_m7_review_artifacts",
]
