from __future__ import annotations

import pytest

from resume_adaptation.materialization_intent import (
    HHFreshnessSnapshot,
    HHMaterializationAction,
    HumanGateSnapshot,
    build_hh_materialization_intent,
)
from resume_adaptation.materialization_state import (
    MaterializationExecutionState,
    MaterializationStateError,
    initial_state_for_intent,
    state_after_inventory_resolution,
    transition_materialization_state,
)
from resume_adaptation.models import AdaptationDecision, AdaptationSpec, ApplicationChannel


def _spec() -> AdaptationSpec:
    return AdaptationSpec(
        schema_version=1,
        spec_id="RAS-OPP-0042-abc",
        opportunity_id="OPP-0042",
        vacancy_fingerprint="sha256:vacancy",
        vacancy_source_url="https://hh.ru/vacancy/42",
        vacancy_evidence_checked_at="2026-09-11T08:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        master_doc_id="master-doc",
        master_revision_id="master-rev-1",
        master_content_hash="sha256:master",
        decision=AdaptationDecision.LIGHT_ADAPTATION,
        operations=(),
        vacancy_protected_terms=(),
        planner_runtime_version="planner-v1",
        spec_hash="sha256:spec",
    )


def _intent(*, fresh: bool):
    return build_hh_materialization_intent(
        _spec(),
        plan_signature="plan-signature",
        expected_content_hash="sha256:content",
        freshness=HHFreshnessSnapshot(
            vacancy_source_url="https://hh.ru/vacancy/42",
            checked_at="2026-09-11T08:30:00+00:00",
            vacancy_status="LIVE",
            within_materialization_ttl=fresh,
            evidence_digest="sha256:freshness",
        ),
        inventory=(),
        human_gates=HumanGateSnapshot(),
        current_master_revision_id="master-rev-1",
        current_master_content_hash="sha256:master",
        renderer_version="renderer-v1",
        template_version="template-v1",
    )


def test_blocked_intent_maps_to_generic_precondition_blocked_state() -> None:
    intent = _intent(fresh=False)
    assert intent.action is HHMaterializationAction.BLOCKED
    assert initial_state_for_intent(intent) is MaterializationExecutionState.PRECONDITION_BLOCKED


def test_create_intent_maps_to_write_required_after_inventory_resolution() -> None:
    intent = _intent(fresh=True)
    assert initial_state_for_intent(intent) is MaterializationExecutionState.PRECONDITIONS_VERIFIED
    assert state_after_inventory_resolution(intent) is MaterializationExecutionState.WRITE_REQUIRED


def test_write_path_requires_readback_before_provenance() -> None:
    transition_materialization_state(
        MaterializationExecutionState.WRITE_REQUIRED,
        MaterializationExecutionState.WRITE_EXECUTED,
        reason="future authenticated materializer reported completion",
    )
    with pytest.raises(MaterializationStateError, match="TRANSITION_INVALID"):
        transition_materialization_state(
            MaterializationExecutionState.WRITE_EXECUTED,
            MaterializationExecutionState.PROVENANCE_CAPTURED,
            reason="skip readback",
        )
    transition_materialization_state(
        MaterializationExecutionState.WRITE_EXECUTED,
        MaterializationExecutionState.READBACK_VERIFIED,
        reason="future exact readback verified",
    )
    transition_materialization_state(
        MaterializationExecutionState.READBACK_VERIFIED,
        MaterializationExecutionState.PROVENANCE_CAPTURED,
        reason="exact version provenance captured",
    )


def test_pipeline_link_intent_cannot_precede_provenance() -> None:
    with pytest.raises(MaterializationStateError, match="TRANSITION_INVALID"):
        transition_materialization_state(
            MaterializationExecutionState.READBACK_VERIFIED,
            MaterializationExecutionState.PIPELINE_LINK_INTENT_READY,
            reason="attempt to skip provenance",
        )


def test_terminal_blocked_state_cannot_resume_silently() -> None:
    with pytest.raises(MaterializationStateError, match="STATE_TERMINAL"):
        transition_materialization_state(
            MaterializationExecutionState.PRECONDITION_BLOCKED,
            MaterializationExecutionState.PRECONDITIONS_VERIFIED,
            reason="blocked evidence cannot be silently reopened",
        )


def test_reconciliation_is_explicit_after_write_or_reuse_mismatch() -> None:
    transition_materialization_state(
        MaterializationExecutionState.WRITE_EXECUTED,
        MaterializationExecutionState.RECONCILIATION_REQUIRED,
        reason="readback mismatch",
    )
    transition_materialization_state(
        MaterializationExecutionState.RECONCILIATION_REQUIRED,
        MaterializationExecutionState.SUPERSEDED,
        reason="rollback to prior verified version",
    )
