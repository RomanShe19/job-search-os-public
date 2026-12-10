from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class AdaptationDecision(StrEnum):
    MASTER_SUFFICIENT = "MASTER_SUFFICIENT"
    LIGHT_ADAPTATION = "LIGHT_ADAPTATION"
    SUBSTANTIVE_ADAPTATION = "SUBSTANTIVE_ADAPTATION"


class OperationType(StrEnum):
    SELECT = "SELECT"
    OMIT = "OMIT"
    REORDER = "REORDER"
    EMPHASIZE = "EMPHASIZE"
    PARAPHRASE_WITHIN_FACT = "PARAPHRASE_WITHIN_FACT"


class ApplicationChannel(StrEnum):
    HEADHUNTER = "HEADHUNTER"
    DIRECT_EMPLOYER = "DIRECT_EMPLOYER"
    OTHER_PORTAL = "OTHER_PORTAL"


class DirectDeliveryMode(StrEnum):
    FILE_ONLY = "FILE_ONLY"
    LINK_ONLY = "LINK_ONLY"
    FILE_AND_LINK = "FILE_AND_LINK"
    FILE_OR_LINK = "FILE_OR_LINK"


class MaterializationArtifact(StrEnum):
    HH_NATIVE_RESUME_FORK = "HH_NATIVE_RESUME_FORK"
    RESUME_LINK = "RESUME_LINK"
    PDF = "PDF"
    DOCX = "DOCX"


@dataclass(frozen=True)
class Fact:
    fact_id: str
    text: str
    source_locator: str
    source_revision: str
    section_id: str = "UNSPECIFIED"
    employers: tuple[str, ...] = ()
    dates: tuple[str, ...] = ()
    metrics: tuple[str, ...] = ()
    technologies: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()

    @property
    def protected_terms(self) -> tuple[str, ...]:
        return self.employers + self.dates + self.metrics + self.technologies + self.domains


@dataclass(frozen=True)
class MasterSnapshot:
    master_doc_id: str
    master_revision_id: str
    master_content_hash: str
    facts: dict[str, Fact]

    def fact(self, fact_id: str) -> Fact | None:
        return self.facts.get(fact_id)


@dataclass(frozen=True)
class AdaptationOperation:
    op_id: str
    type: OperationType
    section_id: str
    fact_refs: tuple[str, ...]
    vacancy_requirement_refs: tuple[str, ...] = ()
    rationale: str = ""
    proposed_text: str | None = None


@dataclass(frozen=True)
class DirectDeliveryMechanics:
    mode: DirectDeliveryMode
    accepted_file_formats: tuple[str, ...] = ()
    preferred_delivery: str | None = None


@dataclass(frozen=True)
class OpportunityInput:
    opportunity_id: str
    vacancy_source_url: str
    vacancy_fingerprint: str
    vacancy_evidence_checked_at: str
    application_channel: ApplicationChannel
    source_adaptation_label: str
    vacancy_protected_terms: tuple[str, ...] = ()
    direct_delivery: DirectDeliveryMechanics | None = None


@dataclass(frozen=True)
class PipelineOpportunityRecord:
    row_number: int
    company: str
    vacancy_title: str
    source: str
    source_class: str
    vacancy_url: str
    checked_at: str
    vacancy_status: str
    fit_decision: str
    readiness: str
    adaptation_label: str
    resume_version: str
    stage: str
    opportunity_id: str
    priority: str
    application_channel: ApplicationChannel
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True)
class AdaptationSpec:
    schema_version: int
    spec_id: str
    opportunity_id: str
    vacancy_fingerprint: str
    vacancy_source_url: str
    vacancy_evidence_checked_at: str
    application_channel: ApplicationChannel
    master_doc_id: str
    master_revision_id: str
    master_content_hash: str
    decision: AdaptationDecision
    operations: tuple[AdaptationOperation, ...]
    vacancy_protected_terms: tuple[str, ...]
    planner_runtime_version: str
    spec_hash: str


@dataclass(frozen=True)
class MaterializationPlan:
    application_channel: ApplicationChannel
    artifacts: tuple[MaterializationArtifact, ...]
    requires_channel_native_fork: bool
    requires_external_document: bool
    requires_freshness_check: bool
    note: str


@dataclass(frozen=True)
class VerificationResult:
    passed: bool
    errors: tuple[str, ...] = ()
    review_reasons: tuple[str, ...] = ()

    @property
    def requires_human_review(self) -> bool:
        return bool(self.review_reasons)


def dataclass_to_dict(value: Any) -> Any:
    if isinstance(value, StrEnum):
        return value.value
    if hasattr(value, "__dataclass_fields__"):
        return {
            key: dataclass_to_dict(getattr(value, key))
            for key in value.__dataclass_fields__
        }
    if isinstance(value, dict):
        return {key: dataclass_to_dict(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [dataclass_to_dict(item) for item in value]
    return value
