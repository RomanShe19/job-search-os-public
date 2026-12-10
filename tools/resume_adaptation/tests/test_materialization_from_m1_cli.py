from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

import resume_adaptation.materialization_from_m1_cli as bridge_cli
from resume_adaptation.hh_verification_adapter import HHVerificationEvidence
from resume_adaptation.master_adapter import build_master_snapshot
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationOperation,
    ApplicationChannel,
    OperationType,
    OpportunityInput,
    dataclass_to_dict,
)
from resume_adaptation.planner import build_spec
from resume_adaptation.runtime_binding import RuntimeBindingError
from resume_adaptation.variant_resolver import plan_signature


def _paragraphs():
    return [
        {"text": "ОПЫТ РАБОТЫ", "startIndex": 1, "endIndex": 12, "tabId": "t.0"},
        {
            "text": "Delivered verified implementation projects.",
            "startIndex": 13,
            "endIndex": 55,
            "tabId": "t.0",
        },
    ]


def _master():
    return build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_paragraphs(),
    )


def _spec():
    master = _master()
    fact_id = next(
        fact.fact_id for fact in master.facts.values() if fact.section_id == "EXPERIENCE"
    )
    opportunity = OpportunityInput(
        opportunity_id="OPP-0042",
        vacancy_source_url="https://hh.ru/vacancy/42",
        vacancy_fingerprint="sha256:evidence",
        vacancy_evidence_checked_at="2026-09-11T08:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )
    operation = AdaptationOperation(
        op_id="OP-1",
        type=OperationType.EMPHASIZE,
        section_id="EXPERIENCE",
        fact_refs=(fact_id,),
        vacancy_requirement_refs=("REQ-1",),
        rationale="Synthetic verified relevance.",
    )
    return build_spec(
        opportunity,
        master,
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def _evidence() -> HHVerificationEvidence:
    return HHVerificationEvidence(
        verification_id="verify-1",
        run_completed_at="2026-09-11T08:05:00+00:00",
        source_qualification_id="qual-1",
        vacancy_id="42",
        exact_url="https://hh.ru/vacancy/42",
        title="Synthetic",
        company_name="Synthetic",
        source_state="PREPARATION_REQUIRED",
        vacancy_status="LIVE",
        qualification_state="ACTIONABLE",
        verified_at="2026-09-11T08:00:00+00:00",
        evidence_digest="sha256:evidence",
        fit="APPLY",
        cv_adaptation="LIGHT",
        final_verifier=None,
        requirements=(),
        within_exact_ttl=False,
    )


def _write_registry(repo_root: Path) -> None:
    master = _master()
    research = repo_root / "research"
    research.mkdir(parents=True)
    (research / "CANDIDATE_EVIDENCE_REGISTRY.md").write_text(
        "| canonical_owner | provenance |\n"
        "| --- | --- |\n"
        "| Master resume | "
        "Google Doc `Synthetic Master`, document id `doc-1`, revision `rev-1`, "
        f"content hash `sha256:{master.master_content_hash}`, |\n",
        encoding="utf-8",
    )


def _write_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo_root = tmp_path / "repo"
    _write_registry(repo_root)

    spec = _spec()
    report = {
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "items": [
            {
                "opportunity_id": spec.opportunity_id,
                "vacancy_id": "42",
                "state": "PLANNED",
                "spec": dataclass_to_dict(spec),
                "plan_signature": plan_signature(spec),
            }
        ],
    }
    p1_input = {
        "master": {
            "documentId": "doc-1",
            "revisionId": "rev-1",
            "paragraphs": _paragraphs(),
        }
    }
    report_path = tmp_path / "m1-report.json"
    input_path = tmp_path / "p1-input.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    input_path.write_text(json.dumps(p1_input, ensure_ascii=False), encoding="utf-8")
    return repo_root, report_path, input_path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_operational_bridge_run_is_zero_write_and_preserves_expired_ttl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root, report_path, input_path = _write_inputs(tmp_path)
    monkeypatch.setattr(bridge_cli, "assert_hh_runtime_package_binding", lambda _root: Path("hh"))
    monkeypatch.setattr(
        bridge_cli,
        "load_hh_verification_evidence",
        lambda _root, verification_ids=None: (_evidence(),),
    )

    result = bridge_cli.run(
        report_path,
        input_path,
        verification_root=tmp_path / "verification",
        verification_ids=("verify-1",),
        expected_candidates=1,
        expected_m1_report_sha256=_sha256(report_path),
        expected_p1_input_sha256=_sha256(input_path),
        repo_root=repo_root,
    )

    assert result["authorization_state"] == "ZERO_WRITE_ONLY"
    assert result["write_mode"] == "READ_ONLY"
    assert result["external_write_count"] == 0
    assert result["candidate_count"] == 1
    assert result["summary"]["blocked"] == 1
    assert result["summary"]["blocker_freshness_expired"] == 1
    assert result["verification_id_count"] == 1


def test_operational_bridge_rejects_source_hash_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root, report_path, input_path = _write_inputs(tmp_path)
    monkeypatch.setattr(bridge_cli, "assert_hh_runtime_package_binding", lambda _root: Path("hh"))

    with pytest.raises(ValueError, match="M2_BRIDGE_SHA256_MISMATCH:M1_REPORT"):
        bridge_cli.run(
            report_path,
            input_path,
            verification_root=tmp_path / "verification",
            expected_m1_report_sha256="0" * 64,
            repo_root=repo_root,
        )


def test_operational_bridge_rejects_candidate_count_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root, report_path, input_path = _write_inputs(tmp_path)
    monkeypatch.setattr(bridge_cli, "assert_hh_runtime_package_binding", lambda _root: Path("hh"))
    monkeypatch.setattr(
        bridge_cli,
        "load_hh_verification_evidence",
        lambda _root, verification_ids=None: (_evidence(),),
    )

    with pytest.raises(ValueError, match="M2_BRIDGE_CANDIDATE_COUNT_MISMATCH:1!=39"):
        bridge_cli.run(
            report_path,
            input_path,
            verification_root=tmp_path / "verification",
            expected_candidates=39,
            repo_root=repo_root,
        )


def test_cli_main_reports_runtime_binding_failure_as_stopped_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, report_path, input_path = _write_inputs(tmp_path)

    def _blocked(*args, **kwargs):
        raise RuntimeBindingError("HH_RUNTIME_PACKAGE_PATH_MISMATCH")

    monkeypatch.setattr(bridge_cli, "run", _blocked)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "resume-adaptation-hh-m1-to-m2-dry-run",
            str(report_path),
            str(input_path),
            "--verification-root",
            str(tmp_path / "verification"),
        ],
    )

    assert bridge_cli.main() == 2
    error = json.loads(capsys.readouterr().err)
    assert error["state"] == "STOPPED_SAFE"
    assert error["write_mode"] == "READ_ONLY"
    assert error["external_write_count"] == 0
    assert error["authorization_state"] == "ZERO_WRITE_ONLY"
    assert error["error"] == "HH_RUNTIME_PACKAGE_PATH_MISMATCH"
