from __future__ import annotations

import pytest

from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationOperation,
    ApplicationChannel,
    Fact,
    MasterSnapshot,
    OperationType,
    OpportunityInput,
)
from resume_adaptation.planner import build_spec
from resume_adaptation.presentation_semantics import (
    PresentationSemanticsError,
    _apply_reorder,
    assess_presentation_projection,
)


def _master() -> MasterSnapshot:
    return MasterSnapshot(
        master_doc_id="master-doc",
        master_revision_id="rev-1",
        master_content_hash="hash-1",
        facts={
            "profile-1": Fact(
                fact_id="profile-1",
                text="Profile one",
                source_locator="p1",
                source_revision="rev-1",
                section_id="PROFILE",
            ),
            "skills-1": Fact(
                fact_id="skills-1",
                text="Skill one",
                source_locator="p2",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
            "skills-2": Fact(
                fact_id="skills-2",
                text="Skill two",
                source_locator="p3",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
            "skills-3": Fact(
                fact_id="skills-3",
                text="Skill three",
                source_locator="p4",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
            "education-1": Fact(
                fact_id="education-1",
                text="Education one",
                source_locator="p5",
                source_revision="rev-1",
                section_id="EDUCATION",
            ),
        },
    )


def _op(
    op_id: str,
    operation_type: OperationType,
    section_id: str,
    fact_refs: tuple[str, ...],
) -> AdaptationOperation:
    return AdaptationOperation(
        op_id=op_id,
        type=operation_type,
        section_id=section_id,
        fact_refs=fact_refs,
        vacancy_requirement_refs=("REQ-1",),
        rationale="Verified relevance",
    )


def _spec(*operations: AdaptationOperation, channel: ApplicationChannel = ApplicationChannel.HEADHUNTER):
    opportunity = OpportunityInput(
        opportunity_id="OPP-TEST",
        vacancy_source_url="https://hh.ru/vacancy/123",
        vacancy_fingerprint="vacancy-fingerprint",
        vacancy_evidence_checked_at="2026-09-14T00:00:00+00:00",
        application_channel=channel,
        source_adaptation_label="light",
    )
    return build_spec(
        opportunity,
        _master(),
        tuple(operations),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def test_select_requires_exact_coverage_authority() -> None:
    spec = _spec(_op("select-1", OperationType.SELECT, "SKILLS", ("skills-2",)))

    with pytest.raises(PresentationSemanticsError, match="M10_COVERAGE_APPROVAL_REQUIRED"):
        assess_presentation_projection(spec, _master(), coverage_approval_bound=False)


def test_select_is_non_destructive_and_only_marks_selected_fact() -> None:
    spec = _spec(_op("select-1", OperationType.SELECT, "SKILLS", ("skills-2",)))

    assessment = assess_presentation_projection(
        spec,
        _master(),
        coverage_approval_bound=True,
    )

    assert assessment.fact_count == len(_master().facts)
    assert assessment.selected_fact_count == 1
    assert assessment.emphasized_fact_count == 0
    assert assessment.reordered_fact_count == 0
    assert assessment.expected_content_hash is None
    assert assessment.materialization_authority is False


def test_emphasize_marks_fact_without_selection_or_reorder() -> None:
    spec = _spec(_op("emph-1", OperationType.EMPHASIZE, "SKILLS", ("skills-1", "skills-3")))

    assessment = assess_presentation_projection(
        spec,
        _master(),
        coverage_approval_bound=False,
    )

    assert assessment.fact_count == len(_master().facts)
    assert assessment.selected_fact_count == 0
    assert assessment.emphasized_fact_count == 2
    assert assessment.reordered_fact_count == 0


def test_reorder_uses_earliest_slot_and_preserves_other_relative_order() -> None:
    master = _master()
    ordered = list(master.facts)

    count = _apply_reorder(
        ordered,
        master,
        "SKILLS",
        ("skills-3", "skills-1"),
    )

    assert count == 2
    assert ordered == [
        "profile-1",
        "skills-3",
        "skills-1",
        "skills-2",
        "education-1",
    ]


def test_reorder_fact_cannot_participate_twice() -> None:
    spec = _spec(
        _op("reorder-1", OperationType.REORDER, "SKILLS", ("skills-2", "skills-1")),
        _op("reorder-2", OperationType.REORDER, "SKILLS", ("skills-2", "skills-3")),
    )

    with pytest.raises(
        PresentationSemanticsError,
        match="M10_REORDER_FACT_OVERLAP_UNRESOLVED",
    ):
        assess_presentation_projection(spec, _master(), coverage_approval_bound=False)


def test_omit_remains_fail_closed_even_with_coverage_approval() -> None:
    spec = _spec(_op("omit-1", OperationType.OMIT, "SKILLS", ("skills-2",)))

    with pytest.raises(PresentationSemanticsError, match="M10_OMIT_SEMANTICS_NOT_ACCEPTED"):
        assess_presentation_projection(spec, _master(), coverage_approval_bound=True)


def test_non_hh_spec_is_rejected() -> None:
    spec = _spec(
        _op("emph-1", OperationType.EMPHASIZE, "SKILLS", ("skills-1",)),
        channel=ApplicationChannel.DIRECT_EMPLOYER,
    )

    with pytest.raises(PresentationSemanticsError, match="M10_REQUIRES_HEADHUNTER_CHANNEL"):
        assess_presentation_projection(spec, _master(), coverage_approval_bound=False)
