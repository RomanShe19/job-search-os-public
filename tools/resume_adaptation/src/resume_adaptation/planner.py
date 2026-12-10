from __future__ import annotations

from .errors import PlannerError
from .hashing import stable_hash
from .models import (
    AdaptationDecision,
    AdaptationOperation,
    AdaptationSpec,
    MasterSnapshot,
    OpportunityInput,
    dataclass_to_dict,
)

PLANNER_RUNTIME_VERSION = "resume-adaptation-m1-v5"


def classify_adaptation(source_label: str) -> AdaptationDecision:
    normalized = source_label.strip().casefold()
    if any(token in normalized for token in ("существен", "substantive")):
        return AdaptationDecision.SUBSTANTIVE_ADAPTATION
    if any(token in normalized for token in ("лёгк", "легк", "light")):
        return AdaptationDecision.LIGHT_ADAPTATION
    if normalized in {"master", "master sufficient", "не требуется", "none", "n/a"}:
        return AdaptationDecision.MASTER_SUFFICIENT
    raise PlannerError(f"unsupported adaptation label: {source_label!r}")


def _validate_opportunity(opportunity: OpportunityInput) -> None:
    if not opportunity.opportunity_id.strip():
        raise PlannerError("missing Opportunity ID")
    if not opportunity.vacancy_source_url.strip():
        raise PlannerError(f"{opportunity.opportunity_id}: missing exact vacancy URL")
    if not opportunity.vacancy_fingerprint.strip():
        raise PlannerError(f"{opportunity.opportunity_id}: missing vacancy fingerprint")
    if not opportunity.vacancy_evidence_checked_at.strip():
        raise PlannerError(f"{opportunity.opportunity_id}: missing vacancy evidence timestamp")


def build_spec(
    opportunity: OpportunityInput,
    master: MasterSnapshot,
    operations: tuple[AdaptationOperation, ...] = (),
    *,
    decision: AdaptationDecision | None = None,
) -> AdaptationSpec:
    """Build the immutable semantic spec for one opportunity.

    ``source_adaptation_label`` remains an upstream planning input. Once the
    constrained semantic planner has produced a reviewed three-way decision,
    callers must pass that decision explicitly so the spec cannot silently
    revert to the older source label.
    """
    _validate_opportunity(opportunity)
    resolved_decision = decision or classify_adaptation(opportunity.source_adaptation_label)

    # Semantic transformation identity deliberately excludes delivery channel,
    # source URL, and checked_at. Those are provenance/materialization metadata.
    # The same accepted vacancy evidence and operations should have one semantic
    # spec even when the same opportunity is reachable through multiple channels.
    semantic_core = {
        "schema_version": 1,
        "opportunity_id": opportunity.opportunity_id,
        "vacancy_fingerprint": opportunity.vacancy_fingerprint,
        "master_doc_id": master.master_doc_id,
        "master_revision_id": master.master_revision_id,
        "master_content_hash": master.master_content_hash,
        "decision": resolved_decision.value,
        "operations": dataclass_to_dict(operations),
        "vacancy_protected_terms": list(opportunity.vacancy_protected_terms),
        "planner_runtime_version": PLANNER_RUNTIME_VERSION,
    }
    digest = stable_hash(semantic_core)
    return AdaptationSpec(
        schema_version=1,
        spec_id=f"RAS-{opportunity.opportunity_id}-{digest[:12]}",
        opportunity_id=opportunity.opportunity_id,
        vacancy_fingerprint=opportunity.vacancy_fingerprint,
        vacancy_source_url=opportunity.vacancy_source_url,
        vacancy_evidence_checked_at=opportunity.vacancy_evidence_checked_at,
        application_channel=opportunity.application_channel,
        master_doc_id=master.master_doc_id,
        master_revision_id=master.master_revision_id,
        master_content_hash=master.master_content_hash,
        decision=resolved_decision,
        operations=operations,
        vacancy_protected_terms=opportunity.vacancy_protected_terms,
        planner_runtime_version=PLANNER_RUNTIME_VERSION,
        spec_hash=digest,
    )
