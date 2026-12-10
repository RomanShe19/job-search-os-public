from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import Sequence

from .channel import CurrentSourceOfTruth, assert_current_application_route
from .errors import ChannelRoutingError
from .materialization_intent import (
    HHFreshnessSnapshot,
    HHMaterializationAction,
    HHMaterializationBlocker,
    HHMaterializationIntent,
    HHResumeInventoryItem,
    HumanGateSnapshot,
    build_hh_materialization_intent,
)
from .models import AdaptationSpec, ApplicationChannel


class MaterializationDryRunError(ValueError):
    """The zero-write materialization intent dry-run failed closed."""


@dataclass(frozen=True)
class MaterializationDryRunCandidate:
    spec: AdaptationSpec
    plan_signature: str
    expected_content_hash: str | None
    freshness: HHFreshnessSnapshot
    inventory: tuple[HHResumeInventoryItem, ...] = ()
    human_gates: HumanGateSnapshot = HumanGateSnapshot()
    variant_ref: str | None = None
    patch_hash: str | None = None
    coverage_review_required: bool = False
    reusable_variant_requested: bool = False
    current_source: CurrentSourceOfTruth | None = None
    existing_application_channels: tuple[ApplicationChannel, ...] = ()
    cross_post_reconciled: bool = False


@dataclass(frozen=True)
class MaterializationDryRunItem:
    opportunity_id: str
    spec_id: str
    action: HHMaterializationAction
    blockers: tuple[HHMaterializationBlocker, ...]
    artifact_identity_key: str
    idempotency_key: str
    selected_hh_resume_id: str | None
    requires_hh_write: bool


@dataclass(frozen=True)
class MaterializationDryRunReport:
    schema_version: int
    write_mode: str
    external_write_count: int
    candidate_count: int
    summary: dict[str, int]
    items: tuple[MaterializationDryRunItem, ...]


def _current_source(candidate: MaterializationDryRunCandidate) -> CurrentSourceOfTruth:
    current = candidate.current_source
    if current is not None:
        if current.exact_url.strip() != candidate.freshness.vacancy_source_url.strip():
            raise MaterializationDryRunError(
                f"CURRENT_SOURCE_FRESHNESS_URL_MISMATCH:{candidate.spec.opportunity_id}"
            )
        return current
    return CurrentSourceOfTruth(
        source="",
        source_class="",
        exact_url=candidate.freshness.vacancy_source_url,
    )


def run_hh_materialization_intent_dry_run(
    candidates: Sequence[MaterializationDryRunCandidate],
    *,
    current_master_revision_id: str,
    current_master_content_hash: str,
    renderer_version: str,
    template_version: str,
    max_candidates: int = 100,
) -> MaterializationDryRunReport:
    if max_candidates <= 0:
        raise MaterializationDryRunError("MATERIALIZATION_DRY_RUN_MAX_CANDIDATES_INVALID")
    if len(candidates) > max_candidates:
        raise MaterializationDryRunError(
            f"MATERIALIZATION_DRY_RUN_CANDIDATE_LIMIT_EXCEEDED:{len(candidates)}>{max_candidates}"
        )

    opportunity_ids = [item.spec.opportunity_id for item in candidates]
    duplicate_opportunities = sorted(
        value for value, count in Counter(opportunity_ids).items() if count > 1
    )
    if duplicate_opportunities:
        raise MaterializationDryRunError(
            "MATERIALIZATION_DRY_RUN_DUPLICATE_OPPORTUNITY_ID:"
            + ",".join(duplicate_opportunities)
        )

    spec_ids = [item.spec.spec_id for item in candidates]
    duplicate_specs = sorted(value for value, count in Counter(spec_ids).items() if count > 1)
    if duplicate_specs:
        raise MaterializationDryRunError(
            "MATERIALIZATION_DRY_RUN_DUPLICATE_SPEC_ID:" + ",".join(duplicate_specs)
        )

    intents: list[HHMaterializationIntent] = []
    for candidate in sorted(candidates, key=lambda item: item.spec.opportunity_id):
        current_source = _current_source(candidate)
        try:
            current_channel = assert_current_application_route(
                current_source,
                expected_channel=ApplicationChannel.HEADHUNTER,
                existing_application_channels=candidate.existing_application_channels,
                cross_post_reconciled=candidate.cross_post_reconciled,
            )
        except ChannelRoutingError as exc:
            raise MaterializationDryRunError(
                f"CURRENT_SOURCE_ROUTE_BLOCKED:{candidate.spec.opportunity_id}:{exc}"
            ) from exc
        execution_spec = replace(
            candidate.spec,
            vacancy_source_url=current_source.exact_url.strip(),
            vacancy_evidence_checked_at=candidate.freshness.checked_at,
            application_channel=current_channel,
        )
        intents.append(
            build_hh_materialization_intent(
                execution_spec,
                plan_signature=candidate.plan_signature,
                expected_content_hash=candidate.expected_content_hash,
                freshness=candidate.freshness,
                inventory=candidate.inventory,
                human_gates=candidate.human_gates,
                current_master_revision_id=current_master_revision_id,
                current_master_content_hash=current_master_content_hash,
                renderer_version=renderer_version,
                template_version=template_version,
                variant_ref=candidate.variant_ref,
                patch_hash=candidate.patch_hash,
                coverage_review_required=candidate.coverage_review_required,
                reusable_variant_requested=candidate.reusable_variant_requested,
            )
        )

    action_counts = Counter(intent.action.value for intent in intents)
    blocker_counts = Counter(blocker.value for intent in intents for blocker in intent.blockers)
    summary = {
        "blocked": action_counts.get(HHMaterializationAction.BLOCKED.value, 0),
        "reuse_existing": action_counts.get(HHMaterializationAction.REUSE_EXISTING.value, 0),
        "create_required": action_counts.get(HHMaterializationAction.CREATE_REQUIRED.value, 0),
        **{
            f"blocker_{name.lower()}": count
            for name, count in sorted(blocker_counts.items())
        },
    }

    return MaterializationDryRunReport(
        schema_version=1,
        write_mode="READ_ONLY",
        external_write_count=0,
        candidate_count=len(intents),
        summary=summary,
        items=tuple(
            MaterializationDryRunItem(
                opportunity_id=intent.opportunity_id,
                spec_id=intent.spec_id,
                action=intent.action,
                blockers=intent.blockers,
                artifact_identity_key=intent.artifact_identity_key,
                idempotency_key=intent.idempotency_key,
                selected_hh_resume_id=intent.selected_hh_resume_id,
                requires_hh_write=intent.requires_hh_write,
            )
            for intent in intents
        ),
    )


__all__ = [
    "MaterializationDryRunCandidate",
    "MaterializationDryRunError",
    "MaterializationDryRunItem",
    "MaterializationDryRunReport",
    "run_hh_materialization_intent_dry_run",
]
