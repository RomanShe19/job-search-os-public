from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

from .effective_readiness import M11_READINESS_CONTRACT_REF
from .hashing import stable_hash
from .materialization_freshness import M13_FRESHNESS_CONTRACT_REF
from .native_serialization_foundation import (
    M14_NATIVE_SERIALIZATION_CONTRACT_REF,
    NativeSerializationFoundation,
)
from .write_readback_foundation import (
    M15_WRITE_READBACK_CONTRACT_REF,
    WriteReadbackFoundation,
)

M16_FIRST_WRITE_AUTHORIZATION_CONTRACT_REF = "first-write-authorization-package-v1"


class FirstWriteAuthorizationError(ValueError):
    """A first-write authorization package cannot be assembled safely."""


class FirstWriteBlocker(StrEnum):
    CURRENT_FRESHNESS_UNPROVEN = "CURRENT_FRESHNESS_UNPROVEN"
    HH_NATIVE_CONTENT_IDENTITY_UNPROVEN = "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN"
    HH_INVENTORY_VERSION_IDENTITY_UNPROVEN = "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN"
    HH_WRITE_SURFACE_UNPROVEN = "HH_WRITE_SURFACE_UNPROVEN"
    HH_POST_WRITE_READBACK_UNPROVEN = "HH_POST_WRITE_READBACK_UNPROVEN"


@dataclass(frozen=True)
class FirstWriteAuthorizationItem:
    opportunity_id: str
    effective_spec_id: str
    package_id: str
    current_freshness_state: str
    native_content_identity_state: str
    inventory_version_identity_state: str
    write_surface_state: str
    post_write_readback_state: str
    authorization_state: str
    explicit_user_authorization_required: bool
    blockers: tuple[FirstWriteBlocker, ...]
    external_write_count: int = 0
    materialization_authority: bool = False
    mutation_authority: bool = False


@dataclass(frozen=True)
class FirstWriteAuthorizationPackage:
    schema_version: int
    source_contract_ref: str
    items: tuple[FirstWriteAuthorizationItem, ...]
    ready_for_explicit_authorization_count: int
    blocked_count: int
    external_write_count: int = 0
    materialization_authority: bool = False
    mutation_authority: bool = False


def _required_text(mapping: Mapping[str, Any], name: str, *, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise FirstWriteAuthorizationError(f"{code}:{name}")
    return value.strip()


def build_first_write_authorization_package(
    m11_report: Mapping[str, Any],
    m13_report: Mapping[str, Any],
    m14: NativeSerializationFoundation,
    m15: WriteReadbackFoundation,
) -> FirstWriteAuthorizationPackage:
    """Assemble a zero-write package and stop before explicit mutation authorization.

    Even a future package with all technical blockers cleared may only become
    ``READY_FOR_EXPLICIT_AUTHORIZATION``. This function never grants mutation authority.
    """
    if m11_report.get("schema_version") != 1 or m11_report.get("state") != "PASS":
        raise FirstWriteAuthorizationError("M16_M11_STATE_INVALID")
    if m11_report.get("source_contract_ref") != M11_READINESS_CONTRACT_REF:
        raise FirstWriteAuthorizationError("M16_M11_CONTRACT_INVALID")
    if m11_report.get("external_write_count") != 0 or m11_report.get("materialization_authority") is not False:
        raise FirstWriteAuthorizationError("M16_M11_AUTHORITY_INVALID")

    if m13_report.get("schema_version") != 1 or m13_report.get("state") != "PASS":
        raise FirstWriteAuthorizationError("M16_M13_STATE_INVALID")
    if m13_report.get("source_contract_ref") != M13_FRESHNESS_CONTRACT_REF:
        raise FirstWriteAuthorizationError("M16_M13_CONTRACT_INVALID")
    if m13_report.get("write_mode") != "READ_ONLY" or m13_report.get("authorization_state") != "ZERO_WRITE_ONLY":
        raise FirstWriteAuthorizationError("M16_M13_WRITE_BOUNDARY_INVALID")
    if m13_report.get("external_write_count") != 0 or m13_report.get("materialization_authority") is not False:
        raise FirstWriteAuthorizationError("M16_M13_AUTHORITY_INVALID")

    if m14.schema_version != 1 or m14.source_contract_ref != M14_NATIVE_SERIALIZATION_CONTRACT_REF:
        raise FirstWriteAuthorizationError("M16_M14_CONTRACT_INVALID")
    if m14.external_write_count != 0 or m14.materialization_authority:
        raise FirstWriteAuthorizationError("M16_M14_AUTHORITY_INVALID")
    if m15.schema_version != 1 or m15.source_contract_ref != M15_WRITE_READBACK_CONTRACT_REF:
        raise FirstWriteAuthorizationError("M16_M15_CONTRACT_INVALID")
    if m15.external_write_count != 0 or m15.materialization_authority or m15.mutation_authority:
        raise FirstWriteAuthorizationError("M16_M15_AUTHORITY_INVALID")

    raw_m11_items = m11_report.get("items")
    raw_m13_items = m13_report.get("items")
    if not isinstance(raw_m11_items, list) or not isinstance(raw_m13_items, list):
        raise FirstWriteAuthorizationError("M16_SOURCE_ITEMS_INVALID")

    m11_by_id: dict[str, Mapping[str, Any]] = {}
    for raw in raw_m11_items:
        if not isinstance(raw, dict):
            raise FirstWriteAuthorizationError("M16_M11_ITEM_INVALID")
        opportunity_id = _required_text(raw, "opportunity_id", code="M16_M11_IDENTITY_INVALID")
        if opportunity_id in m11_by_id:
            raise FirstWriteAuthorizationError(f"M16_M11_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        m11_by_id[opportunity_id] = raw

    m13_by_id: dict[str, Mapping[str, Any]] = {}
    for raw in raw_m13_items:
        if not isinstance(raw, dict):
            raise FirstWriteAuthorizationError("M16_M13_ITEM_INVALID")
        opportunity_id = _required_text(raw, "opportunity_id", code="M16_M13_IDENTITY_INVALID")
        if opportunity_id in m13_by_id:
            raise FirstWriteAuthorizationError(f"M16_M13_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        m13_by_id[opportunity_id] = raw

    m14_by_id = {item.opportunity_id: item for item in m14.items}
    m15_by_id = {item.opportunity_id: item for item in m15.items}
    cohort = set(m11_by_id)
    if cohort != set(m13_by_id) or cohort != set(m14_by_id) or cohort != set(m15_by_id):
        raise FirstWriteAuthorizationError("M16_COHORT_MISMATCH")

    output: list[FirstWriteAuthorizationItem] = []
    ready_count = 0
    for opportunity_id in sorted(cohort):
        m11_item = m11_by_id[opportunity_id]
        m13_item = m13_by_id[opportunity_id]
        m14_item = m14_by_id[opportunity_id]
        m15_item = m15_by_id[opportunity_id]
        spec_id = _required_text(
            m11_item, "effective_spec_id", code="M16_M11_IDENTITY_INVALID"
        )
        if spec_id != m14_item.effective_spec_id or spec_id != m15_item.effective_spec_id:
            raise FirstWriteAuthorizationError(
                f"M16_EFFECTIVE_SPEC_ID_DRIFT:{opportunity_id}"
            )

        freshness_state = _required_text(
            m13_item, "current_freshness_state", code="M16_M13_FRESHNESS_INVALID"
        )
        if freshness_state not in {"PROVEN_CURRENT", "UNPROVEN_CURRENT"}:
            raise FirstWriteAuthorizationError(
                f"M16_M13_FRESHNESS_STATE_INVALID:{opportunity_id}:{freshness_state}"
            )
        if m13_item.get("external_write_count") != 0 or m13_item.get("materialization_authority") is not False:
            raise FirstWriteAuthorizationError(
                f"M16_M13_ITEM_AUTHORITY_INVALID:{opportunity_id}"
            )

        blockers: list[FirstWriteBlocker] = []
        if freshness_state != "PROVEN_CURRENT":
            blockers.append(FirstWriteBlocker.CURRENT_FRESHNESS_UNPROVEN)
        if m14_item.native_content_identity_state != "PROVEN":
            blockers.append(FirstWriteBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN)
        if m15_item.inventory_version_identity_state != "PROVEN":
            blockers.append(FirstWriteBlocker.HH_INVENTORY_VERSION_IDENTITY_UNPROVEN)
        if m15_item.write_surface_state != "PROVEN":
            blockers.append(FirstWriteBlocker.HH_WRITE_SURFACE_UNPROVEN)
        if m15_item.post_write_readback_state != "PROVEN":
            blockers.append(FirstWriteBlocker.HH_POST_WRITE_READBACK_UNPROVEN)

        authorization_state = "BLOCKED" if blockers else "READY_FOR_EXPLICIT_AUTHORIZATION"
        if not blockers:
            ready_count += 1
        freshness_digest = m13_item.get("evidence_digest")
        if freshness_digest is not None and not isinstance(freshness_digest, str):
            raise FirstWriteAuthorizationError(
                f"M16_M13_EVIDENCE_DIGEST_INVALID:{opportunity_id}"
            )
        package_id = stable_hash(
            {
                "schema_version": 1,
                "contract": M16_FIRST_WRITE_AUTHORIZATION_CONTRACT_REF,
                "opportunity_id": opportunity_id,
                "effective_spec_id": spec_id,
                "effective_spec_hash": _required_text(
                    m11_item, "effective_spec_hash", code="M16_M11_IDENTITY_INVALID"
                ),
                "effective_plan_signature": _required_text(
                    m11_item,
                    "effective_plan_signature",
                    code="M16_M11_IDENTITY_INVALID",
                ),
                "source_projection_hash": _required_text(
                    m11_item, "source_projection_hash", code="M16_M11_IDENTITY_INVALID"
                ),
                "native_evidence_binding_key": m14_item.native_evidence_binding_key,
                "write_readback_binding_key": m15_item.write_readback_binding_key,
                "freshness_state": freshness_state,
                "freshness_evidence_digest": freshness_digest,
            }
        )
        output.append(
            FirstWriteAuthorizationItem(
                opportunity_id=opportunity_id,
                effective_spec_id=spec_id,
                package_id=package_id,
                current_freshness_state=freshness_state,
                native_content_identity_state=m14_item.native_content_identity_state,
                inventory_version_identity_state=m15_item.inventory_version_identity_state,
                write_surface_state=m15_item.write_surface_state,
                post_write_readback_state=m15_item.post_write_readback_state,
                authorization_state=authorization_state,
                explicit_user_authorization_required=True,
                blockers=tuple(blockers),
                external_write_count=0,
                materialization_authority=False,
                mutation_authority=False,
            )
        )

    return FirstWriteAuthorizationPackage(
        schema_version=1,
        source_contract_ref=M16_FIRST_WRITE_AUTHORIZATION_CONTRACT_REF,
        items=tuple(output),
        ready_for_explicit_authorization_count=ready_count,
        blocked_count=len(output) - ready_count,
        external_write_count=0,
        materialization_authority=False,
        mutation_authority=False,
    )


__all__ = [
    "M16_FIRST_WRITE_AUTHORIZATION_CONTRACT_REF",
    "FirstWriteAuthorizationError",
    "FirstWriteAuthorizationItem",
    "FirstWriteAuthorizationPackage",
    "FirstWriteBlocker",
    "build_first_write_authorization_package",
]
