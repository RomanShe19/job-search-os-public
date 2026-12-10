from dataclasses import replace

from resume_adaptation.cluster import ClusterPlanInput, build_light_reuse_groups
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationOperation,
    ApplicationChannel,
    MasterSnapshot,
    OperationType,
    OpportunityInput,
)
from resume_adaptation.planner import build_spec


def _master(revision: str = "rev-1", content_hash: str = "sha256:master") -> MasterSnapshot:
    return MasterSnapshot("doc-1", revision, content_hash, {})


def _opportunity(opportunity_id: str, vacancy_id: str) -> OpportunityInput:
    return OpportunityInput(
        opportunity_id=opportunity_id,
        vacancy_source_url=f"https://hh.ru/vacancy/{vacancy_id}",
        vacancy_fingerprint=f"sha256:{vacancy_id}",
        vacancy_evidence_checked_at="2026-09-10T09:00:00+03:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )


def _operation(order: tuple[str, ...] = ("FACT-A",)) -> AdaptationOperation:
    return AdaptationOperation(
        op_id="OP-1",
        type=OperationType.EMPHASIZE,
        section_id="EXPERIENCE",
        fact_refs=order,
        vacancy_requirement_refs=("REQ-1",),
        rationale="Relevant evidence",
    )


def _input(
    opportunity_id: str,
    vacancy_id: str,
    *,
    gap: bool = False,
    master: MasterSnapshot | None = None,
) -> ClusterPlanInput:
    base = master or _master()
    spec = build_spec(
        _opportunity(opportunity_id, vacancy_id),
        base,
        (_operation(),),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )
    return ClusterPlanInput(
        opportunity_id=opportunity_id,
        spec=spec,
        has_material_or_unknown_gap=gap,
        review_reasons=("CONTENT_COVERAGE_REVIEW",),
    )


def test_repeated_verified_light_transformation_is_only_variant_proposal() -> None:
    groups = build_light_reuse_groups((_input("OPP-1", "1"), _input("OPP-2", "2")))
    assert len(groups) == 1
    group = groups[0]
    assert group.opportunity_ids == ("OPP-1", "OPP-2")
    assert group.eligible_for_variant_proposal is True
    assert group.requires_human_approval is True
    assert group.review_reasons == ("CONTENT_COVERAGE_REVIEW",)


def test_singleton_is_not_reusable_variant_candidate() -> None:
    group = build_light_reuse_groups((_input("OPP-1", "1"),))[0]
    assert group.eligible_for_variant_proposal is False
    assert "SINGLETON_TRANSFORMATION" in group.blockers


def test_material_or_unknown_gap_blocks_reuse_proposal() -> None:
    group = build_light_reuse_groups(
        (_input("OPP-1", "1"), _input("OPP-2", "2", gap=True))
    )[0]
    assert group.eligible_for_variant_proposal is False
    assert "MATERIAL_OR_UNKNOWN_GAP" in group.blockers


def test_non_light_decisions_are_never_clustered_as_reusable_variants() -> None:
    item = _input("OPP-1", "1")
    substantive = replace(
        item,
        spec=replace(item.spec, decision=AdaptationDecision.SUBSTANTIVE_ADAPTATION),
    )
    assert build_light_reuse_groups((substantive,)) == ()


def test_mixed_master_base_is_never_reuse_eligible_even_under_forced_same_signature() -> None:
    # The production signature is master-sensitive, so this case normally splits
    # before grouping. This assertion guards that separate masters do not become
    # eligible accidentally if a future signature implementation is relaxed.
    first = _input("OPP-1", "1")
    second = _input("OPP-2", "2", master=_master("rev-2", "sha256:master-2"))
    groups = build_light_reuse_groups((first, second))
    assert len(groups) == 2
    assert all(group.eligible_for_variant_proposal is False for group in groups)
