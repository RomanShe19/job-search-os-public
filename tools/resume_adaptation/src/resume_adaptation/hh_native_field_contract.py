from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .models import AdaptationSpec, ApplicationChannel, MasterSnapshot
from .spec_identity import SpecIdentityError, assert_spec_identity
from .verifier import verify_spec

HH_NATIVE_FIELD_CONTRACT_REF = "hh-native-field-ownership-v1"


class HHNativeFieldContractError(ValueError):
    """An HH-native field ownership assessment cannot be derived safely."""


class HHFieldFamily(StrEnum):
    WORK_EXPERIENCE = "WORK_EXPERIENCE"
    EDUCATION = "EDUCATION"
    LANGUAGES = "LANGUAGES"
    SKILLS = "SKILLS"
    UNRESOLVED = "UNRESOLVED"


class HHFieldOwnership(StrEnum):
    PROFILE_SHARED_WITH_RESUME_VISIBILITY = "PROFILE_SHARED_WITH_RESUME_VISIBILITY"
    PROFILE_SHARED = "PROFILE_SHARED"
    RESUME_LOCAL_OR_OVERRIDE = "RESUME_LOCAL_OR_OVERRIDE"
    UNRESOLVED = "UNRESOLVED"


class HHNativeFieldBlocker(StrEnum):
    SHARED_PROFILE_ISOLATION_REQUIRED = "SHARED_PROFILE_ISOLATION_REQUIRED"
    HH_FIELD_TARGET_UNRESOLVED = "HH_FIELD_TARGET_UNRESOLVED"
    HH_FIELD_KEY_UNPROVEN = "HH_FIELD_KEY_UNPROVEN"
    HH_WRITE_SURFACE_UNPROVEN = "HH_WRITE_SURFACE_UNPROVEN"
    HH_NATIVE_CONTENT_IDENTITY_UNPROVEN = "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN"


@dataclass(frozen=True)
class HHSectionFieldAssessment:
    section_id: str
    field_family: HHFieldFamily
    ownership: HHFieldOwnership
    blockers: tuple[HHNativeFieldBlocker, ...]


@dataclass(frozen=True)
class HHOperationFieldAssessment:
    op_id: str
    section_id: str
    field_family: HHFieldFamily
    ownership: HHFieldOwnership
    blockers: tuple[HHNativeFieldBlocker, ...]


@dataclass(frozen=True)
class HHNativeFieldAssessment:
    schema_version: int
    source_contract_ref: str
    opportunity_id: str
    spec_id: str
    section_count: int
    sections: tuple[HHSectionFieldAssessment, ...]
    operation_count: int
    operations: tuple[HHOperationFieldAssessment, ...]
    blockers: tuple[HHNativeFieldBlocker, ...]
    expected_content_hash: str | None = None
    external_write_count: int = 0
    materialization_authority: bool = False

    @property
    def isolation_ready(self) -> bool:
        return not self.blockers


_SECTION_MAPPING: dict[str, tuple[HHFieldFamily, HHFieldOwnership]] = {
    "EXPERIENCE": (
        HHFieldFamily.WORK_EXPERIENCE,
        HHFieldOwnership.PROFILE_SHARED_WITH_RESUME_VISIBILITY,
    ),
    "EDUCATION": (
        HHFieldFamily.EDUCATION,
        HHFieldOwnership.PROFILE_SHARED_WITH_RESUME_VISIBILITY,
    ),
    "LANGUAGES": (
        HHFieldFamily.LANGUAGES,
        HHFieldOwnership.PROFILE_SHARED,
    ),
    "SKILLS": (
        HHFieldFamily.SKILLS,
        HHFieldOwnership.RESUME_LOCAL_OR_OVERRIDE,
    ),
}

_SHARED_OWNERSHIP = {
    HHFieldOwnership.PROFILE_SHARED_WITH_RESUME_VISIBILITY,
    HHFieldOwnership.PROFILE_SHARED,
}


def _section_assessment(section_id: str) -> HHSectionFieldAssessment:
    mapped = _SECTION_MAPPING.get(section_id)
    if mapped is None:
        return HHSectionFieldAssessment(
            section_id=section_id,
            field_family=HHFieldFamily.UNRESOLVED,
            ownership=HHFieldOwnership.UNRESOLVED,
            blockers=(HHNativeFieldBlocker.HH_FIELD_TARGET_UNRESOLVED,),
        )
    field_family, ownership = mapped
    return HHSectionFieldAssessment(
        section_id=section_id,
        field_family=field_family,
        ownership=ownership,
        blockers=(HHNativeFieldBlocker.HH_FIELD_KEY_UNPROVEN,),
    )


def _operation_assessment(op_id: str, section_id: str) -> HHOperationFieldAssessment:
    section = _section_assessment(section_id)
    blockers = list(section.blockers)
    if section.ownership in _SHARED_OWNERSHIP:
        blockers.insert(0, HHNativeFieldBlocker.SHARED_PROFILE_ISOLATION_REQUIRED)
    return HHOperationFieldAssessment(
        op_id=op_id,
        section_id=section_id,
        field_family=section.field_family,
        ownership=section.ownership,
        blockers=tuple(blockers),
    )


def _baseline_sections(master: MasterSnapshot) -> tuple[HHSectionFieldAssessment, ...]:
    section_ids: list[str] = []
    for fact in master.facts.values():
        section_id = fact.section_id
        if section_id.endswith("_HEADING"):
            continue
        if section_id not in section_ids:
            section_ids.append(section_id)
    return tuple(_section_assessment(section_id) for section_id in section_ids)


def assess_hh_native_field_contract(
    spec: AdaptationSpec,
    master: MasterSnapshot,
) -> HHNativeFieldAssessment:
    """Assess HH conceptual field ownership without inferring write or field-key semantics."""
    if spec.application_channel is not ApplicationChannel.HEADHUNTER:
        raise HHNativeFieldContractError("HH_FIELD_CONTRACT_REQUIRES_HEADHUNTER_CHANNEL")
    try:
        assert_spec_identity(spec)
    except SpecIdentityError as exc:
        raise HHNativeFieldContractError(f"HH_FIELD_SPEC_IDENTITY_FAILED:{exc}") from exc

    verification = verify_spec(spec, master)
    if not verification.passed:
        raise HHNativeFieldContractError(
            "HH_FIELD_SPEC_VERIFICATION_FAILED:" + ",".join(verification.errors)
        )

    sections = _baseline_sections(master)
    operations = tuple(
        _operation_assessment(operation.op_id, operation.section_id)
        for operation in spec.operations
    )
    aggregate: list[HHNativeFieldBlocker] = []
    for section in sections:
        aggregate.extend(section.blockers)
    for operation in operations:
        aggregate.extend(operation.blockers)
    aggregate.extend(
        (
            HHNativeFieldBlocker.HH_WRITE_SURFACE_UNPROVEN,
            HHNativeFieldBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN,
        )
    )

    return HHNativeFieldAssessment(
        schema_version=1,
        source_contract_ref=HH_NATIVE_FIELD_CONTRACT_REF,
        opportunity_id=spec.opportunity_id,
        spec_id=spec.spec_id,
        section_count=len(sections),
        sections=sections,
        operation_count=len(operations),
        operations=operations,
        blockers=tuple(dict.fromkeys(aggregate)),
        expected_content_hash=None,
        external_write_count=0,
        materialization_authority=False,
    )


__all__ = [
    "HH_NATIVE_FIELD_CONTRACT_REF",
    "HHFieldFamily",
    "HHFieldOwnership",
    "HHNativeFieldAssessment",
    "HHNativeFieldBlocker",
    "HHNativeFieldContractError",
    "HHOperationFieldAssessment",
    "HHSectionFieldAssessment",
    "assess_hh_native_field_contract",
]
