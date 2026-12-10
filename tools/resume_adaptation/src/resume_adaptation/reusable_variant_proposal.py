from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from .hashing import stable_hash

M12_VARIANT_PROPOSAL_CONTRACT_REF = "effective-reusable-variant-proposal-v1"
M11_READINESS_CONTRACT_REF = "effective-materialization-readiness-v1"

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_GAP_SEVERITIES = frozenset({"MINOR", "MATERIAL", "UNKNOWN"})
_CLEAR_COVERAGE_STATES = frozenset({"SATISFIED", "NOT_REQUIRED"})


class ReusableVariantProposalError(ValueError):
    """Effective reuse grouping could not be proven safely."""


@dataclass(frozen=True)
class ReusableVariantGroup:
    group_id: str
    effective_plan_signature: str
    opportunity_ids: tuple[str, ...]
    member_count: int
    repeated_transform: bool
    material_or_unknown_gap_member_count: int
    coverage_gate_clear_count: int
    eligible_for_human_variant_review: bool
    blockers: tuple[str, ...]
    proposal_id: str | None
    requires_human_approval: bool
    reusable_variant_approved: bool = False
    approved_variant_ref: None = None
    external_write_count: int = 0
    materialization_authority: bool = False


def _required_text(mapping: Mapping[str, Any], name: str, *, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ReusableVariantProposalError(f"{code}:{name}")
    return value.strip()


def _required_int(mapping: Mapping[str, Any], name: str, *, code: str) -> int:
    value = mapping.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReusableVariantProposalError(f"{code}:{name}")
    return value


def _validate_m11_header(report: Mapping[str, Any]) -> None:
    if report.get("schema_version") != 1 or report.get("state") != "PASS":
        raise ReusableVariantProposalError("M12_M11_STATE_INVALID")
    if report.get("source_contract_ref") != M11_READINESS_CONTRACT_REF:
        raise ReusableVariantProposalError("M12_M11_CONTRACT_INVALID")
    if report.get("write_mode") != "READ_ONLY":
        raise ReusableVariantProposalError("M12_M11_WRITE_MODE_INVALID")
    if report.get("authorization_state") != "ZERO_WRITE_ONLY":
        raise ReusableVariantProposalError("M12_M11_AUTHORIZATION_INVALID")
    if report.get("external_write_count") != 0:
        raise ReusableVariantProposalError("M12_M11_EXTERNAL_WRITE_INVALID")
    if report.get("materialization_authority") is not False:
        raise ReusableVariantProposalError("M12_M11_MATERIALIZATION_AUTHORITY_INVALID")


def _validate_m1_header(report: Mapping[str, Any]) -> None:
    if report.get("schema_version") != 1:
        raise ReusableVariantProposalError("M12_M1_SCHEMA_INVALID")
    if report.get("write_mode") != "READ_ONLY":
        raise ReusableVariantProposalError("M12_M1_WRITE_MODE_INVALID")
    if report.get("external_write_count") != 0:
        raise ReusableVariantProposalError("M12_M1_EXTERNAL_WRITE_INVALID")


def _m1_items(report: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    raw_items = report.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ReusableVariantProposalError("M12_M1_ITEMS_INVALID")
    declared = _required_int(report, "candidate_count", code="M12_M1_COUNT_INVALID")
    if declared != len(raw_items):
        raise ReusableVariantProposalError("M12_M1_COUNT_MISMATCH")

    output: dict[str, Mapping[str, Any]] = {}
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ReusableVariantProposalError("M12_M1_ITEM_INVALID")
        opportunity_id = _required_text(
            raw,
            "opportunity_id",
            code="M12_M1_ITEM_IDENTITY_INVALID",
        )
        if opportunity_id in output:
            raise ReusableVariantProposalError(
                f"M12_M1_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        if raw.get("state") != "PLANNED":
            raise ReusableVariantProposalError(
                f"M12_M1_ITEM_NOT_PLANNED:{opportunity_id}"
            )
        if raw.get("runtime_decision") != "LIGHT_ADAPTATION":
            raise ReusableVariantProposalError(
                f"M12_M1_NON_LIGHT_MEMBER:{opportunity_id}"
            )
        signature = _required_text(
            raw,
            "plan_signature",
            code="M12_M1_PLAN_SIGNATURE_INVALID",
        ).casefold()
        if _SHA256_HEX.fullmatch(signature) is None:
            raise ReusableVariantProposalError(
                f"M12_M1_PLAN_SIGNATURE_INVALID:{opportunity_id}"
            )
        gaps = raw.get("material_gaps")
        if not isinstance(gaps, list):
            raise ReusableVariantProposalError(
                f"M12_M1_GAPS_INVALID:{opportunity_id}"
            )
        for gap in gaps:
            if not isinstance(gap, dict):
                raise ReusableVariantProposalError(
                    f"M12_M1_GAP_INVALID:{opportunity_id}"
                )
            severity = _required_text(
                gap,
                "severity",
                code="M12_M1_GAP_SEVERITY_INVALID",
            ).upper()
            if severity not in _ALLOWED_GAP_SEVERITIES:
                raise ReusableVariantProposalError(
                    f"M12_M1_GAP_SEVERITY_UNSUPPORTED:{opportunity_id}:{severity}"
                )
        output[opportunity_id] = raw
    return output


def _has_material_or_unknown_gap(item: Mapping[str, Any]) -> bool:
    gaps = item.get("material_gaps")
    assert isinstance(gaps, list)
    return any(
        isinstance(gap, dict)
        and isinstance(gap.get("severity"), str)
        and gap["severity"].strip().upper() in {"MATERIAL", "UNKNOWN"}
        for gap in gaps
    )


def _group_id(signature: str, master_revision_id: str, master_content_hash: str) -> str:
    digest = stable_hash(
        {
            "schema_version": 1,
            "kind": "EFFECTIVE_REUSE_GROUP",
            "master_revision_id": master_revision_id,
            "master_content_hash": master_content_hash,
            "effective_plan_signature": signature,
        }
    )
    return f"RVG-{digest[:16]}"


def _proposal_id(signature: str, master_revision_id: str, master_content_hash: str) -> str:
    digest = stable_hash(
        {
            "schema_version": 1,
            "contract_ref": M12_VARIANT_PROPOSAL_CONTRACT_REF,
            "kind": "REUSABLE_VARIANT_PROPOSAL",
            "master_revision_id": master_revision_id,
            "master_content_hash": master_content_hash,
            "effective_plan_signature": signature,
        }
    )
    return f"RVP-{digest[:16]}"


def build_reusable_variant_groups(
    m11_report: Mapping[str, Any],
    m1_report: Mapping[str, Any],
) -> tuple[ReusableVariantGroup, ...]:
    """Group exact effective transformations without granting reusable-variant authority."""
    _validate_m11_header(m11_report)
    _validate_m1_header(m1_report)
    m1_by_opportunity = _m1_items(m1_report)

    raw_items = m11_report.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ReusableVariantProposalError("M12_M11_ITEMS_INVALID")
    declared = _required_int(
        m11_report,
        "effective_candidate_count",
        code="M12_M11_COUNT_INVALID",
    )
    if declared != len(raw_items):
        raise ReusableVariantProposalError("M12_M11_COUNT_MISMATCH")
    if len(m1_by_opportunity) != len(raw_items):
        raise ReusableVariantProposalError("M12_M1_M11_COHORT_COUNT_MISMATCH")

    master_revision_id = _required_text(
        m11_report,
        "master_revision_id",
        code="M12_MASTER_IDENTITY_INVALID",
    )
    master_content_hash = _required_text(
        m11_report,
        "master_content_hash",
        code="M12_MASTER_IDENTITY_INVALID",
    )

    grouped: dict[str, list[tuple[str, bool, bool]]] = {}
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ReusableVariantProposalError("M12_M11_ITEM_INVALID")
        opportunity_id = _required_text(
            raw,
            "opportunity_id",
            code="M12_M11_ITEM_IDENTITY_INVALID",
        )
        if opportunity_id in seen:
            raise ReusableVariantProposalError(
                f"M12_M11_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        seen.add(opportunity_id)
        m1_item = m1_by_opportunity.get(opportunity_id)
        if m1_item is None:
            raise ReusableVariantProposalError(
                f"M12_M1_MEMBER_MISSING:{opportunity_id}"
            )

        if raw.get("semantic_identity_state") != "PROVEN_BY_ACCEPTED_M10":
            raise ReusableVariantProposalError(
                f"M12_SEMANTIC_IDENTITY_NOT_PROVEN:{opportunity_id}"
            )
        if raw.get("source_projection_state") != "PROVEN_BY_ACCEPTED_M10":
            raise ReusableVariantProposalError(
                f"M12_SOURCE_PROJECTION_NOT_PROVEN:{opportunity_id}"
            )
        if raw.get("reusable_variant_state") != "NOT_APPROVED":
            raise ReusableVariantProposalError(
                f"M12_PREEXISTING_VARIANT_STATE_INVALID:{opportunity_id}"
            )
        if raw.get("external_write_count") != 0 or raw.get("materialization_authority") is not False:
            raise ReusableVariantProposalError(
                f"M12_M11_ITEM_AUTHORITY_INVALID:{opportunity_id}"
            )

        coverage_state = _required_text(
            raw,
            "coverage_gate_state",
            code="M12_COVERAGE_STATE_INVALID",
        )
        coverage_clear = coverage_state in _CLEAR_COVERAGE_STATES
        signature = _required_text(
            raw,
            "effective_plan_signature",
            code="M12_EFFECTIVE_SIGNATURE_INVALID",
        ).casefold()
        if _SHA256_HEX.fullmatch(signature) is None:
            raise ReusableVariantProposalError(
                f"M12_EFFECTIVE_SIGNATURE_INVALID:{opportunity_id}"
            )

        m1_signature = _required_text(
            m1_item,
            "plan_signature",
            code="M12_M1_PLAN_SIGNATURE_INVALID",
        ).casefold()
        origin = _required_text(raw, "spec_origin", code="M12_SPEC_ORIGIN_INVALID")
        if origin == "M1_ACCEPTED":
            if signature != m1_signature:
                raise ReusableVariantProposalError(
                    f"M12_UNEXPECTED_PLAN_SIGNATURE_DRIFT:{opportunity_id}"
                )
        elif origin == "M9_REPLANNED":
            if signature == m1_signature:
                raise ReusableVariantProposalError(
                    f"M12_REPLAN_SIGNATURE_NOT_CHANGED:{opportunity_id}"
                )
        else:
            raise ReusableVariantProposalError(
                f"M12_SPEC_ORIGIN_INVALID:{opportunity_id}:{origin}"
            )

        grouped.setdefault(signature, []).append(
            (
                opportunity_id,
                _has_material_or_unknown_gap(m1_item),
                coverage_clear,
            )
        )

    if seen != set(m1_by_opportunity):
        raise ReusableVariantProposalError("M12_M1_M11_COHORT_MEMBERSHIP_MISMATCH")

    output: list[ReusableVariantGroup] = []
    for signature, members in sorted(grouped.items()):
        ordered = sorted(members, key=lambda item: item[0])
        blockers: list[str] = []
        if len(ordered) < 2:
            blockers.append("SINGLETON_TRANSFORMATION")
        gap_members = sum(1 for _, has_gap, _ in ordered if has_gap)
        if gap_members:
            blockers.append("MATERIAL_OR_UNKNOWN_GAP")
        coverage_clear_count = sum(1 for _, _, clear in ordered if clear)
        if coverage_clear_count != len(ordered):
            blockers.append("COVERAGE_GATE_NOT_CLEAR")

        eligible = not blockers
        proposal_id = (
            _proposal_id(signature, master_revision_id, master_content_hash)
            if eligible
            else None
        )
        output.append(
            ReusableVariantGroup(
                group_id=_group_id(signature, master_revision_id, master_content_hash),
                effective_plan_signature=signature,
                opportunity_ids=tuple(member[0] for member in ordered),
                member_count=len(ordered),
                repeated_transform=len(ordered) >= 2,
                material_or_unknown_gap_member_count=gap_members,
                coverage_gate_clear_count=coverage_clear_count,
                eligible_for_human_variant_review=eligible,
                blockers=tuple(blockers),
                proposal_id=proposal_id,
                requires_human_approval=eligible,
            )
        )

    return tuple(output)


__all__ = [
    "M12_VARIANT_PROPOSAL_CONTRACT_REF",
    "ReusableVariantGroup",
    "ReusableVariantProposalError",
    "build_reusable_variant_groups",
]
