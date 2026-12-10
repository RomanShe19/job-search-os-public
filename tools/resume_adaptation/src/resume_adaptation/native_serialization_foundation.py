from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

from .effective_readiness import M11_READINESS_CONTRACT_REF
from .hashing import stable_hash

M14_NATIVE_SERIALIZATION_CONTRACT_REF = "hh-native-serialization-evidence-foundation-v1"

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_SHA256_PREFIXED = re.compile(r"^sha256:[0-9a-f]{64}$")
_REQUIRED_M11_MATERIALIZATION_BLOCKERS = frozenset(
    {
        "CURRENT_FRESHNESS_UNPROVEN",
        "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
        "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
        "HH_WRITE_SURFACE_UNPROVEN",
        "HH_POST_WRITE_READBACK_UNPROVEN",
    }
)


class NativeSerializationFoundationError(ValueError):
    """Accepted source semantics cannot be bound to future HH-native evidence safely."""


class NativeSerializationBlocker(StrEnum):
    HH_NATIVE_FIELD_MAPPING_UNRESOLVED = "HH_NATIVE_FIELD_MAPPING_UNRESOLVED"
    HH_NATIVE_PRESENTATION_MAPPING_UNRESOLVED = "HH_NATIVE_PRESENTATION_MAPPING_UNRESOLVED"
    HH_NATIVE_SERIALIZATION_UNRESOLVED = "HH_NATIVE_SERIALIZATION_UNRESOLVED"
    HH_NATIVE_CONTENT_IDENTITY_UNPROVEN = "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN"


@dataclass(frozen=True)
class NativeSerializationFoundationItem:
    opportunity_id: str
    effective_spec_id: str
    effective_spec_hash: str
    effective_plan_signature: str
    source_projection_hash: str
    native_evidence_binding_key: str
    native_content_identity_state: str
    expected_content_hash: str | None
    blockers: tuple[NativeSerializationBlocker, ...]
    external_write_count: int = 0
    materialization_authority: bool = False


@dataclass(frozen=True)
class NativeSerializationFoundation:
    schema_version: int
    source_contract_ref: str
    master_document_id: str
    master_revision_id: str
    master_content_hash: str
    items: tuple[NativeSerializationFoundationItem, ...]
    external_write_count: int = 0
    materialization_authority: bool = False


def _required_text(mapping: Mapping[str, Any], name: str, *, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise NativeSerializationFoundationError(f"{code}:{name}")
    return value.strip()


def _required_int(mapping: Mapping[str, Any], name: str, *, code: str) -> int:
    value = mapping.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise NativeSerializationFoundationError(f"{code}:{name}")
    return value


def build_native_serialization_foundation(
    m11_report: Mapping[str, Any],
) -> NativeSerializationFoundation:
    """Bind future HH-native proof to immutable accepted source identities.

    The binding key is only an evidence scope identifier. It is deliberately not an HH-native
    content hash and must never be copied into ``expected_content_hash``.
    """
    if m11_report.get("schema_version") != 1 or m11_report.get("state") != "PASS":
        raise NativeSerializationFoundationError("M14_M11_STATE_INVALID")
    if m11_report.get("source_contract_ref") != M11_READINESS_CONTRACT_REF:
        raise NativeSerializationFoundationError("M14_M11_CONTRACT_INVALID")
    if m11_report.get("write_mode") != "READ_ONLY":
        raise NativeSerializationFoundationError("M14_M11_WRITE_MODE_INVALID")
    if m11_report.get("authorization_state") != "ZERO_WRITE_ONLY":
        raise NativeSerializationFoundationError("M14_M11_AUTHORIZATION_INVALID")
    if m11_report.get("external_write_count") != 0:
        raise NativeSerializationFoundationError("M14_M11_EXTERNAL_WRITE_INVALID")
    if m11_report.get("materialization_authority") is not False:
        raise NativeSerializationFoundationError("M14_M11_AUTHORITY_INVALID")

    master_document_id = _required_text(
        m11_report, "master_document_id", code="M14_M11_MASTER_IDENTITY_INVALID"
    )
    master_revision_id = _required_text(
        m11_report, "master_revision_id", code="M14_M11_MASTER_IDENTITY_INVALID"
    )
    master_content_hash = _required_text(
        m11_report, "master_content_hash", code="M14_M11_MASTER_IDENTITY_INVALID"
    )
    if _SHA256_PREFIXED.fullmatch(master_content_hash) is None:
        raise NativeSerializationFoundationError("M14_M11_MASTER_CONTENT_HASH_INVALID")

    raw_items = m11_report.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise NativeSerializationFoundationError("M14_M11_ITEMS_INVALID")
    declared = _required_int(
        m11_report, "effective_candidate_count", code="M14_M11_COUNT_INVALID"
    )
    if declared != len(raw_items):
        raise NativeSerializationFoundationError("M14_M11_COUNT_MISMATCH")
    if _required_int(
        m11_report,
        "native_content_identity_ready_count",
        code="M14_M11_NATIVE_READY_COUNT_INVALID",
    ) != 0:
        raise NativeSerializationFoundationError("M14_M11_NATIVE_READY_PREMATURE")

    seen: set[str] = set()
    output: list[NativeSerializationFoundationItem] = []
    blockers = (
        NativeSerializationBlocker.HH_NATIVE_FIELD_MAPPING_UNRESOLVED,
        NativeSerializationBlocker.HH_NATIVE_PRESENTATION_MAPPING_UNRESOLVED,
        NativeSerializationBlocker.HH_NATIVE_SERIALIZATION_UNRESOLVED,
        NativeSerializationBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN,
    )

    for raw in raw_items:
        if not isinstance(raw, dict):
            raise NativeSerializationFoundationError("M14_M11_ITEM_INVALID")
        opportunity_id = _required_text(
            raw, "opportunity_id", code="M14_M11_ITEM_IDENTITY_INVALID"
        )
        if opportunity_id in seen:
            raise NativeSerializationFoundationError(
                f"M14_DUPLICATE_OPPORTUNITY:{opportunity_id}"
            )
        seen.add(opportunity_id)
        spec_id = _required_text(
            raw, "effective_spec_id", code="M14_M11_ITEM_IDENTITY_INVALID"
        )
        spec_hash = _required_text(
            raw, "effective_spec_hash", code="M14_M11_ITEM_IDENTITY_INVALID"
        ).casefold()
        plan_signature = _required_text(
            raw, "effective_plan_signature", code="M14_M11_ITEM_IDENTITY_INVALID"
        ).casefold()
        projection_hash = _required_text(
            raw, "source_projection_hash", code="M14_M11_ITEM_IDENTITY_INVALID"
        ).casefold()
        if not spec_id.startswith(f"RAS-{opportunity_id}-"):
            raise NativeSerializationFoundationError(
                f"M14_SPEC_ID_OPPORTUNITY_MISMATCH:{opportunity_id}"
            )
        if _SHA256_HEX.fullmatch(spec_hash) is None:
            raise NativeSerializationFoundationError(f"M14_SPEC_HASH_INVALID:{opportunity_id}")
        if _SHA256_HEX.fullmatch(plan_signature) is None:
            raise NativeSerializationFoundationError(
                f"M14_PLAN_SIGNATURE_INVALID:{opportunity_id}"
            )
        if _SHA256_PREFIXED.fullmatch(projection_hash) is None:
            raise NativeSerializationFoundationError(
                f"M14_SOURCE_PROJECTION_HASH_INVALID:{opportunity_id}"
            )
        if raw.get("expected_content_hash") is not None:
            raise NativeSerializationFoundationError(
                f"M14_NATIVE_CONTENT_HASH_PREMATURE:{opportunity_id}"
            )
        if raw.get("native_content_identity_state") != "UNPROVEN":
            raise NativeSerializationFoundationError(
                f"M14_NATIVE_STATE_DRIFT:{opportunity_id}"
            )
        materialization_blockers = raw.get("blockers")
        if not isinstance(materialization_blockers, list):
            raise NativeSerializationFoundationError(
                f"M14_M11_BLOCKERS_INVALID:{opportunity_id}"
            )
        if len(materialization_blockers) != len(set(materialization_blockers)):
            raise NativeSerializationFoundationError(
                f"M14_M11_BLOCKERS_DUPLICATE:{opportunity_id}"
            )
        if frozenset(materialization_blockers) != _REQUIRED_M11_MATERIALIZATION_BLOCKERS:
            raise NativeSerializationFoundationError(
                f"M14_M11_BLOCKERS_DRIFT:{opportunity_id}"
            )
        if raw.get("external_write_count") != 0 or raw.get("materialization_authority") is not False:
            raise NativeSerializationFoundationError(
                f"M14_ITEM_AUTHORITY_INVALID:{opportunity_id}"
            )

        binding_key = stable_hash(
            {
                "schema_version": 1,
                "contract": M14_NATIVE_SERIALIZATION_CONTRACT_REF,
                "opportunity_id": opportunity_id,
                "effective_spec_id": spec_id,
                "effective_spec_hash": spec_hash,
                "effective_plan_signature": plan_signature,
                "source_projection_hash": projection_hash,
                "master_document_id": master_document_id,
                "master_revision_id": master_revision_id,
                "master_content_hash": master_content_hash,
            }
        )
        if binding_key == projection_hash.removeprefix("sha256:"):
            raise NativeSerializationFoundationError(
                f"M14_BINDING_KEY_COLLIDES_WITH_SOURCE_PROJECTION:{opportunity_id}"
            )
        output.append(
            NativeSerializationFoundationItem(
                opportunity_id=opportunity_id,
                effective_spec_id=spec_id,
                effective_spec_hash=spec_hash,
                effective_plan_signature=plan_signature,
                source_projection_hash=projection_hash,
                native_evidence_binding_key=binding_key,
                native_content_identity_state="UNPROVEN",
                expected_content_hash=None,
                blockers=blockers,
                external_write_count=0,
                materialization_authority=False,
            )
        )

    return NativeSerializationFoundation(
        schema_version=1,
        source_contract_ref=M14_NATIVE_SERIALIZATION_CONTRACT_REF,
        master_document_id=master_document_id,
        master_revision_id=master_revision_id,
        master_content_hash=master_content_hash,
        items=tuple(sorted(output, key=lambda item: item.opportunity_id)),
        external_write_count=0,
        materialization_authority=False,
    )


__all__ = [
    "M14_NATIVE_SERIALIZATION_CONTRACT_REF",
    "NativeSerializationBlocker",
    "NativeSerializationFoundation",
    "NativeSerializationFoundationError",
    "NativeSerializationFoundationItem",
    "build_native_serialization_foundation",
]
