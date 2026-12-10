from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping, Sequence

from .effective_readiness import M11_READINESS_CONTRACT_REF
from .errors import HHVerificationAdapterError
from .hh_verification_adapter import HHVerificationEvidence, hh_vacancy_id_from_url
from .materialization_from_m1 import M1MaterializationBridgeError, spec_from_m1_report
from .materialization_intent import HHFreshnessSnapshot
from .spec_identity import SpecIdentityError, assert_spec_identity

M13_FRESHNESS_CONTRACT_REF = "current-materialization-freshness-v1"

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_SHA256_PREFIXED = re.compile(r"^sha256:[0-9a-f]{64}$")

_REQUIRED_M11_REMAINING_BLOCKERS = frozenset(
    {
        "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
        "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
        "HH_WRITE_SURFACE_UNPROVEN",
        "HH_POST_WRITE_READBACK_UNPROVEN",
    }
)
_ALLOWED_CURRENT_SOURCE_STATES = frozenset({"READY", "PREPARATION_REQUIRED"})


class MaterializationFreshnessError(ValueError):
    """Current vacancy freshness cannot be bound to the accepted effective cohort safely."""


class MaterializationFreshnessBlocker(StrEnum):
    CURRENT_EVIDENCE_MISSING = "CURRENT_EVIDENCE_MISSING"
    CURRENT_EVIDENCE_URL_MISMATCH = "CURRENT_EVIDENCE_URL_MISMATCH"
    CURRENT_EVIDENCE_INCOMPLETE = "CURRENT_EVIDENCE_INCOMPLETE"
    CURRENT_PLANNING_STATE_NOT_PROVEN = "CURRENT_PLANNING_STATE_NOT_PROVEN"
    VACANCY_NOT_LIVE = "VACANCY_NOT_LIVE"
    CURRENT_EVIDENCE_EXPIRED = "CURRENT_EVIDENCE_EXPIRED"


@dataclass(frozen=True)
class MaterializationFreshnessItem:
    opportunity_id: str
    current_freshness_state: str
    vacancy_status: str
    checked_at: str | None
    evidence_digest: str | None
    blockers: tuple[MaterializationFreshnessBlocker, ...]
    freshness_snapshot: HHFreshnessSnapshot | None
    remaining_materialization_blockers: tuple[str, ...]
    external_write_count: int = 0
    materialization_authority: bool = False

    @property
    def current_freshness_ready(self) -> bool:
        return self.current_freshness_state == "PROVEN_CURRENT" and not self.blockers


def _required_text(mapping: Mapping[str, Any], name: str, *, code: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise MaterializationFreshnessError(f"{code}:{name}")
    return value.strip()


def _required_int(mapping: Mapping[str, Any], name: str, *, code: str) -> int:
    value = mapping.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise MaterializationFreshnessError(f"{code}:{name}")
    return value


def _same_master_content_hash(spec_hash: str, m11_hash: str) -> bool:
    """Compare one master digest across the spec and canonical-report encodings.

    ``MasterSnapshot``/``AdaptationSpec`` store the bare 64-hex digest, while the
    canonical provenance contract propagated through M10/M11 stores ``sha256:<digest>``.
    This helper removes only that representation prefix; it does not permit a digest drift.
    """
    if _SHA256_HEX.fullmatch(spec_hash) is None:
        return False
    if _SHA256_PREFIXED.fullmatch(m11_hash) is None:
        return False
    return spec_hash == m11_hash.removeprefix("sha256:")


def _validate_m11_report(report: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    if report.get("schema_version") != 1 or report.get("state") != "PASS":
        raise MaterializationFreshnessError("M13_M11_STATE_INVALID")
    if report.get("source_contract_ref") != M11_READINESS_CONTRACT_REF:
        raise MaterializationFreshnessError("M13_M11_CONTRACT_INVALID")
    if report.get("write_mode") != "READ_ONLY":
        raise MaterializationFreshnessError("M13_M11_WRITE_MODE_INVALID")
    if report.get("authorization_state") != "ZERO_WRITE_ONLY":
        raise MaterializationFreshnessError("M13_M11_AUTHORIZATION_INVALID")
    if report.get("external_write_count") != 0:
        raise MaterializationFreshnessError("M13_M11_EXTERNAL_WRITE_INVALID")
    if report.get("materialization_authority") is not False:
        raise MaterializationFreshnessError("M13_M11_AUTHORITY_INVALID")

    raw_items = report.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise MaterializationFreshnessError("M13_M11_ITEMS_INVALID")
    declared = _required_int(report, "effective_candidate_count", code="M13_M11_COUNT_INVALID")
    if declared != len(raw_items):
        raise MaterializationFreshnessError("M13_M11_COUNT_MISMATCH")
    if _required_int(
        report,
        "current_freshness_ready_count",
        code="M13_M11_FRESHNESS_COUNT_INVALID",
    ) != 0:
        raise MaterializationFreshnessError("M13_M11_FRESHNESS_ALREADY_RESOLVED")

    items: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise MaterializationFreshnessError("M13_M11_ITEM_INVALID")
        opportunity_id = _required_text(raw, "opportunity_id", code="M13_M11_IDENTITY_INVALID")
        if opportunity_id in seen:
            raise MaterializationFreshnessError(f"M13_M11_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        seen.add(opportunity_id)
        if raw.get("current_freshness_state") != "UNPROVEN_CURRENT":
            raise MaterializationFreshnessError(
                f"M13_M11_FRESHNESS_STATE_DRIFT:{opportunity_id}"
            )
        blockers = raw.get("blockers")
        if not isinstance(blockers, list) or "CURRENT_FRESHNESS_UNPROVEN" not in blockers:
            raise MaterializationFreshnessError(
                f"M13_M11_CURRENT_FRESHNESS_BLOCKER_MISSING:{opportunity_id}"
            )
        if not _REQUIRED_M11_REMAINING_BLOCKERS.issubset(set(blockers)):
            raise MaterializationFreshnessError(
                f"M13_M11_REMAINING_BLOCKERS_DRIFT:{opportunity_id}"
            )
        if raw.get("external_write_count") != 0 or raw.get("materialization_authority") is not False:
            raise MaterializationFreshnessError(
                f"M13_M11_ITEM_AUTHORITY_INVALID:{opportunity_id}"
            )
        items.append(raw)
    return tuple(items)


def _m1_vacancy_bindings(
    report: Mapping[str, Any],
    *,
    expected_master_document_id: str,
    expected_master_revision_id: str,
    expected_master_content_hash: str,
) -> dict[str, tuple[str, str]]:
    if report.get("schema_version") != 1:
        raise MaterializationFreshnessError("M13_M1_SCHEMA_INVALID")
    if report.get("write_mode") != "READ_ONLY" or report.get("external_write_count") != 0:
        raise MaterializationFreshnessError("M13_M1_WRITE_BOUNDARY_INVALID")
    raw_items = report.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise MaterializationFreshnessError("M13_M1_ITEMS_INVALID")

    output: dict[str, tuple[str, str]] = {}
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise MaterializationFreshnessError("M13_M1_ITEM_INVALID")
        opportunity_id = _required_text(raw, "opportunity_id", code="M13_M1_IDENTITY_INVALID")
        if opportunity_id in output:
            raise MaterializationFreshnessError(f"M13_M1_DUPLICATE_OPPORTUNITY:{opportunity_id}")
        if raw.get("state") != "PLANNED":
            raise MaterializationFreshnessError(f"M13_M1_ITEM_NOT_PLANNED:{opportunity_id}")
        try:
            spec = spec_from_m1_report(raw.get("spec"))
            assert_spec_identity(spec)
            vacancy_id = _required_text(raw, "vacancy_id", code="M13_M1_VACANCY_ID_INVALID")
            if spec.opportunity_id != opportunity_id:
                raise MaterializationFreshnessError(
                    f"M13_M1_SPEC_OPPORTUNITY_MISMATCH:{opportunity_id}"
                )
            if hh_vacancy_id_from_url(spec.vacancy_source_url) != vacancy_id:
                raise MaterializationFreshnessError(
                    f"M13_M1_SPEC_VACANCY_MISMATCH:{opportunity_id}"
                )
        except (M1MaterializationBridgeError, SpecIdentityError, HHVerificationAdapterError) as exc:
            raise MaterializationFreshnessError(
                f"M13_M1_SPEC_BINDING_INVALID:{opportunity_id}:{exc}"
            ) from exc
        if (
            spec.master_doc_id != expected_master_document_id
            or spec.master_revision_id != expected_master_revision_id
            or not _same_master_content_hash(
                spec.master_content_hash,
                expected_master_content_hash,
            )
        ):
            raise MaterializationFreshnessError(
                f"M13_M1_M11_MASTER_BASE_MISMATCH:{opportunity_id}"
            )
        output[opportunity_id] = (vacancy_id, spec.vacancy_source_url)
    return output


def build_materialization_freshness_ledger(
    m11_report: Mapping[str, Any],
    m1_report: Mapping[str, Any],
    verification_evidence: Sequence[HHVerificationEvidence],
) -> tuple[MaterializationFreshnessItem, ...]:
    """Resolve only current vacancy freshness for the accepted effective cohort.

    The function is deliberately narrow. It never treats freshness proof as HH-native
    content identity, inventory/version identity, write-surface proof, read-back proof or
    materialization authority.
    """
    m11_items = _validate_m11_report(m11_report)
    master_document_id = _required_text(
        m11_report,
        "master_document_id",
        code="M13_M11_MASTER_IDENTITY_INVALID",
    )
    master_revision_id = _required_text(
        m11_report,
        "master_revision_id",
        code="M13_M11_MASTER_IDENTITY_INVALID",
    )
    master_content_hash = _required_text(
        m11_report,
        "master_content_hash",
        code="M13_M11_MASTER_IDENTITY_INVALID",
    )
    m1_bindings = _m1_vacancy_bindings(
        m1_report,
        expected_master_document_id=master_document_id,
        expected_master_revision_id=master_revision_id,
        expected_master_content_hash=master_content_hash,
    )
    m11_ids = {
        _required_text(item, "opportunity_id", code="M13_M11_IDENTITY_INVALID")
        for item in m11_items
    }
    if m11_ids != set(m1_bindings):
        raise MaterializationFreshnessError("M13_M1_M11_COHORT_MISMATCH")

    by_vacancy: dict[str, HHVerificationEvidence] = {}
    for evidence in verification_evidence:
        if evidence.vacancy_id in by_vacancy:
            raise MaterializationFreshnessError(
                f"M13_DUPLICATE_CURRENT_EVIDENCE:{evidence.vacancy_id}"
            )
        by_vacancy[evidence.vacancy_id] = evidence

    output: list[MaterializationFreshnessItem] = []
    for opportunity_id in sorted(m11_ids):
        vacancy_id, expected_url = m1_bindings[opportunity_id]
        evidence = by_vacancy.get(vacancy_id)
        blockers: list[MaterializationFreshnessBlocker] = []
        snapshot: HHFreshnessSnapshot | None = None
        vacancy_status = "UNPROVEN"
        checked_at: str | None = None
        evidence_digest: str | None = None

        if evidence is None:
            blockers.append(MaterializationFreshnessBlocker.CURRENT_EVIDENCE_MISSING)
        else:
            vacancy_status = evidence.vacancy_status
            checked_at = evidence.verified_at
            evidence_digest = evidence.evidence_digest
            if evidence.exact_url != expected_url:
                blockers.append(MaterializationFreshnessBlocker.CURRENT_EVIDENCE_URL_MISMATCH)
            if evidence.vacancy_status != "LIVE":
                blockers.append(MaterializationFreshnessBlocker.VACANCY_NOT_LIVE)
            if evidence.verified_at is None or evidence.evidence_digest is None:
                blockers.append(MaterializationFreshnessBlocker.CURRENT_EVIDENCE_INCOMPLETE)
            if not evidence.within_exact_ttl:
                blockers.append(MaterializationFreshnessBlocker.CURRENT_EVIDENCE_EXPIRED)
            if (
                evidence.vacancy_status == "LIVE"
                and evidence.verified_at is not None
                and evidence.evidence_digest is not None
                and (
                    evidence.source_state not in _ALLOWED_CURRENT_SOURCE_STATES
                    or not evidence.has_resume_planning_decision
                )
            ):
                blockers.append(
                    MaterializationFreshnessBlocker.CURRENT_PLANNING_STATE_NOT_PROVEN
                )
            if not blockers:
                snapshot = HHFreshnessSnapshot(
                    vacancy_source_url=evidence.exact_url,
                    checked_at=evidence.verified_at or "",
                    vacancy_status=evidence.vacancy_status,
                    within_materialization_ttl=True,
                    evidence_digest=evidence.evidence_digest or "",
                )

        remaining = list(sorted(_REQUIRED_M11_REMAINING_BLOCKERS))
        if blockers:
            remaining.insert(0, "CURRENT_FRESHNESS_UNPROVEN")
        output.append(
            MaterializationFreshnessItem(
                opportunity_id=opportunity_id,
                current_freshness_state=(
                    "PROVEN_CURRENT" if not blockers else "UNPROVEN_CURRENT"
                ),
                vacancy_status=vacancy_status,
                checked_at=checked_at,
                evidence_digest=evidence_digest,
                blockers=tuple(blockers),
                freshness_snapshot=snapshot,
                remaining_materialization_blockers=tuple(remaining),
                external_write_count=0,
                materialization_authority=False,
            )
        )

    return tuple(output)


__all__ = [
    "M13_FRESHNESS_CONTRACT_REF",
    "MaterializationFreshnessBlocker",
    "MaterializationFreshnessError",
    "MaterializationFreshnessItem",
    "build_materialization_freshness_ledger",
]
