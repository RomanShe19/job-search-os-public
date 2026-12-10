from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .hashing import stable_hash
from .native_serialization_foundation import (
    M14_NATIVE_SERIALIZATION_CONTRACT_REF,
    NativeSerializationFoundation,
)

M15_WRITE_READBACK_CONTRACT_REF = "hh-write-readback-evidence-foundation-v1"


class WriteReadbackFoundationError(ValueError):
    """HH write/read-back evidence requirements cannot be scoped safely."""


class WriteReadbackBlocker(StrEnum):
    HH_NATIVE_CONTENT_IDENTITY_UNPROVEN = "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN"
    HH_INVENTORY_VERSION_IDENTITY_UNPROVEN = "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN"
    HH_WRITE_SURFACE_UNPROVEN = "HH_WRITE_SURFACE_UNPROVEN"
    HH_POST_WRITE_READBACK_UNPROVEN = "HH_POST_WRITE_READBACK_UNPROVEN"


@dataclass(frozen=True)
class WriteReadbackFoundationItem:
    opportunity_id: str
    effective_spec_id: str
    native_evidence_binding_key: str
    write_readback_binding_key: str
    inventory_version_identity_state: str
    write_surface_state: str
    post_write_readback_state: str
    mutation_method: str | None
    mutation_target: str | None
    version_precondition: str | None
    readback_target: str | None
    blockers: tuple[WriteReadbackBlocker, ...]
    external_write_count: int = 0
    materialization_authority: bool = False
    mutation_authority: bool = False


@dataclass(frozen=True)
class WriteReadbackFoundation:
    schema_version: int
    source_contract_ref: str
    source_m14_contract_ref: str
    items: tuple[WriteReadbackFoundationItem, ...]
    external_write_count: int = 0
    materialization_authority: bool = False
    mutation_authority: bool = False


def build_write_readback_foundation(
    m14: NativeSerializationFoundation,
) -> WriteReadbackFoundation:
    """Describe evidence boundaries for first HH mutation without inventing a write surface.

    M15 intentionally leaves method, target, version precondition and read-back target unset.
    Those values require independent live HH evidence. The binding key only scopes future proof.
    """
    if m14.schema_version != 1 or m14.source_contract_ref != M14_NATIVE_SERIALIZATION_CONTRACT_REF:
        raise WriteReadbackFoundationError("M15_M14_CONTRACT_INVALID")
    if m14.external_write_count != 0 or m14.materialization_authority:
        raise WriteReadbackFoundationError("M15_M14_AUTHORITY_INVALID")
    if not m14.items:
        raise WriteReadbackFoundationError("M15_M14_ITEMS_EMPTY")

    blockers = (
        WriteReadbackBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN,
        WriteReadbackBlocker.HH_INVENTORY_VERSION_IDENTITY_UNPROVEN,
        WriteReadbackBlocker.HH_WRITE_SURFACE_UNPROVEN,
        WriteReadbackBlocker.HH_POST_WRITE_READBACK_UNPROVEN,
    )
    seen: set[str] = set()
    output: list[WriteReadbackFoundationItem] = []
    for item in m14.items:
        if item.opportunity_id in seen:
            raise WriteReadbackFoundationError(
                f"M15_DUPLICATE_OPPORTUNITY:{item.opportunity_id}"
            )
        seen.add(item.opportunity_id)
        if item.expected_content_hash is not None or item.native_content_identity_state != "UNPROVEN":
            raise WriteReadbackFoundationError(
                f"M15_NATIVE_IDENTITY_PREMATURE:{item.opportunity_id}"
            )
        if item.external_write_count != 0 or item.materialization_authority:
            raise WriteReadbackFoundationError(
                f"M15_M14_ITEM_AUTHORITY_INVALID:{item.opportunity_id}"
            )

        binding_key = stable_hash(
            {
                "schema_version": 1,
                "contract": M15_WRITE_READBACK_CONTRACT_REF,
                "opportunity_id": item.opportunity_id,
                "effective_spec_id": item.effective_spec_id,
                "native_evidence_binding_key": item.native_evidence_binding_key,
                "master_document_id": m14.master_document_id,
                "master_revision_id": m14.master_revision_id,
                "master_content_hash": m14.master_content_hash,
            }
        )
        output.append(
            WriteReadbackFoundationItem(
                opportunity_id=item.opportunity_id,
                effective_spec_id=item.effective_spec_id,
                native_evidence_binding_key=item.native_evidence_binding_key,
                write_readback_binding_key=binding_key,
                inventory_version_identity_state="UNPROVEN_M4_BLOCKED",
                write_surface_state="UNPROVEN",
                post_write_readback_state="UNPROVEN",
                mutation_method=None,
                mutation_target=None,
                version_precondition=None,
                readback_target=None,
                blockers=blockers,
                external_write_count=0,
                materialization_authority=False,
                mutation_authority=False,
            )
        )

    return WriteReadbackFoundation(
        schema_version=1,
        source_contract_ref=M15_WRITE_READBACK_CONTRACT_REF,
        source_m14_contract_ref=m14.source_contract_ref,
        items=tuple(sorted(output, key=lambda item: item.opportunity_id)),
        external_write_count=0,
        materialization_authority=False,
        mutation_authority=False,
    )


__all__ = [
    "M15_WRITE_READBACK_CONTRACT_REF",
    "WriteReadbackBlocker",
    "WriteReadbackFoundation",
    "WriteReadbackFoundationError",
    "WriteReadbackFoundationItem",
    "build_write_readback_foundation",
]
