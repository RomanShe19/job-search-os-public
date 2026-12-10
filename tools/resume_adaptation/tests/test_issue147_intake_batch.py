from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path

import pytest

from resume_adaptation.issue147_intake_batch import IntakeBatchError, prepare_intake_batch

_HELPER_PATH = Path(__file__).with_name("test_issue147_verified_intake.py")
_SPEC = importlib.util.spec_from_file_location("issue147_intake_native_fixtures", _HELPER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_FIXTURES = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_FIXTURES)


@pytest.fixture
def prepared(tmp_path):
    setattr(_FIXTURES, "NATIVE_NOW", datetime.now(UTC))
    paths = _FIXTURES.make_native_fixture(tmp_path, _FIXTURES.CvAdaptationDecision.LIGHT)
    operator, qroot, vroot, config, vid = paths
    operation_id = next((operator / "operations").glob("*/operation.json")).parent.name
    manifest = _FIXTURES.read_verification_manifest(vroot, vid)
    return dict(operation_id=operation_id, operator_root=operator,
        qualification_root=qroot, verification_root=vroot,
        phase10_store_path=_FIXTURES.phase10_store_path(vroot),
        expected_pipeline_digest=manifest["pipeline_snapshot_digest"],
        expected_policy_digest=manifest["policy_digest"],
        expected_profile_digest=manifest["profile_digest"], batch_id="batch-test",
        priority="P2", track="IT", next_action="Review",
        known_vacancy_ids=(), existing_opportunity_ids=())


@pytest.fixture
def delegated_test_clock(monkeypatch):
    from resume_adaptation import issue147_intake_batch as module
    real_builder = module.build_verified_intake
    now = _FIXTURES.NATIVE_NOW

    @wraps(real_builder)
    def build_with_test_clock(**kwargs):
        assert kwargs["now"] is None
        return real_builder(**{**kwargs, "now": now})

    monkeypatch.setattr(module, "build_verified_intake", build_with_test_clock)
    return now


def test_native_preparation_required_null_final_builds_typed_report(prepared, delegated_test_clock):
    report = prepare_intake_batch(**prepared)
    assert len(report.items) == 1
    assert report.items[0].proposal.adaptation == "Лёгкая"
    assert report.items[0].evidence["final_verifier"] is None
    assert report.positive_count == report.verified_cohort_total == 1


def test_existing_sheet_hh_id_skips_without_allocating_opportunity(prepared, monkeypatch):
    prepared["known_vacancy_ids"] = ("123456789",)
    from resume_adaptation import issue147_intake_batch as module
    monkeypatch.setattr(module, "build_verified_intake", lambda **kwargs: pytest.fail("must not allocate/build"))
    report = prepare_intake_batch(**prepared)
    assert report.skipped_existing == ("123456789",)
    assert report.items == ()


def test_malformed_opportunity_token_rejected_without_normalization(prepared):
    prepared["existing_opportunity_ids"] = ("OPP-12",)
    with pytest.raises(IntakeBatchError, match="EXISTING_OPPORTUNITY_ID_INVALID"):
        prepare_intake_batch(**prepared)


def test_pipeline_digest_drift_holds_and_does_not_consume_suffix(prepared, delegated_test_clock):
    prepared["existing_opportunity_ids"] = ("OPP-0042",)
    prepared["expected_pipeline_digest"] = "sha256:" + "0" * 64
    with pytest.raises(IntakeBatchError, match="VERIFICATION_BINDING_INVALID"):
        prepare_intake_batch(**prepared)


def test_stale_evidence_is_hold(prepared, delegated_test_clock, monkeypatch):
    from resume_adaptation import issue147_intake_batch as module
    real_builder = module.build_verified_intake
    while hasattr(real_builder, "__wrapped__"):
        real_builder = real_builder.__wrapped__
    stale_now = delegated_test_clock + timedelta(hours=25)

    @wraps(real_builder)
    def build_with_stale_clock(**kwargs):
        assert kwargs["now"] is None
        return real_builder(**{**kwargs, "now": stale_now})

    monkeypatch.setattr(module, "build_verified_intake", build_with_stale_clock)
    report = prepare_intake_batch(**prepared)
    assert report.items == ()
    assert len(report.holds) == 1
    assert "STALE" in report.holds[0].reason


def test_positive_generator_consumes_opportunity_suffix(prepared, delegated_test_clock):
    prepared["existing_opportunity_ids"] = ("OPP-0042",)
    report = prepare_intake_batch(**prepared)
    assert len(report.items) == 1
    assert report.items[0].proposal.opportunity_id == "OPP-0043"


def test_native_fixture_fails_closed_on_context_drift(prepared):
    prepared["expected_policy_digest"] = "sha256:" + "0" * 64
    with pytest.raises(IntakeBatchError, match="VERIFICATION_BINDING_INVALID"):
        prepare_intake_batch(**prepared)
