from __future__ import annotations

import json
import time
from pathlib import Path

from hh_retrieval.activity_progress import activity_progress
from hh_retrieval import qualification_progress_cli, verification_cli
from hh_retrieval.verification_models import VerificationResult, VerificationState


def test_activity_progress_emits_human_heartbeat_and_stops_before_final(capsys) -> None:
    with activity_progress(
        operation="test",
        label="Working...",
        enabled=True,
        heartbeat_seconds=0.05,
    ):
        time.sleep(0.07)
    print("Final")

    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "Working..."
    assert any(line.startswith("[HH test] | working | elapsed ") for line in lines[1:-1])
    assert lines[-1] == "Final"


def test_activity_progress_is_silent_when_disabled(capsys) -> None:
    with activity_progress(operation="test", label="Working...", enabled=False):
        pass
    assert capsys.readouterr().out == ""


def test_qualification_progress_wrapper_keeps_final_output_after_progress(monkeypatch, capsys) -> None:
    def fake_main(argv):
        assert argv == ["qualify"]
        print("Qualification complete")
        print("4 actionable IDs")
        return 0

    monkeypatch.setattr(qualification_progress_cli.operator_cli, "main", fake_main)

    assert qualification_progress_cli.main([]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines == [
        "Qualifying vacancies...",
        "Qualification complete",
        "4 actionable IDs",
    ]


def test_qualification_progress_wrapper_json_is_machine_clean(monkeypatch, capsys) -> None:
    def fake_main(argv):
        assert argv == ["qualify", "--json"]
        print(json.dumps({"state": "QUALIFICATION_COMPLETE", "reason_code": "NONE"}))
        return 0

    monkeypatch.setattr(qualification_progress_cli.operator_cli, "main", fake_main)

    assert qualification_progress_cli.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == "QUALIFICATION_COMPLETE"


def test_verification_human_progress_precedes_final_result(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        verification_cli,
        "verify",
        lambda **kwargs: VerificationResult(
            state=VerificationState.NO_TARGETS,
            verification_id=None,
            source_qualification_id="qual-test",
            source_candidate_batch_digest="sha256:" + "a" * 64,
            counts={"targets": 0},
        ),
    )

    assert verification_cli.main([]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines == [
        "Verifying exact vacancies...",
        "MVP-C verification complete",
        "0 ACTIONABLE/HOLD_VERIFY vacancies to verify",
    ]


def test_verification_json_progress_is_machine_clean(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        verification_cli,
        "verify",
        lambda **kwargs: VerificationResult(
            state=VerificationState.NO_TARGETS,
            verification_id=None,
            source_qualification_id="qual-test",
            source_candidate_batch_digest="sha256:" + "a" * 64,
            counts={"targets": 0},
        ),
    )

    assert verification_cli.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == VerificationState.NO_TARGETS.value


def test_root_powershell_routes_qualify_and_verify_progress_entrypoints() -> None:
    script = Path(__file__).resolve().parents[3] / "hh.ps1"
    text = script.read_text(encoding="utf-8")
    assert '$delegateArgs[0] -eq "qualify"' in text
    assert 'hh_retrieval.qualification_progress_cli' in text
    assert '$delegateArgs[0] -eq "verify"' in text
    assert 'hh_retrieval.verification_cli' in text
