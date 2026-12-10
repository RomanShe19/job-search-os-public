from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

M11_READINESS_CONTRACT_REF = "effective-materialization-readiness-v1"
M10_PRESENTATION_CONTRACT_REF = "fact-presentation-semantics-v1"

_SHA256_PREFIXED = re.compile(r"^sha256:[0-9a-f]{64}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_OPERATION_TYPES = frozenset({"SELECT", "EMPHASIZE", "REORDER"})
_REQUIRED_NATIVE_BLOCKERS = frozenset(
    {
        "HH_NATIVE_FIELD_MAPPING_UNRESOLVED",
        "HH_NATIVE_PRESENTATION_MAPPING_UNRESOLVED",
        "HH_NATIVE_SERIALIZATION_UNRESOLVED",
    }
)


class EffectiveReadinessError(ValueError):
    """Accepted source semantics cannot be integrated into a readiness ledger safely."""


class EffectiveReadinessBlocker(StrEnum):
    CURRENT_FRESHNESS_UNPROVEN = "CURRENT_FRESHNESS_UNPROVEN"
    HH_NATIVE_CONTENT_IDENTITY_UNPROVEN = "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN"
    HH_INVENTORY_VERSION_IDENTITY_UNPROVEN = "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN"
    HH_WRITE_SURFACE_UNPROVEN = "HH_WRITE_SURFACE_UNPROVEN"
    HH_POST_WRITE_READBACK_UNPROVEN = "HH_POST_WRITE_READBACK_UNPROVEN"


@dataclass(frozen=True)
class EffectiveReadinessItem:
    opportunity_id: str
    spec_origin: str
    effective_spec_id: str
    effective_spec_hash: str
    effective_plan_signature: str
    source_projection_hash: str
    semantic_identity_state: str
    coverage_gate_state: str
    source_projection_state: str
    current_freshness_state: str
    native_content_identity_state: str
    inventory_version_identity_state: str
    reusable_variant_state: str
    write_surface_state: str
    post_write_readback_state: str
    materialization_state: str
    blockers: tuple[EffectiveReadinessBlocker, ...]
    external_write_count: int = 0
    materialization_authority: bool = False


def _required_text(mapping: Mapping[str, Any], name: str, *, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise EffectiveReadinessError(f"{code}:{name}")
    return value.strip()


def _required_int(mapping: Mapping[str, Any], name: str, *, code: str) -> int:
    value = mapping.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EffectiveReadinessError(f"{code}:{name}")
    return value


def _operation_counts(item: Mapping[str, Any], opportunity_id: str) -> dict[str, int]:
    raw = item.get("operation_type_counts")
    if not isinstance(raw, dict):
        raise EffectiveReadinessError(f"M11_OPERATION_COUNTS_INVALID:{opportunity_id}")
    output: dict[str, int] = {}
    for key, value in raw.items():
        if key not in _ALLOWED_OPERATION_TYPES:
            raise EffectiveReadinessError(
                f"M11_OPERATION_TYPE_UNACCEPTED:{opportunity_id}:{key}"
            )
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise EffectiveReadinessError(
                f"M11_OPERATION_COUNT_INVALID:{opportunity_id}:{key}"
            )
        if value:
            output[str(key)] = value
    return dict(sorted(output.items()))


def _validate_m10_header(report: Mapping[str, Any]) -> None:
    if report.get("schema_version") != 1 or report.get("state") != "PASS":
        raise EffectiveReadinessError("M11_M10_STATE_INVALID")
    if report.get("source_contract_ref") != M10_PRESENTATION_CONTRACT_REF:
        raise EffectiveReadinessError("M11_M10_CONTRACT_INVALID")
    if report.get("write_mode") != "READ_ONLY":
        raise EffectiveReadinessError("M11_M10_WRITE_MODE_INVALID")
    if report.get("authorization_state") != "ZERO_WRITE_ONLY":
        raise EffectiveReadinessError("M11_M10_AUTHORIZATION_INVALID")
    if report.get("external_write_count") != 0:
        raise EffectiveReadinessError("M11_M10_EXTERNAL_WRITE_INVALID")
    if report.get("materialization_authority") is not False:
        raise EffectiveReadinessError("M11_M10_MATERIALIZATION_AUTHORITY_INVALID")


def build_effective_readiness_ledger(
    report: Mapping[str, Any],
) -> tuple[EffectiveReadinessItem, ...]:
    """Expose all remaining materialization gates without fabricating readiness.

    M10 proves source-level semantic projection only. M11 intentionally does not call the
    M2 intent builder because its ordered early blockers would hide independent unresolved
    gates. The exact accepted M10 report hash is bound by the operational CLI/runner; this
    low-level ledger therefore labels inherited proof explicitly rather than re-proving specs.
    """
    _validate_m10_header(report)
    raw_items = report.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise EffectiveReadinessError("M11_M10_ITEMS_INVALID")

    declared_count = _required_int(report, "effective_candidate_count", code="M11_M10_COUNT_INVALID")
    if declared_count != len(raw_items):
        raise EffectiveReadinessError("M11_M10_COUNT_MISMATCH")
    if _required_int(
        report,
        "source_projection_resolved_count",
        code="M11_M10_PROJECTION_COUNT_INVALID",
    ) != len(raw_items):
        raise EffectiveReadinessError("M11_M10_PROJECTION_COUNT_MISMATCH")
    if _required_int(
        report,
        "native_content_identity_ready_count",
        code="M11_M10_NATIVE_READY_COUNT_INVALID",
    ) != 0:
        raise EffectiveReadinessError("M11_M10_NATIVE_READY_PREMATURE")
    if _required_int(
        report,
        "unresolved_expected_content_hash_count",
        code="M11_M10_CONTENT_HASH_COUNT_INVALID",
    ) != len(raw_items):
        raise EffectiveReadinessError("M11_M10_CONTENT_HASH_COUNT_MISMATCH")

    seen: set[str] = set()
    output: list[EffectiveReadinessItem] = []
    recomputed_operations: Counter[str] = Counter()
    m9_replacements = 0
    approval_bound = 0

    for raw in raw_items:
        if not isinstance(raw, dict):
            raise EffectiveReadinessError("M11_M10_ITEM_INVALID")
        opportunity_id = _required_text(
            raw,
            "opportunity_id",
            code="M11_M10_ITEM_IDENTITY_INVALID",
        )
        if opportunity_id in seen:
            raise EffectiveReadinessError(f"M11_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        seen.add(opportunity_id)

        origin = _required_text(raw, "spec_origin", code="M11_M10_ITEM_ORIGIN_INVALID")
        if origin not in {"M1_ACCEPTED", "M9_REPLANNED"}:
            raise EffectiveReadinessError(
                f"M11_SPEC_ORIGIN_INVALID:{opportunity_id}:{origin}"
            )
        if origin == "M9_REPLANNED":
            m9_replacements += 1

        spec_id = _required_text(
            raw,
            "effective_spec_id",
            code="M11_M10_ITEM_IDENTITY_INVALID",
        )
        if not spec_id.startswith(f"RAS-{opportunity_id}-"):
            raise EffectiveReadinessError(f"M11_SPEC_ID_OPPORTUNITY_MISMATCH:{opportunity_id}")
        spec_hash = _required_text(
            raw,
            "effective_spec_hash",
            code="M11_M10_ITEM_IDENTITY_INVALID",
        ).casefold()
        plan_signature = _required_text(
            raw,
            "effective_plan_signature",
            code="M11_M10_ITEM_IDENTITY_INVALID",
        ).casefold()
        projection_hash = _required_text(
            raw,
            "source_projection_hash",
            code="M11_M10_ITEM_IDENTITY_INVALID",
        ).casefold()
        if _SHA256_HEX.fullmatch(spec_hash) is None:
            raise EffectiveReadinessError(f"M11_SPEC_HASH_INVALID:{opportunity_id}")
        if _SHA256_HEX.fullmatch(plan_signature) is None:
            raise EffectiveReadinessError(f"M11_PLAN_SIGNATURE_INVALID:{opportunity_id}")
        if _SHA256_PREFIXED.fullmatch(projection_hash) is None:
            raise EffectiveReadinessError(f"M11_PROJECTION_HASH_INVALID:{opportunity_id}")

        operation_counts = _operation_counts(raw, opportunity_id)
        recomputed_operations.update(operation_counts)
        coverage_sensitive = operation_counts.get("SELECT", 0) > 0
        bound = raw.get("coverage_approval_bound")
        if not isinstance(bound, bool):
            raise EffectiveReadinessError(f"M11_COVERAGE_BINDING_INVALID:{opportunity_id}")
        if bound != coverage_sensitive:
            raise EffectiveReadinessError(f"M11_COVERAGE_BINDING_DRIFT:{opportunity_id}")
        if bound:
            approval_bound += 1

        if raw.get("expected_content_hash") is not None:
            raise EffectiveReadinessError(f"M11_NATIVE_CONTENT_HASH_PREMATURE:{opportunity_id}")
        if raw.get("native_content_identity_ready") is not False:
            raise EffectiveReadinessError(f"M11_NATIVE_CONTENT_READY_PREMATURE:{opportunity_id}")
        native_blockers = raw.get("native_blockers")
        if not isinstance(native_blockers, list):
            raise EffectiveReadinessError(f"M11_NATIVE_BLOCKERS_INVALID:{opportunity_id}")
        if len(native_blockers) != len(set(native_blockers)):
            raise EffectiveReadinessError(f"M11_NATIVE_BLOCKERS_DUPLICATE:{opportunity_id}")
        if frozenset(native_blockers) != _REQUIRED_NATIVE_BLOCKERS:
            raise EffectiveReadinessError(f"M11_NATIVE_BLOCKERS_DRIFT:{opportunity_id}")
        if raw.get("external_write_count") != 0:
            raise EffectiveReadinessError(f"M11_ITEM_EXTERNAL_WRITE_INVALID:{opportunity_id}")
        if raw.get("materialization_authority") is not False:
            raise EffectiveReadinessError(
                f"M11_ITEM_MATERIALIZATION_AUTHORITY_INVALID:{opportunity_id}"
            )

        blockers = (
            EffectiveReadinessBlocker.CURRENT_FRESHNESS_UNPROVEN,
            EffectiveReadinessBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN,
            EffectiveReadinessBlocker.HH_INVENTORY_VERSION_IDENTITY_UNPROVEN,
            EffectiveReadinessBlocker.HH_WRITE_SURFACE_UNPROVEN,
            EffectiveReadinessBlocker.HH_POST_WRITE_READBACK_UNPROVEN,
        )
        output.append(
            EffectiveReadinessItem(
                opportunity_id=opportunity_id,
                spec_origin=origin,
                effective_spec_id=spec_id,
                effective_spec_hash=spec_hash,
                effective_plan_signature=plan_signature,
                source_projection_hash=projection_hash,
                semantic_identity_state="PROVEN_BY_ACCEPTED_M10",
                coverage_gate_state="SATISFIED" if coverage_sensitive else "NOT_REQUIRED",
                source_projection_state="PROVEN_BY_ACCEPTED_M10",
                current_freshness_state="UNPROVEN_CURRENT",
                native_content_identity_state="UNPROVEN",
                inventory_version_identity_state="UNPROVEN_M4_BLOCKED",
                reusable_variant_state="NOT_APPROVED",
                write_surface_state="UNPROVEN",
                post_write_readback_state="UNPROVEN",
                materialization_state="BLOCKED",
                blockers=blockers,
                external_write_count=0,
                materialization_authority=False,
            )
        )

    declared_operations = report.get("operation_type_counts")
    if not isinstance(declared_operations, dict):
        raise EffectiveReadinessError("M11_M10_OPERATION_COUNTS_INVALID")
    normalized_declared: dict[str, int] = {}
    for key, value in declared_operations.items():
        if key not in _ALLOWED_OPERATION_TYPES:
            raise EffectiveReadinessError(f"M11_M10_OPERATION_TYPE_INVALID:{key}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise EffectiveReadinessError(f"M11_M10_OPERATION_COUNT_INVALID:{key}")
        if value:
            normalized_declared[str(key)] = value
    if dict(sorted(recomputed_operations.items())) != dict(sorted(normalized_declared.items())):
        raise EffectiveReadinessError("M11_M10_OPERATION_COUNT_DRIFT")
    if _required_int(
        report,
        "m9_replacement_count",
        code="M11_M10_REPLACEMENT_COUNT_INVALID",
    ) != m9_replacements:
        raise EffectiveReadinessError("M11_M10_REPLACEMENT_COUNT_DRIFT")
    if _required_int(
        report,
        "coverage_approval_bound_count",
        code="M11_M10_APPROVAL_COUNT_INVALID",
    ) != approval_bound:
        raise EffectiveReadinessError("M11_M10_APPROVAL_COUNT_DRIFT")

    return tuple(sorted(output, key=lambda item: item.opportunity_id))


__all__ = [
    "M11_READINESS_CONTRACT_REF",
    "EffectiveReadinessBlocker",
    "EffectiveReadinessError",
    "EffectiveReadinessItem",
    "build_effective_readiness_ledger",
]
