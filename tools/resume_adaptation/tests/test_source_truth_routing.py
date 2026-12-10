import pytest

from resume_adaptation.channel import (
    CurrentSourceOfTruth,
    assert_current_application_route,
    resolve_current_application_channel,
    resolve_current_materialization,
    resolve_materialization,
)
from resume_adaptation.errors import ChannelRoutingError
from resume_adaptation.models import (
    AdaptationDecision,
    ApplicationChannel,
    DirectDeliveryMechanics,
    DirectDeliveryMode,
    MaterializationArtifact,
)


def test_opp0038_structural_historical_hh_reroutes_to_direct_employer() -> None:
    historical_channel = ApplicationChannel.HEADHUNTER
    current = CurrentSourceOfTruth(
        source="Secreate Careers",
        source_class="Официальный",
        exact_url="https://careers.secreate.example/jobs/project-manager",
    )

    plan = resolve_current_materialization(
        current,
        AdaptationDecision.LIGHT_ADAPTATION,
        DirectDeliveryMechanics(mode=DirectDeliveryMode.LINK_ONLY),
    )

    assert historical_channel is ApplicationChannel.HEADHUNTER
    assert plan.application_channel is ApplicationChannel.DIRECT_EMPLOYER
    assert MaterializationArtifact.HH_NATIVE_RESUME_FORK not in plan.artifacts
    assert plan.requires_channel_native_fork is False


def test_historical_direct_employer_reroutes_to_current_hh() -> None:
    historical_channel = ApplicationChannel.DIRECT_EMPLOYER
    current = CurrentSourceOfTruth(
        source="HeadHunter",
        source_class="Агрегатор",
        exact_url="https://hh.ru/vacancy/123456",
    )

    plan = resolve_current_materialization(current, AdaptationDecision.LIGHT_ADAPTATION)

    assert historical_channel is ApplicationChannel.DIRECT_EMPLOYER
    assert plan.application_channel is ApplicationChannel.HEADHUNTER
    assert plan.artifacts == (MaterializationArtifact.HH_NATIVE_RESUME_FORK,)


def test_cross_post_must_be_reconciled_before_second_channel_materialization() -> None:
    current = CurrentSourceOfTruth(
        source="Employer Careers",
        source_class="Официальный",
        exact_url="https://careers.example/jobs/123",
    )

    with pytest.raises(ChannelRoutingError, match="CROSS_POST_RECONCILIATION_REQUIRED"):
        resolve_current_materialization(
            current,
            AdaptationDecision.LIGHT_ADAPTATION,
            DirectDeliveryMechanics(mode=DirectDeliveryMode.LINK_ONLY),
            existing_application_channels=(ApplicationChannel.HEADHUNTER,),
        )


def test_reconciled_cross_post_can_enter_current_channel_contract() -> None:
    current = CurrentSourceOfTruth(
        source="Employer Careers",
        source_class="Официальный",
        exact_url="https://careers.example/jobs/123",
    )

    plan = resolve_current_materialization(
        current,
        AdaptationDecision.LIGHT_ADAPTATION,
        DirectDeliveryMechanics(mode=DirectDeliveryMode.LINK_ONLY),
        existing_application_channels=(ApplicationChannel.HEADHUNTER,),
        cross_post_reconciled=True,
    )

    assert plan.application_channel is ApplicationChannel.DIRECT_EMPLOYER


def test_unresolved_current_source_fails_closed() -> None:
    current = CurrentSourceOfTruth(
        source="Portal",
        source_class="Агрегатор",
        exact_url="https://jobs.example/vacancies/123",
    )

    with pytest.raises(ChannelRoutingError, match="CURRENT_SOURCE_CHANNEL_UNRESOLVED"):
        resolve_current_application_channel(current)


def test_conflicting_current_source_signals_fail_closed() -> None:
    current = CurrentSourceOfTruth(
        source="HeadHunter",
        source_class="Официальный",
        exact_url="https://careers.example/jobs/123",
    )

    with pytest.raises(ChannelRoutingError, match="CURRENT_SOURCE_CHANNEL_CONFLICT"):
        resolve_current_application_channel(current)


def test_current_hh_behavior_matches_existing_materialization_contract() -> None:
    current = CurrentSourceOfTruth(
        source="HeadHunter",
        source_class="Агрегатор",
        exact_url="https://hh.ru/vacancy/123456",
    )

    guarded = resolve_current_materialization(current, AdaptationDecision.LIGHT_ADAPTATION)
    existing = resolve_materialization(
        ApplicationChannel.HEADHUNTER,
        AdaptationDecision.LIGHT_ADAPTATION,
    )

    assert guarded == existing


def test_hh_execution_guard_rejects_current_official_route() -> None:
    current = CurrentSourceOfTruth(
        source="Employer Careers",
        source_class="Официальный",
        exact_url="https://careers.example/jobs/123",
    )

    with pytest.raises(ChannelRoutingError, match="CURRENT_SOURCE_CHANNEL_MISMATCH"):
        assert_current_application_route(
            current,
            expected_channel=ApplicationChannel.HEADHUNTER,
        )


def test_opp0038_current_official_source_blocks_hh_materialization_intent_path() -> None:
    from resume_adaptation.materialization_dry_run import (
        MaterializationDryRunCandidate,
        MaterializationDryRunError,
        run_hh_materialization_intent_dry_run,
    )
    from resume_adaptation.materialization_intent import HHFreshnessSnapshot
    from resume_adaptation.models import AdaptationSpec

    spec = AdaptationSpec(
        schema_version=1,
        spec_id="RAS-OPP-0038-structural",
        opportunity_id="OPP-0038",
        vacancy_fingerprint="sha256:structural-fixture",
        vacancy_source_url="https://hh.ru/vacancy/38",
        vacancy_evidence_checked_at="2026-09-29T10:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        master_doc_id="master-doc",
        master_revision_id="master-rev",
        master_content_hash="sha256:master",
        decision=AdaptationDecision.LIGHT_ADAPTATION,
        operations=(),
        vacancy_protected_terms=(),
        planner_runtime_version="planner-v1",
        spec_hash="sha256:structural-spec",
    )
    current_url = "https://careers.secreate.example/jobs/project-manager"
    candidate = MaterializationDryRunCandidate(
        spec=spec,
        plan_signature="plan:structural",
        expected_content_hash="sha256:content",
        freshness=HHFreshnessSnapshot(
            vacancy_source_url=current_url,
            checked_at="2026-09-29T11:00:00+00:00",
            vacancy_status="LIVE",
            within_materialization_ttl=True,
            evidence_digest="sha256:freshness",
        ),
        current_source=CurrentSourceOfTruth(
            source="Secreate Careers",
            source_class="Официальный",
            exact_url=current_url,
        ),
    )

    with pytest.raises(MaterializationDryRunError, match="CURRENT_SOURCE_ROUTE_BLOCKED:OPP-0038"):
        run_hh_materialization_intent_dry_run(
            (candidate,),
            current_master_revision_id="master-rev",
            current_master_content_hash="sha256:master",
            renderer_version="renderer-v1",
            template_version="template-v1",
        )


def test_historical_direct_spec_is_rebound_to_current_hh_before_intent_build() -> None:
    from resume_adaptation.materialization_dry_run import (
        MaterializationDryRunCandidate,
        run_hh_materialization_intent_dry_run,
    )
    from resume_adaptation.materialization_intent import HHFreshnessSnapshot
    from resume_adaptation.models import AdaptationSpec

    current_url = "https://hh.ru/vacancy/123456"
    spec = AdaptationSpec(
        schema_version=1,
        spec_id="RAS-OPP-REVERSE-structural",
        opportunity_id="OPP-REVERSE",
        vacancy_fingerprint="sha256:reverse-fixture",
        vacancy_source_url="https://careers.example/jobs/old-path",
        vacancy_evidence_checked_at="2026-09-28T10:00:00+00:00",
        application_channel=ApplicationChannel.DIRECT_EMPLOYER,
        master_doc_id="master-doc",
        master_revision_id="master-rev",
        master_content_hash="sha256:master",
        decision=AdaptationDecision.LIGHT_ADAPTATION,
        operations=(),
        vacancy_protected_terms=(),
        planner_runtime_version="planner-v1",
        spec_hash="sha256:reverse-spec",
    )
    candidate = MaterializationDryRunCandidate(
        spec=spec,
        plan_signature="plan:reverse",
        expected_content_hash="sha256:content",
        freshness=HHFreshnessSnapshot(
            vacancy_source_url=current_url,
            checked_at="2026-09-29T11:00:00+00:00",
            vacancy_status="LIVE",
            within_materialization_ttl=True,
            evidence_digest="sha256:freshness",
        ),
        current_source=CurrentSourceOfTruth(
            source="HeadHunter",
            source_class="Агрегатор",
            exact_url=current_url,
        ),
    )

    report = run_hh_materialization_intent_dry_run(
        (candidate,),
        current_master_revision_id="master-rev",
        current_master_content_hash="sha256:master",
        renderer_version="renderer-v1",
        template_version="template-v1",
    )

    assert report.summary["create_required"] == 1
    assert report.items[0].requires_hh_write is True
    assert report.external_write_count == 0
