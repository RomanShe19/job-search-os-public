import json
from types import SimpleNamespace

import pytest

import resume_adaptation.hh_dry_run_cli as hh_cli
from resume_adaptation.errors import ResumeAdaptationError, SourceSnapshotError
from resume_adaptation.hashing import stable_hash
from resume_adaptation.hh_dry_run_cli import (
    _assert_verified_qualification_provenance_before_model_calls,
    _pipeline_rows,
)


def test_pipeline_rows_reject_nested_cell_values_instead_of_stringifying() -> None:
    with pytest.raises(ValueError, match="PIPELINE_CELL_TYPE_INVALID"):
        _pipeline_rows({"pipeline_rows": [["header"], [{"unexpected": "object"}]]})


def test_pipeline_rows_preserve_supported_scalar_sheet_values() -> None:
    rows = _pipeline_rows({"pipeline_rows": [["a", "b", "c"], [True, 7, 1.5]]})
    assert rows[1] == ["TRUE", "7", "1.5"]


def test_verified_hold_verify_qualification_provenance_is_allowed() -> None:
    evidence = SimpleNamespace(
        vacancy_id="42",
        qualification_state="HOLD_VERIFY",
        has_resume_planning_decision=True,
    )
    _assert_verified_qualification_provenance_before_model_calls((evidence,))


def test_impossible_verified_qualification_provenance_fails_before_model_calls() -> None:
    evidence = SimpleNamespace(
        vacancy_id="42",
        qualification_state="SKIP_SCOPE",
        has_resume_planning_decision=True,
    )
    with pytest.raises(ResumeAdaptationError, match="HH_QUALIFICATION_PROVENANCE_INVALID"):
        _assert_verified_qualification_provenance_before_model_calls((evidence,))


def test_operational_hh_run_rejects_tampered_master_before_evidence_or_model_calls(
    tmp_path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    research = repo / "research"
    research.mkdir(parents=True)

    normalized = [
        {"tab_id": "t.0", "start": 1, "end": 17, "text": "Delivery Manager"}
    ]
    content_hash = "sha256:" + stable_hash(
        {"document_id": "doc-1", "paragraphs": normalized}
    )
    (research / "CANDIDATE_EVIDENCE_REGISTRY.md").write_text(
        "# Candidate Evidence Registry\n\n"
        "| signal_id | domain | safe_claim | canonical_owner | provenance | allowed_use | forbidden_inference |\n"
        "|---|---|---|---|---|---|---|\n"
        "| SIG-MASTER | delivery | claim | Master resume | "
        "Google Doc `Master CV`, document id `doc-1`, revision `rev-1`, "
        f"content hash `{content_hash}`, read 10.09.2026 | use | no inference |\n",
        encoding="utf-8",
    )

    input_path = tmp_path / "p1-input.json"
    input_path.write_text(
        json.dumps(
            {
                "master": {
                    "documentId": "doc-1",
                    "revisionId": "rev-1",
                    "paragraphs": [
                        {
                            "text": "Senior Delivery Manager",
                            "startIndex": 1,
                            "endIndex": 24,
                            "tabId": "t.0",
                        }
                    ],
                },
                "pipeline_rows": [["Opportunity ID"]],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    calls = {"evidence": 0, "planner": 0}

    monkeypatch.setattr(hh_cli, "assert_hh_runtime_package_binding", lambda _root: None)

    def _unexpected_evidence_call(*_args, **_kwargs):
        calls["evidence"] += 1
        raise AssertionError("verification evidence must not be read after master integrity failure")

    def _unexpected_planner_call(*_args, **_kwargs):
        calls["planner"] += 1
        raise AssertionError("planner must not run after master integrity failure")

    monkeypatch.setattr(hh_cli, "load_hh_verification_evidence", _unexpected_evidence_call)
    monkeypatch.setattr(hh_cli, "run_hh_planning_dry_run", _unexpected_planner_call)

    with pytest.raises(SourceSnapshotError, match="accepted pinned snapshot"):
        hh_cli.run(
            input_path,
            verification_root=tmp_path / "unused-verification-root",
            repo_root=repo,
        )

    assert calls == {"evidence": 0, "planner": 0}
