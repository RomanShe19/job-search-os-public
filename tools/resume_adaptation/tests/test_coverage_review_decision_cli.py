from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import resume_adaptation.coverage_review_decision_cli as decision_cli


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
            "utf-8"
        )
    )


def _m7_artifacts(runtime: Path) -> tuple[Path, Path]:
    private_path = runtime / "private" / "m7.local.json"
    private = {
        "schema_version": 1,
        "source_contract_ref": "coverage-review-packet-v1",
        "classification": "LOCAL_PRIVATE_HUMAN_REVIEW",
        "shareable": False,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "human_approval_authority": False,
        "review_case_count": 1,
        "review_state": "PENDING_HUMAN_REVIEW",
        "source_m1_report_sha256": "1" * 64,
        "source_p1_input_sha256": "2" * 64,
        "master_document_id": "master-doc",
        "master_revision_id": "master-rev",
        "master_content_hash": "3" * 64,
        "items": [
            {
                "opportunity_id": "OPP-1",
                "vacancy_id": "101",
                "company_name": "Private Company",
                "vacancy_title": "Private Role",
                "spec_id": "RAS-OPP-1-aaaa",
                "plan_signature": "plan-1",
                "review_state": "PENDING_HUMAN_REVIEW",
                "operations": [
                    {
                        "op_id": "op-select",
                        "type": "SELECT",
                        "section_id": "SKILLS",
                        "rationale": "Private rationale",
                        "semantic_warning": "Non-targeted facts are NOT presumed omitted.",
                        "targeted_facts": [
                            {"fact_id": "f1", "section_id": "SKILLS", "text": "Fact one"}
                        ],
                        "non_targeted_baseline_facts": [
                            {"fact_id": "f2", "section_id": "SKILLS", "text": "Fact two"}
                        ],
                        "vacancy_requirements": [
                            {
                                "requirement_ref": "REQ-1",
                                "requirement": "Private requirement",
                                "assessment": "CONFIRMED",
                            }
                        ],
                    }
                ],
                "material_gaps": [],
                "checklist": ["Review coverage."],
            }
        ],
    }
    _write_json(private_path, private)
    private_sha = hashlib.sha256(private_path.read_bytes()).hexdigest()

    safe_path = runtime / "m7-safe.json"
    safe = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "coverage-review-packet-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "human_approval_authority": False,
        "review_case_count": 1,
        "pending_review_case_count": 1,
        "private_packet_sha256": private_sha,
        "source_m1_report_sha256": "1" * 64,
        "source_p1_input_sha256": "2" * 64,
        "master_document_id": "master-doc",
        "master_revision_id": "master-rev",
        "master_content_hash": "3" * 64,
        "items": [
            {
                "opportunity_id": "OPP-1",
                "vacancy_id": "101",
                "spec_id": "RAS-OPP-1-aaaa",
                "spec_hash": "4" * 64,
                "plan_signature": "plan-1",
                "review_state": "PENDING_HUMAN_REVIEW",
            }
        ],
    }
    _write_json(safe_path, safe)
    return safe_path, private_path


def test_runtime_path_boundary_rejects_escape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    monkeypatch.setattr(decision_cli, "_RUNTIME_ROOT", runtime.resolve())
    outside = tmp_path / "outside.local.json"
    outside.write_text("{}", encoding="utf-8")

    with pytest.raises(decision_cli.CoverageDecisionCliError, match="M8_PATH_OUTSIDE"):
        decision_cli._assert_runtime_path(outside, local_suffix=True, must_exist=True)


def test_approval_requires_second_explicit_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = iter(["a", "not-approved", "a", "APPROVE"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert (
        decision_cli._prompt_decision("OPP-1").value
        == "APPROVE_COVERAGE"
    )


def test_interactive_capture_writes_safe_and_private_decision_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    monkeypatch.setattr(decision_cli, "_RUNTIME_ROOT", runtime.resolve())
    safe_path, private_path = _m7_artifacts(runtime)
    safe_output = runtime / "m8-safe.json"
    private_output = runtime / "private" / "m8-decisions.local.json"
    answers = iter(["a", "APPROVE"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    result = decision_cli.run_interactive(
        safe_path,
        private_path,
        safe_output_path=safe_output,
        private_decision_output_path=private_output,
    )

    assert result["state"] == "PASS"
    assert result["approved_coverage_count"] == 1
    assert result["coverage_gate_clear_count"] == 1
    assert result["coverage_review_decision_authority"] is True
    assert result["materialization_authority"] is False
    assert safe_output.is_file()
    assert private_output.is_file()
    safe_text = safe_output.read_text(encoding="utf-8")
    assert "Private Company" not in safe_text
    assert "Private Role" not in safe_text
    assert "Private rationale" not in safe_text
    assert "Private requirement" not in safe_text
    safe = json.loads(safe_text)
    assert safe["private_decision_record_persisted_under_runtime"] is True
    assert safe["private_decision_record_sha256"] == hashlib.sha256(
        private_output.read_bytes()
    ).hexdigest()


def test_abort_happens_before_any_decision_output_is_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    monkeypatch.setattr(decision_cli, "_RUNTIME_ROOT", runtime.resolve())
    safe_path, private_path = _m7_artifacts(runtime)
    safe_output = runtime / "m8-safe.json"
    private_output = runtime / "private" / "m8-decisions.local.json"
    monkeypatch.setattr("builtins.input", lambda prompt="": "q")

    with pytest.raises(KeyboardInterrupt):
        decision_cli.run_interactive(
            safe_path,
            private_path,
            safe_output_path=safe_output,
            private_decision_output_path=private_output,
        )

    assert not safe_output.exists()
    assert not private_output.exists()
