from __future__ import annotations

from dataclasses import replace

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
from resume_adaptation.render_contract import (
    HHRenderContractBlocker,
    HHRenderContractError,
    assess_hh_render_contract,
)


def _master() -> MasterSnapshot:
    facts = {
        "profile-heading": Fact(
            fact_id="profile-heading",
            text="Профессиональный профиль",
            source_locator="gdoc:test:1",
            source_revision="rev-1",
            section_id="PROFILE_HEADING",
        ),
        "profile-a": Fact(
            fact_id="profile-a",
            text="Delivery Manager",
            source_locator="gdoc:test:2",
            source_revision="rev-1",
            section_id="PROFILE",
        ),
        "profile-b": Fact(
            fact_id="profile-b",
            text="Process automation",
            source_locator="gdoc:test:3",
            source_revision="rev-1",
            section_id="PROFILE",
        ),
    }
    return MasterSnapshot(
        master_doc_id="master-doc",
        master_revision_id="rev-1",
        master_content_hash="master-hash",
        facts=facts,
    )


def _operation(
    operation_type: OperationType,
    refs: tuple[str, ...],
    *,
    proposed_text: str | None = None,
    op_id: str = "op-1",
) -> AdaptationOperation:
    return AdaptationOperation(
        op_id=op_id,
        type=operation_type,
        section_id="PROFILE",
        fact_refs=refs,
        vacancy_requirement_refs=("req-1",),
        proposed_text=proposed_text,
    )


def _spec(
    *,
    decision: AdaptationDecision = AdaptationDecision.LIGHT_ADAPTATION,
    operations: tuple[AdaptationOperation, ...],
    channel: ApplicationChannel = ApplicationChannel.HEADHUNTER,
):
    opportunity = OpportunityInput(
        opportunity_id="OPP-0001",
        vacancy_source_url="https://hh.ru/vacancy/1",
        vacancy_fingerprint="vacancy-hash",
        vacancy_evidence_checked_at="2026-09-11T00:00:00+00:00",
        application_channel=channel,
        source_adaptation_label="LIGHT",
    )
    return build_spec(
        opportunity,
        _master(),
        operations,
        decision=decision,
    )


def test_master_sufficient_gets_projection_but_not_hh_content_identity() -> None:
    assessment = assess_hh_render_contract(
        _spec(decision=AdaptationDecision.MASTER_SUFFICIENT, operations=()),
        _master(),
    )

    assert assessment.render_input_hash.startswith("sha256:")
    assert assessment.canonical_projection_hash is not None
    assert assessment.expected_content_hash is None
    assert assessment.blockers == (
        HHRenderContractBlocker.HH_NATIVE_FIELD_MAPPING_UNRESOLVED,
    )
    assert assessment.canonical_projection_resolved is True
    assert assessment.channel_content_identity_ready is False
    assert assessment.external_write_count == 0
    assert assessment.materialization_authority is False


def test_emphasize_fails_closed_instead_of_inventing_presentation_semantics() -> None:
    assessment = assess_hh_render_contract(
        _spec(operations=(_operation(OperationType.EMPHASIZE, ("profile-a",)),)),
        _master(),
    )

    assert assessment.canonical_projection_hash is None
    assert assessment.blockers == (
        HHRenderContractBlocker.EMPHASIS_PRESENTATION_UNRESOLVED,
        HHRenderContractBlocker.HH_NATIVE_FIELD_MAPPING_UNRESOLVED,
    )


def test_select_and_reorder_have_distinct_machine_blockers() -> None:
    select = assess_hh_render_contract(
        _spec(operations=(_operation(OperationType.SELECT, ("profile-a",)),)),
        _master(),
    )
    reorder = assess_hh_render_contract(
        _spec(
            operations=(
                _operation(OperationType.REORDER, ("profile-b", "profile-a")),
            )
        ),
        _master(),
    )

    assert HHRenderContractBlocker.SELECT_SCOPE_UNRESOLVED in select.blockers
    assert HHRenderContractBlocker.REORDER_PLACEMENT_UNRESOLVED in reorder.blockers
    assert select.canonical_projection_hash is None
    assert reorder.canonical_projection_hash is None


def test_exact_omit_has_deterministic_projection_but_still_no_hh_mapping() -> None:
    assessment = assess_hh_render_contract(
        _spec(operations=(_operation(OperationType.OMIT, ("profile-b",)),)),
        _master(),
    )
    repeat = assess_hh_render_contract(
        _spec(operations=(_operation(OperationType.OMIT, ("profile-b",)),)),
        _master(),
    )

    assert assessment.canonical_projection_hash is not None
    assert assessment.canonical_projection_hash == repeat.canonical_projection_hash
    assert assessment.blockers == (
        HHRenderContractBlocker.HH_NATIVE_FIELD_MAPPING_UNRESOLVED,
    )
    assert assessment.expected_content_hash is None


def test_single_fact_paraphrase_projection_is_deterministic_but_not_promoted() -> None:
    operation = _operation(
        OperationType.PARAPHRASE_WITHIN_FACT,
        ("profile-a",),
        proposed_text="Delivery Manager",
    )
    assessment = assess_hh_render_contract(_spec(operations=(operation,)), _master())

    assert assessment.canonical_projection_hash is not None
    assert assessment.expected_content_hash is None
    assert assessment.blockers == (
        HHRenderContractBlocker.HH_NATIVE_FIELD_MAPPING_UNRESOLVED,
    )


def test_multi_fact_paraphrase_fails_closed_on_scope() -> None:
    operation = _operation(
        OperationType.PARAPHRASE_WITHIN_FACT,
        ("profile-a", "profile-b"),
        proposed_text="Delivery Manager and process automation",
    )
    assessment = assess_hh_render_contract(_spec(operations=(operation,)), _master())

    assert assessment.canonical_projection_hash is None
    assert HHRenderContractBlocker.PARAPHRASE_MULTI_FACT_SCOPE_UNRESOLVED in assessment.blockers


def test_overlapping_content_mutations_fail_closed() -> None:
    operations = (
        _operation(OperationType.OMIT, ("profile-a",), op_id="omit"),
        _operation(
            OperationType.PARAPHRASE_WITHIN_FACT,
            ("profile-a",),
            proposed_text="Delivery Manager",
            op_id="paraphrase",
        ),
    )
    assessment = assess_hh_render_contract(_spec(operations=operations), _master())

    assert assessment.canonical_projection_hash is None
    assert HHRenderContractBlocker.CONTENT_OPERATION_COMPOSITION_UNRESOLVED in assessment.blockers


def test_render_input_hash_binds_explicit_master_fact_order() -> None:
    master = _master()
    reversed_master = MasterSnapshot(
        master_doc_id=master.master_doc_id,
        master_revision_id=master.master_revision_id,
        master_content_hash=master.master_content_hash,
        facts=dict(reversed(tuple(master.facts.items()))),
    )
    spec = _spec(decision=AdaptationDecision.MASTER_SUFFICIENT, operations=())

    first = assess_hh_render_contract(spec, master)
    second = assess_hh_render_contract(spec, reversed_master)

    assert first.render_input_hash != second.render_input_hash
    assert first.canonical_projection_hash != second.canonical_projection_hash


def test_contract_rejects_tampered_immutable_spec_identity() -> None:
    spec = _spec(decision=AdaptationDecision.MASTER_SUFFICIENT, operations=())
    tampered = replace(spec, spec_hash="0" * 64)

    with pytest.raises(HHRenderContractError, match="HH_RENDER_SPEC_IDENTITY_FAILED"):
        assess_hh_render_contract(tampered, _master())


def test_non_hh_and_stale_master_fail_before_projection() -> None:
    with pytest.raises(HHRenderContractError, match="REQUIRES_HEADHUNTER_CHANNEL"):
        assess_hh_render_contract(
            _spec(
                decision=AdaptationDecision.MASTER_SUFFICIENT,
                operations=(),
                channel=ApplicationChannel.DIRECT_EMPLOYER,
            ),
            _master(),
        )

    master = _master()
    stale_master = MasterSnapshot(
        master_doc_id=master.master_doc_id,
        master_revision_id=master.master_revision_id,
        master_content_hash="stale-hash",
        facts=master.facts,
    )
    with pytest.raises(HHRenderContractError, match="SPEC_VERIFICATION_FAILED"):
        assess_hh_render_contract(
            _spec(decision=AdaptationDecision.MASTER_SUFFICIENT, operations=()),
            stale_master,
        )
