from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

import resume_adaptation.hh_native_field_contract_cli as field_cli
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
from resume_adaptation.variant_resolver import plan_signature


def _paragraphs() -> list[dict[str, object]]:
    return [
        {"text": "ОПЫТ РАБОТЫ", "startIndex": 1, "endIndex": 12, "tabId": "t.0"},
        {
            "text": "Synthetic private resume prose that must not reach the report.",
            "startIndex": 13,
            "endIndex": 75,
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
        vacancy_evidence_checked_at="2026-09-14T00:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )
    operation = AdaptationOperation(
        op_id="OP-1",
        type=OperationType.EMPHASIZE,
        section_id="EXPERIENCE",
        fact_refs=(fact_id,),
        vacancy_requirement_refs=("REQ-1",),
    )
    return build_spec(
        opportunity,
        master,
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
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


def test_m6_run_reports_shared_profile_isolation_without_writes(tmp_path: Path) -> None:
    repo_root, report_path, input_path = _write_inputs(tmp_path)

    result = field_cli.run(
        report_path,
        input_path,
        expected_candidates=1,
        expected_m1_report_sha256=_sha256(report_path),
        expected_p1_input_sha256=_sha256(input_path),
        repo_root=repo_root,
    )

    assert result["state"] == "PASS"
    assert result["write_mode"] == "READ_ONLY"
    assert result["authorization_state"] == "ZERO_WRITE_ONLY"
    assert result["external_write_count"] == 0
    assert result["materialization_authority"] is False
    assert result["candidate_count"] == 1
    assert result["baseline_section_count"] == 1
    assert result["baseline_unresolved_section_count"] == 0
    assert result["baseline_field_key_unproven_section_count"] == 1
    assert result["baseline_section_ownership_counts"] == {
        "PROFILE_SHARED_WITH_RESUME_VISIBILITY": 1
    }
    assert result["operation_count"] == 1
    assert result["shared_profile_operation_count"] == 1
    assert result["operation_blocker_counts"]["SHARED_PROFILE_ISOLATION_REQUIRED"] == 1
    item = result["items"][0]
    assert item["expected_content_hash"] is None
    assert item["materialization_authority"] is False
    assert item["section_count"] == 1
    serialized = json.dumps(result, ensure_ascii=False, sort_keys=True)
    assert "Synthetic private resume prose" not in serialized


def test_m6_run_rejects_source_hash_and_candidate_count_drift(tmp_path: Path) -> None:
    repo_root, report_path, input_path = _write_inputs(tmp_path)

    with pytest.raises(ValueError, match="M6_SHA256_MISMATCH:M1_REPORT"):
        field_cli.run(
            report_path,
            input_path,
            expected_m1_report_sha256="0" * 64,
            repo_root=repo_root,
        )

    with pytest.raises(ValueError, match="M6_CANDIDATE_COUNT_MISMATCH:1!=39"):
        field_cli.run(
            report_path,
            input_path,
            expected_candidates=39,
            repo_root=repo_root,
        )


def test_m6_run_rejects_non_read_only_source(tmp_path: Path) -> None:
    repo_root, report_path, input_path = _write_inputs(tmp_path)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["external_write_count"] = 1
    report_path.write_text(json.dumps(report), encoding="utf-8")

    with pytest.raises(ValueError, match="M6_M1_REPORT_WRITE_BOUNDARY_INVALID"):
        field_cli.run(report_path, input_path, repo_root=repo_root)


def test_m6_cli_failure_stays_stopped_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, report_path, input_path = _write_inputs(tmp_path)

    def _blocked(*args, **kwargs):
        raise ValueError("M6_TEST_FAILURE")

    monkeypatch.setattr(field_cli, "run", _blocked)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "resume-adaptation-hh-field-contract-dry-run",
            str(report_path),
            str(input_path),
        ],
    )

    assert field_cli.main() == 2
    error = json.loads(capsys.readouterr().err)
    assert error == {
        "authorization_state": "ZERO_WRITE_ONLY",
        "error": "M6_TEST_FAILURE",
        "external_write_count": 0,
        "materialization_authority": False,
        "schema_version": 1,
        "state": "STOPPED_SAFE",
        "write_mode": "READ_ONLY",
    }
