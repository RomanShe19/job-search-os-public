from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.materialization_dry_run import (
    MaterializationDryRunCandidate,
    MaterializationDryRunError,
    run_hh_materialization_intent_dry_run,
)
from resume_adaptation.materialization_intent import HHFreshnessSnapshot
from resume_adaptation.models import AdaptationDecision, AdaptationSpec, ApplicationChannel


def _spec(opportunity_id: str) -> AdaptationSpec:
    return AdaptationSpec(
        schema_version=1,
        spec_id=f"RAS-{opportunity_id}-abc",
        opportunity_id=opportunity_id,
        vacancy_fingerprint=f"sha256:{opportunity_id}",
        vacancy_source_url=f"https://hh.ru/vacancy/{opportunity_id[-2:]}",
        vacancy_evidence_checked_at="2026-09-11T08:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        master_doc_id="master-doc",
        master_revision_id="master-rev-1",
        master_content_hash="sha256:master",
        decision=AdaptationDecision.LIGHT_ADAPTATION,
        operations=(),
        vacancy_protected_terms=(),
        planner_runtime_version="planner-v1",
        spec_hash=f"sha256:spec:{opportunity_id}",
    )


def _fresh(spec: AdaptationSpec, *, within_ttl: bool) -> HHFreshnessSnapshot:
    return HHFreshnessSnapshot(
        vacancy_source_url=spec.vacancy_source_url,
        checked_at="2026-09-11T08:30:00+00:00",
        vacancy_status="LIVE",
        within_materialization_ttl=within_ttl,
        evidence_digest=f"sha256:fresh:{spec.opportunity_id}",
    )


def _candidate(opportunity_id: str, *, within_ttl: bool, content_hash: str | None):
    spec = _spec(opportunity_id)
    return MaterializationDryRunCandidate(
        spec=spec,
        plan_signature=f"plan:{opportunity_id}",
        expected_content_hash=content_hash,
        freshness=_fresh(spec, within_ttl=within_ttl),
    )


def _run(candidates):
    return run_hh_materialization_intent_dry_run(
        candidates,
        current_master_revision_id="master-rev-1",
        current_master_content_hash="sha256:master",
        renderer_version="renderer-v1",
        template_version="template-v1",
    )


def test_expired_batch_stays_zero_write_and_does_not_require_rendered_content() -> None:
    report = _run(
        (
            _candidate("OPP-0042", within_ttl=False, content_hash=None),
            _candidate("OPP-0043", within_ttl=False, content_hash=None),
        )
    )
    assert report.write_mode == "READ_ONLY"
    assert report.external_write_count == 0
    assert report.candidate_count == 2
    assert report.summary["blocked"] == 2
    assert report.summary["blocker_freshness_expired"] == 2
    assert "blocker_content_identity_required" not in report.summary
    assert all(item.requires_hh_write is False for item in report.items)


def test_fresh_batch_without_content_identity_is_still_blocked() -> None:
    report = _run((_candidate("OPP-0042", within_ttl=True, content_hash=None),))
    assert report.summary["blocked"] == 1
    assert report.summary["blocker_content_identity_required"] == 1
    assert report.external_write_count == 0


def test_fresh_content_identity_produces_create_intent_but_executes_no_write() -> None:
    report = _run(
        (
            _candidate(
                "OPP-0042",
                within_ttl=True,
                content_hash="sha256:rendered-content",
            ),
        )
    )
    assert report.summary["create_required"] == 1
    assert report.summary["blocked"] == 0
    assert report.items[0].requires_hh_write is True
    assert report.external_write_count == 0


def test_duplicate_opportunity_id_fails_before_intent_generation() -> None:
    candidate = _candidate("OPP-0042", within_ttl=False, content_hash=None)
    duplicate = replace(candidate, plan_signature="different-plan")
    with pytest.raises(MaterializationDryRunError, match="DUPLICATE_OPPORTUNITY_ID"):
        _run((candidate, duplicate))
