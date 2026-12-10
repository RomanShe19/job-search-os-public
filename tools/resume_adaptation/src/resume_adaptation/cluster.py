from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .models import AdaptationDecision, AdaptationSpec
from .variant_resolver import plan_signature


@dataclass(frozen=True)
class ClusterPlanInput:
    opportunity_id: str
    spec: AdaptationSpec
    has_material_or_unknown_gap: bool
    review_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReuseGroup:
    plan_signature: str
    opportunity_ids: tuple[str, ...]
    eligible_for_variant_proposal: bool
    blockers: tuple[str, ...]
    review_reasons: tuple[str, ...]
    requires_human_approval: bool


def build_light_reuse_groups(items: Sequence[ClusterPlanInput]) -> tuple[ReuseGroup, ...]:
    """Group only verified LIGHT plans; never approve or materialize a variant.

    Grouping is conservative: a repeated transformation is merely a proposal
    candidate. Material/unknown gaps block proposal eligibility, and every new
    reusable variant still requires human approval downstream.
    """
    grouped: dict[str, list[ClusterPlanInput]] = {}
    for item in items:
        if item.spec.decision is not AdaptationDecision.LIGHT_ADAPTATION:
            continue
        if item.spec.opportunity_id != item.opportunity_id:
            raise ValueError("cluster input Opportunity ID/spec mismatch")
        grouped.setdefault(plan_signature(item.spec), []).append(item)

    output: list[ReuseGroup] = []
    for signature, members in sorted(grouped.items()):
        ordered = sorted(members, key=lambda item: item.opportunity_id)
        blockers: list[str] = []
        if len(ordered) < 2:
            blockers.append("SINGLETON_TRANSFORMATION")
        if any(item.has_material_or_unknown_gap for item in ordered):
            blockers.append("MATERIAL_OR_UNKNOWN_GAP")

        base_identities = {
            (item.spec.master_revision_id, item.spec.master_content_hash) for item in ordered
        }
        if len(base_identities) != 1:
            blockers.append("MIXED_MASTER_BASE")

        review_reasons = tuple(
            sorted({reason for item in ordered for reason in item.review_reasons})
        )
        eligible = not blockers
        output.append(
            ReuseGroup(
                plan_signature=signature,
                opportunity_ids=tuple(item.opportunity_id for item in ordered),
                eligible_for_variant_proposal=eligible,
                blockers=tuple(blockers),
                review_reasons=review_reasons,
                requires_human_approval=eligible,
            )
        )

    return tuple(output)


__all__ = ["ClusterPlanInput", "ReuseGroup", "build_light_reuse_groups"]
