from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.hh_verification_adapter import HHVerificationEvidence
from resume_adaptation.materialization_freshness import (
    MaterializationFreshnessBlocker,
    MaterializationFreshnessError,
    build_materialization_freshness_ledger,
)
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationSpec,
    ApplicationChannel,
    dataclass_to_dict,
)
from resume_adaptation.spec_identity import expected_spec_hash


def _spec(opportunity_id: str = "OPP-0001", vacancy_id: str = "123") -> AdaptationSpec:
    provisional = AdaptationSpec(
        schema_version=1,
        spec_id="placeholder",
        opportunity_id=opportunity_id,
        vacancy_fingerprint="sha256:" + "a" * 64,
        vacancy_source_url=f"https://hh.ru/vacancy/{vacancy_id}",
        vacancy_evidence_checked_at="2026-09-10T10:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        master_doc_id="master-doc",
        master_revision_id="master-rev",
        master_content_hash="c" * 64,
        decision=AdaptationDecision.LIGHT_ADAPTATION,
        operations=(),
        vacancy_protected_terms=(),
        planner_runtime_version="test-runtime",
        spec_hash="placeholder",
    )
    digest = expected_spec_hash(provisional)
    return replace(
        provisional,
        spec_hash=digest,
        spec_id=f"RAS-{opportunity_id}-{digest[:12]}",
    )


def _m1_report(spec: AdaptationSpec | None = None) -> dict[str, object]:
    active = spec or _spec()
    vacancy_id = active.vacancy_source_url.rstrip("/").rsplit("/", 1)[-1]
    return {
        "schema_version": 1,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "items": [
            {
                "opportunity_id": active.opportunity_id,
                "vacancy_id": vacancy_id,
                "state": "PLANNED",
                "spec": dataclass_to_dict(active),
            }
        ],
    }


def _m11_report(opportunity_id: str = "OPP-0001") -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "effective-materialization-readiness-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "master_document_id": "master-doc",
        "master_revision_id": "master-rev",
        "master_content_hash": "sha256:" + "c" * 64,
        "effective_candidate_count": 1,
        "current_freshness_ready_count": 0,
        "items": [
            {
                "opportunity_id": opportunity_id,
                "current_freshness_state": "UNPROVEN_CURRENT",
                "blockers": [
                    "CURRENT_FRESHNESS_UNPROVEN",
                    "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
                    "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
                    "HH_WRITE_SURFACE_UNPROVEN",
                    "HH_POST_WRITE_READBACK_UNPROVEN",
                ],
                "external_write_count": 0,
                "materialization_authority": False,
            }
        ],
    }


def _evidence(
    *,
    exact_url: str = "https://hh.ru/vacancy/123",
    vacancy_status: str = "LIVE",
    within_exact_ttl: bool = True,
    source_state: str = "PREPARATION_REQUIRED",
    verified_at: str | None = "2026-09-14T10:00:00+00:00",
    evidence_digest: str | None = "sha256:" + "b" * 64,
) -> HHVerificationEvidence:
    return HHVerificationEvidence(
        verification_id="VER-1",
        run_completed_at="2026-09-14T10:01:00+00:00",
        source_qualification_id="QUAL-1",
        vacancy_id="123",
        exact_url=exact_url,
        title="sanitized",
        company_name="sanitized",
        source_state=source_state,
        vacancy_status=vacancy_status,
        qualification_state="ACTIONABLE",
        verified_at=verified_at,
        evidence_digest=evidence_digest,
        fit="APPLY",
        cv_adaptation="LIGHT",
        final_verifier="PASS",
        requirements=(),
        within_exact_ttl=within_exact_ttl,
    )


def test_proves_current_freshness_without_materialization_authority() -> None:
    (item,) = build_materialization_freshness_ledger(
        _m11_report(),
        _m1_report(),
        (_evidence(),),
    )

    assert item.current_freshness_ready is True
    assert item.current_freshness_state == "PROVEN_CURRENT"
    assert item.blockers == ()
    assert item.freshness_snapshot is not None
    assert "CURRENT_FRESHNESS_UNPROVEN" not in item.remaining_materialization_blockers
    assert set(item.remaining_materialization_blockers) == {
        "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
        "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
        "HH_WRITE_SURFACE_UNPROVEN",
        "HH_POST_WRITE_READBACK_UNPROVEN",
    }
    assert item.external_write_count == 0
    assert item.materialization_authority is False


def test_expired_current_evidence_stays_blocked() -> None:
    (item,) = build_materialization_freshness_ledger(
        _m11_report(),
        _m1_report(),
        (_evidence(within_exact_ttl=False),),
    )

    assert item.current_freshness_ready is False
    assert item.freshness_snapshot is None
    assert item.blockers == (MaterializationFreshnessBlocker.CURRENT_EVIDENCE_EXPIRED,)
    assert item.remaining_materialization_blockers[0] == "CURRENT_FRESHNESS_UNPROVEN"


def test_missing_current_evidence_stays_blocked() -> None:
    (item,) = build_materialization_freshness_ledger(_m11_report(), _m1_report(), ())

    assert item.current_freshness_ready is False
    assert item.blockers == (MaterializationFreshnessBlocker.CURRENT_EVIDENCE_MISSING,)
    assert item.vacancy_status == "UNPROVEN"


def test_url_mismatch_fails_closed_per_opportunity() -> None:
    (item,) = build_materialization_freshness_ledger(
        _m11_report(),
        _m1_report(),
        (_evidence(exact_url="https://hh.ru/vacancy/123/"),),
    )

    assert item.current_freshness_ready is False
    assert MaterializationFreshnessBlocker.CURRENT_EVIDENCE_URL_MISMATCH in item.blockers


def test_live_but_non_plannable_current_state_stays_blocked() -> None:
    (item,) = build_materialization_freshness_ledger(
        _m11_report(),
        _m1_report(),
        (_evidence(source_state="HOLD"),),
    )

    assert item.current_freshness_ready is False
    assert MaterializationFreshnessBlocker.CURRENT_PLANNING_STATE_NOT_PROVEN in item.blockers


def test_duplicate_current_evidence_is_rejected() -> None:
    evidence = _evidence()
    with pytest.raises(MaterializationFreshnessError, match="M13_DUPLICATE_CURRENT_EVIDENCE"):
        build_materialization_freshness_ledger(
            _m11_report(),
            _m1_report(),
            (evidence, evidence),
        )


def test_m1_m11_cohort_drift_is_rejected() -> None:
    with pytest.raises(MaterializationFreshnessError, match="M13_M1_M11_COHORT_MISMATCH"):
        build_materialization_freshness_ledger(
            _m11_report("OPP-9999"),
            _m1_report(),
            (_evidence(),),
        )


def test_m1_m11_master_base_drift_is_rejected() -> None:
    report = _m11_report()
    report["master_revision_id"] = "different-master-rev"
    with pytest.raises(MaterializationFreshnessError, match="M13_M1_M11_MASTER_BASE_MISMATCH"):
        build_materialization_freshness_ledger(
            report,
            _m1_report(),
            (_evidence(),),
        )
