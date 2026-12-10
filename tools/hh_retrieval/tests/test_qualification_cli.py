from __future__ import annotations

import json

import hh_retrieval.operator_cli as cli
from hh_retrieval.qualification_models import (
    QualificationReasonCode,
    QualificationResult,
    QualificationState,
)
from hh_retrieval.qualification_service import QualificationServiceError


def _result() -> QualificationResult:
    return QualificationResult(
        state=QualificationState.RESULTS_READY,
        qualification_id="qual-20260902T120000-test",
        source_operation_id="op-hh-inc-test",
        source_retrieval_run_id="hh-inc-test",
        source_candidate_batch_digest="sha256:" + "a" * 64,
        counts={
            "input": 4,
            "exact_history_duplicates": 1,
            "same_role_history": 1,
            "semantic_evaluated": 2,
            "actionable": 1,
            "skip_scope": 0,
            "hold_verify": 1,
            "deferred_jit_limit": 1,
        },
        actionable_ids=("202",),
        artifact_ref="runs/qual-20260902T120000-test/qualification.json",
        output_digest="sha256:" + "b" * 64,
        pipeline_snapshot_digest="sha256:" + "c" * 64,
        policy_digest="sha256:" + "d" * 64,
        profile_digest="sha256:" + "e" * 64,
        adapter_ref="adapter-v1",
        model_ref="model-v1",
        reason_code=QualificationReasonCode.NONE,
    )


def test_qualify_machine_output_is_narrow_and_contains_actionable_ids(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "qualify", lambda **_kwargs: _result())

    exit_code = cli.main(["qualify", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["state"] == "QUALIFICATION_RESULTS_READY"
    assert payload["actionable_ids"] == ["202"]
    assert "profile_text" not in payload
    assert "pipeline_rows" not in payload
    assert "candidate" not in payload


def test_qualify_human_output_contains_counts_not_vacancy_text(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "qualify", lambda **_kwargs: _result())

    exit_code = cli.main(["qualify"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "Qualification complete" in output
    assert "1 history duplicates excluded" in output
    assert "1 actionable IDs" in output
    assert "202" not in output
    assert "Example" not in output


def test_qualify_failure_hides_exception_detail(monkeypatch, capsys) -> None:
    def fail(**_kwargs):
        raise QualificationServiceError(
            "C:\\Users\\secret\\profile.md token=should-not-leak",
            QualificationReasonCode.PROFILE_CONTEXT_INVALID,
        )

    monkeypatch.setattr(cli, "qualify", fail)

    exit_code = cli.main(["qualify", "--json"])
    output = capsys.readouterr().out
    payload = json.loads(output)

    assert exit_code == 2
    assert payload == {
        "reason_code": "PROFILE_CONTEXT_INVALID",
        "state": "QUALIFICATION_STOPPED_SAFE",
    }
    assert "secret" not in output
    assert "token" not in output


def test_existing_mvp_a_default_command_remains_run(monkeypatch) -> None:
    called = {"run": 0}

    def fake_run(_root=None):
        called["run"] += 1
        from hh_retrieval.operator_models import OperationMode, OperationResult, OperationState

        return OperationResult(
            operation_id="op-hh-inc-test",
            mode=OperationMode.ROUTINE,
            state=OperationState.NO_CHANGES,
            retrieval_run_id="hh-inc-test",
            counts={"new": 0, "changed": 0, "unchanged": 1, "ready": 0},
        )

    monkeypatch.setattr(cli, "run", fake_run)

    assert cli.main([]) == 0
    assert called["run"] == 1
