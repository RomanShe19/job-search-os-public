from __future__ import annotations

from resume_adaptation.materialization_intent import (
    HHFreshnessSnapshot,
    HHMaterializationAction,
    HHMaterializationBlocker,
    HumanGateSnapshot,
    build_hh_materialization_intent,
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


def _fresh(within_ttl: bool) -> HHFreshnessSnapshot:
    return HHFreshnessSnapshot(
        vacancy_source_url="https://hh.ru/vacancy/42",
        checked_at="2026-09-11T08:30:00+00:00",
        vacancy_status="LIVE",
        within_materialization_ttl=within_ttl,
        evidence_digest="sha256:freshness",
    )


def _intent(*, within_ttl: bool, expected_content_hash: str | None):
    return build_hh_materialization_intent(
        _spec(),
        plan_signature="plan-signature",
        expected_content_hash=expected_content_hash,
        freshness=_fresh(within_ttl),
        inventory=(),
        human_gates=HumanGateSnapshot(),
        current_master_revision_id="master-rev-1",
        current_master_content_hash="sha256:master",
        renderer_version="renderer-v1",
        template_version="template-v1",
    )


def test_expired_freshness_can_block_before_content_identity_exists() -> None:
    intent = _intent(within_ttl=False, expected_content_hash=None)
    assert intent.action is HHMaterializationAction.BLOCKED
    assert intent.blockers == (HHMaterializationBlocker.FRESHNESS_EXPIRED,)
    assert intent.artifact_identity_key == ""
    assert intent.idempotency_key == ""
    assert intent.requires_hh_write is False


def test_fresh_candidate_requires_exact_content_identity_before_artifact_resolution() -> None:
    intent = _intent(within_ttl=True, expected_content_hash=None)
    assert intent.action is HHMaterializationAction.BLOCKED
    assert intent.blockers == (HHMaterializationBlocker.CONTENT_IDENTITY_REQUIRED,)
    assert intent.artifact_identity_key == ""
    assert intent.requires_hh_write is False
