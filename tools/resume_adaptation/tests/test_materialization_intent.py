from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.materialization_intent import (
    HHFreshnessSnapshot,
    HHMaterializationAction,
    HHMaterializationBlocker,
    HHResumeInventoryItem,
    HHResumeReadBack,
    HumanGateSnapshot,
    MaterializationIntentError,
    ReconciliationState,
    build_application_log_resume_intent,
    build_hh_materialization_intent,
    build_pipeline_resume_link_intent,
    exact_resume_version_provenance,
    verify_hh_resume_readback,
)
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationSpec,
    ApplicationChannel,
)


def _spec(opportunity_id: str = "OPP-0042") -> AdaptationSpec:
    return AdaptationSpec(
        schema_version=1,
        spec_id=f"RAS-{opportunity_id}-abc",
        opportunity_id=opportunity_id,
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
        spec_hash=f"sha256:{opportunity_id}",
    )


def _fresh(*, within_ttl: bool = True, status: str = "LIVE") -> HHFreshnessSnapshot:
    return HHFreshnessSnapshot(
        vacancy_source_url="https://hh.ru/vacancy/42",
        checked_at="2026-09-11T08:30:00+00:00",
        vacancy_status=status,
        within_materialization_ttl=within_ttl,
        evidence_digest="sha256:fresh-live-check",
    )


def _intent(
    spec: AdaptationSpec | None = None,
    *,
    freshness: HHFreshnessSnapshot | None = None,
    inventory: tuple[HHResumeInventoryItem, ...] = (),
    gates: HumanGateSnapshot | None = None,
    coverage_review_required: bool = False,
    reusable_variant_requested: bool = False,
    variant_ref: str | None = None,
):
    candidate = spec or _spec()
    return build_hh_materialization_intent(
        candidate,
        plan_signature="plan-signature-1",
        expected_content_hash="sha256:rendered-content",
        freshness=freshness or _fresh(),
        inventory=inventory,
        human_gates=gates or HumanGateSnapshot(),
        current_master_revision_id="master-rev-1",
        current_master_content_hash="sha256:master",
        renderer_version="renderer-v1",
        template_version="template-v1",
        coverage_review_required=coverage_review_required,
        reusable_variant_requested=reusable_variant_requested,
        variant_ref=variant_ref,
    )


def _inventory_item(intent) -> HHResumeInventoryItem:
    return HHResumeInventoryItem(
        hh_resume_id="hh-resume-1",
        version_token="v7",
        artifact_identity_key=intent.artifact_identity_key,
        master_revision_id="master-rev-1",
        master_content_hash="sha256:master",
        content_hash="sha256:rendered-content",
    )


def _readback(intent) -> HHResumeReadBack:
    return HHResumeReadBack(
        hh_resume_id="hh-resume-new",
        version_token="v1",
        artifact_identity_key=intent.artifact_identity_key,
        master_revision_id="master-rev-1",
        master_content_hash="sha256:master",
        content_hash="sha256:rendered-content",
    )


def _provenance():
    intent = _intent()
    return exact_resume_version_provenance(
        intent,
        spec=_spec(),
        readback=_readback(intent),
        captured_at="2026-09-11T09:00:00+00:00",
    )


def test_expired_materialization_freshness_blocks_before_any_hh_write() -> None:
    intent = _intent(freshness=_fresh(within_ttl=False))
    assert intent.action is HHMaterializationAction.BLOCKED
    assert HHMaterializationBlocker.FRESHNESS_EXPIRED in intent.blockers
    assert intent.requires_hh_write is False
    assert intent.requires_post_write_readback is False


def test_non_live_vacancy_blocks_materialization() -> None:
    intent = _intent(freshness=_fresh(status="ARCHIVED"))
    assert HHMaterializationBlocker.VACANCY_NOT_LIVE in intent.blockers
    assert intent.ready is False


def test_stale_master_base_blocks_materialization() -> None:
    spec = replace(_spec(), master_revision_id="old-rev")
    intent = build_hh_materialization_intent(
        spec,
        plan_signature="plan-signature-1",
        expected_content_hash="sha256:rendered-content",
        freshness=_fresh(),
        inventory=(),
        human_gates=HumanGateSnapshot(),
        current_master_revision_id="master-rev-1",
        current_master_content_hash="sha256:master",
        renderer_version="renderer-v1",
        template_version="template-v1",
    )
    assert HHMaterializationBlocker.STALE_BASE in intent.blockers
    assert intent.action is HHMaterializationAction.BLOCKED


def test_coverage_review_and_substantive_review_are_explicit_human_gates() -> None:
    coverage = _intent(coverage_review_required=True)
    assert HHMaterializationBlocker.COVERAGE_REVIEW_REQUIRED in coverage.blockers

    substantive = replace(_spec(), decision=AdaptationDecision.SUBSTANTIVE_ADAPTATION)
    blocked = _intent(spec=substantive)
    assert HHMaterializationBlocker.SUBSTANTIVE_REVIEW_REQUIRED in blocked.blockers

    approved = _intent(
        spec=substantive,
        gates=HumanGateSnapshot(substantive_review_approved=True),
    )
    assert approved.action is HHMaterializationAction.CREATE_REQUIRED


def test_reusable_variant_requires_explicit_approval() -> None:
    blocked = _intent(reusable_variant_requested=True)
    assert HHMaterializationBlocker.VARIANT_APPROVAL_REQUIRED in blocked.blockers
    approved = _intent(
        reusable_variant_requested=True,
        gates=HumanGateSnapshot(reusable_variant_approved=True),
    )
    assert approved.action is HHMaterializationAction.CREATE_REQUIRED


def test_variant_ref_cannot_bypass_explicit_variant_approval() -> None:
    blocked = _intent(variant_ref="VAR-delivery-v01")
    assert HHMaterializationBlocker.VARIANT_APPROVAL_REQUIRED in blocked.blockers
    approved = _intent(
        variant_ref="VAR-delivery-v01",
        gates=HumanGateSnapshot(reusable_variant_approved=True),
    )
    assert approved.action is HHMaterializationAction.CREATE_REQUIRED


def test_exact_inventory_match_is_reused_without_hh_mutation() -> None:
    first = _intent()
    existing = _inventory_item(first)
    reuse = _intent(inventory=(existing,))
    assert reuse.action is HHMaterializationAction.REUSE_EXISTING
    assert reuse.selected_hh_resume_id == "hh-resume-1"
    assert reuse.selected_version_token == "v7"
    assert reuse.requires_hh_write is False
    assert reuse.requires_post_write_readback is True


def test_same_verified_content_can_be_reused_across_opportunities() -> None:
    first = _intent(spec=_spec("OPP-0042"))
    second = _intent(spec=_spec("OPP-0099"))
    assert first.artifact_identity_key == second.artifact_identity_key
    assert first.idempotency_key != second.idempotency_key


def test_conflicting_active_inventory_identity_fails_closed() -> None:
    first = _intent()
    conflicting = replace(_inventory_item(first), content_hash="sha256:unexpected")
    blocked = _intent(inventory=(conflicting,))
    assert blocked.action is HHMaterializationAction.BLOCKED
    assert HHMaterializationBlocker.INVENTORY_IDENTITY_CONFLICT in blocked.blockers


def test_duplicate_active_inventory_match_fails_closed() -> None:
    first = _intent()
    one = _inventory_item(first)
    two = replace(one, hh_resume_id="hh-resume-2", version_token="v2")
    blocked = _intent(inventory=(one, two))
    assert blocked.action is HHMaterializationAction.BLOCKED
    assert HHMaterializationBlocker.INVENTORY_DUPLICATE_CONFLICT in blocked.blockers


def test_readback_mismatch_never_produces_submission_provenance() -> None:
    intent = _intent()
    bad = HHResumeReadBack(
        hh_resume_id="hh-resume-new",
        version_token="v1",
        artifact_identity_key=intent.artifact_identity_key,
        master_revision_id="master-rev-1",
        master_content_hash="sha256:master",
        content_hash="sha256:wrong",
    )
    verification = verify_hh_resume_readback(intent, spec=_spec(), readback=bad)
    assert verification.passed is False
    assert "CONTENT_HASH_MISMATCH" in verification.errors
    assert verification.reconciliation_state is ReconciliationState.READBACK_MISMATCH
    with pytest.raises(MaterializationIntentError, match="POST_WRITE_READBACK_FAILED"):
        exact_resume_version_provenance(
            intent,
            spec=_spec(),
            readback=bad,
            captured_at="2026-09-11T09:00:00+00:00",
        )


def test_exact_provenance_requires_offset_aware_capture_time() -> None:
    intent = _intent()
    with pytest.raises(MaterializationIntentError, match="PROVENANCE_CAPTURED_AT_OFFSET_REQUIRED"):
        exact_resume_version_provenance(
            intent,
            spec=_spec(),
            readback=_readback(intent),
            captured_at="2026-09-11T09:00:00",
        )
    provenance = exact_resume_version_provenance(
        intent,
        spec=_spec(),
        readback=_readback(intent),
        captured_at="2026-09-11T09:00:00Z",
    )
    assert provenance.captured_at == "2026-09-11T09:00:00Z"


def test_verified_readback_builds_pure_pipeline_and_factual_application_log_intents() -> None:
    provenance = _provenance()
    pipeline = build_pipeline_resume_link_intent(provenance)
    application_log = build_application_log_resume_intent(
        provenance,
        submission_id="SUB-OPP-0042-001",
        submitted_at="2026-09-11T09:15:00+00:00",
    )
    assert pipeline.opportunity_id == "OPP-0042"
    assert pipeline.field_name == "Резюме / версия"
    assert pipeline.exact_resume_reference.startswith("HH_RESUME:hh-resume-new@v1#")
    assert application_log.submission_id == "SUB-OPP-0042-001"
    assert application_log.submitted_at == "2026-09-11T09:15:00+00:00"
    assert application_log.exact_resume_reference == pipeline.exact_resume_reference
    assert application_log.content_hash == "sha256:rendered-content"


def test_application_log_intent_accepts_valid_date_only_submission_time() -> None:
    application_log = build_application_log_resume_intent(
        _provenance(),
        submission_id="SUB-1",
        submitted_at="2026-09-11",
    )
    assert application_log.submitted_at == "2026-09-11"


def test_application_log_intent_requires_factual_submission_identity_and_time() -> None:
    provenance = _provenance()
    with pytest.raises(MaterializationIntentError, match="SUBMISSION_ID_EMPTY"):
        build_application_log_resume_intent(
            provenance,
            submission_id=" ",
            submitted_at="2026-09-11T09:15:00+00:00",
        )
    with pytest.raises(MaterializationIntentError, match="SUBMITTED_AT_EMPTY"):
        build_application_log_resume_intent(
            provenance,
            submission_id="SUB-1",
            submitted_at=" ",
        )


@pytest.mark.parametrize(
    ("submitted_at", "error"),
    [
        ("2026-02-30", "SUBMITTED_AT_INVALID"),
        ("2026-09-11T09:15:00", "SUBMITTED_AT_OFFSET_REQUIRED"),
        ("2026-09-11 09:15:00+00:00", "SUBMITTED_AT_INVALID"),
        ("not-a-date", "SUBMITTED_AT_INVALID"),
    ],
)
def test_application_log_intent_rejects_invalid_or_naive_submission_time(
    submitted_at: str,
    error: str,
) -> None:
    with pytest.raises(MaterializationIntentError, match=error):
        build_application_log_resume_intent(
            _provenance(),
            submission_id="SUB-1",
            submitted_at=submitted_at,
        )


def test_non_hh_channel_fails_closed() -> None:
    spec = replace(_spec(), application_channel=ApplicationChannel.DIRECT_EMPLOYER)
    with pytest.raises(MaterializationIntentError, match="REQUIRES_HEADHUNTER_CHANNEL"):
        _intent(spec=spec)
