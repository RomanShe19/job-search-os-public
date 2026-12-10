from __future__ import annotations

import importlib.util
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from resume_adaptation.issue147_intake_batch import IntakeBatchError, prepare_intake_batch
from resume_adaptation.issue147_verified_intake import VerifiedIntakeHold

_PATH = Path(__file__).with_name("test_issue147_verified_intake.py")
_SPEC = importlib.util.spec_from_file_location("issue147_adversarial_fixture", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_FIXTURE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_FIXTURE)


@pytest.fixture
def args(tmp_path):
    setattr(_FIXTURE, "NATIVE_NOW", datetime.now(UTC))
    operator, qroot, vroot, _config, vid = _FIXTURE.make_native_fixture(
        tmp_path, _FIXTURE.CvAdaptationDecision.LIGHT
    )

    operation_id = next((operator / "operations").glob("*/operation.json")).parent.name
    manifest = _FIXTURE.read_verification_manifest(vroot, vid)
    return dict(operation_id=operation_id, operator_root=operator,
        qualification_root=qroot, verification_root=vroot,
        phase10_store_path=_FIXTURE.phase10_store_path(vroot),
        expected_pipeline_digest=manifest["pipeline_snapshot_digest"],
        expected_policy_digest=manifest["policy_digest"],
        expected_profile_digest=manifest["profile_digest"], batch_id="batch-test",
        priority="P2", track="IT", next_action="Review",
        known_vacancy_ids=(), existing_opportunity_ids=())


def test_valid_native_fixture_uses_real_builder_and_generator_ids(args, monkeypatch):
    from resume_adaptation import issue147_intake_batch as module
    original = module.build_verified_intake
    seen = []

    def checked(**kwargs):
        assert kwargs["now"] is None
        seen.append(kwargs["opportunity_id"])
        return original(**kwargs)

    monkeypatch.setattr(module, "build_verified_intake", checked)
    args["existing_opportunity_ids"] = (value for value in ("OPP-0042",))
    report = prepare_intake_batch(**args)
    assert report.verified_cohort_total == report.positive_count == 1
    assert len(report.items) == 1
    assert isinstance(report.items[0], module.ApprovedIntake)
    assert report.items[0].proposal.opportunity_id == "OPP-0043"
    assert report.holds == ()
    assert seen == ["OPP-0043"]


def test_known_existing_vacancy_skips_without_opportunity_allocation(args, monkeypatch):
    args["known_vacancy_ids"] = iter(("123456789",))
    from resume_adaptation import issue147_intake_batch as module
    monkeypatch.setattr(module, "build_verified_intake", lambda **_: pytest.fail("builder called"))
    report = prepare_intake_batch(**args)
    assert report.skipped_existing == ("123456789",)
    assert report.positive_count == report.verified_cohort_total == 1


def test_candidate_hold_is_accounted_but_systemic_context_hold_aborts(args, monkeypatch):
    from resume_adaptation import issue147_intake_batch as module
    monkeypatch.setattr(module, "build_verified_intake",
        lambda **_: (_ for _ in ()).throw(VerifiedIntakeHold("FULL_JD_EVIDENCE_STALE")))
    report = prepare_intake_batch(**args)
    assert len(report.holds) == 1 and report.positive_count == 1
    monkeypatch.setattr(module, "build_verified_intake",
        lambda **_: (_ for _ in ()).throw(VerifiedIntakeHold("CURRENT_CONTEXT_DIGEST_MISMATCH:pipeline")))
    with pytest.raises(IntakeBatchError, match="VERIFICATION_BINDING_INVALID"):
        prepare_intake_batch(**args)


def test_unknown_builder_error_is_sanitized_and_aborts_without_partial_items(args, monkeypatch):
    from resume_adaptation import issue147_intake_batch as module
    calls = []

    def fail(**_):
        calls.append(1)
        raise RuntimeError("sensitivepayload")

    monkeypatch.setattr(module, "build_verified_intake", fail)
    with pytest.raises(IntakeBatchError) as caught:
        prepare_intake_batch(**args)
    assert str(caught.value) == "INTAKE_BUILDER_FAILED"
    assert "sensitivepayload" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert calls == [1]


def test_artifact_digest_corruption_is_fatal(args):
    vroot = args["verification_root"]
    manifest_path = next((vroot / "runs").glob("*/verification.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["results_digest"] = "sha256:" + "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(IntakeBatchError, match="VERIFICATION_ARTIFACT_INVALID"):
        prepare_intake_batch(**args)


def test_malformed_jsonl_schema_aborts_batch(args):
    vroot = args["verification_root"]
    result_path = next((vroot / "runs").glob("*/results.jsonl"))
    result_path.write_text('[\n', encoding="utf-8")
    manifest_path = next((vroot / "runs").glob("*/verification.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["results_digest"] = "sha256:" + hashlib.sha256(result_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(IntakeBatchError, match="VERIFICATION_ARTIFACT_INVALID"):
        prepare_intake_batch(**args)