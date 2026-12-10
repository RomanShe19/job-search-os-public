from __future__ import annotations

import json

from hh_retrieval import operator_progress_cli, qualification_progress_cli, verification_cli
from hh_retrieval.qualification_state import validate_qualification_root
from hh_retrieval.qualification_work_state import ProcessLock


def test_raw_qualify_fails_fast_while_process_lock_is_held(tmp_path, capsys) -> None:
    qroot = validate_qualification_root(tmp_path / "qualification")
    with ProcessLock(qroot):
        exit_code = qualification_progress_cli.main(
            ["--qualification-root", str(qroot), "--json"]
        )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert payload["state"] == "QUALIFICATION_STOPPED_SAFE"
    assert payload["reason_code"] == "QUALIFICATION_BUSY"


def test_raw_verify_fails_fast_while_process_lock_is_held(tmp_path, capsys) -> None:
    qroot = validate_qualification_root(tmp_path / "qualification")
    with ProcessLock(qroot):
        exit_code = verification_cli.main(
            ["--qualification-root", str(qroot), "--json"]
        )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert payload["state"] == "VERIFICATION_STOPPED_SAFE"
    assert payload["reason_code"] == "VERIFICATION_BUSY"


def test_raw_run_fails_fast_while_process_lock_is_held(tmp_path, capsys) -> None:
    qroot = validate_qualification_root(tmp_path / "qualification")
    with ProcessLock(qroot):
        exit_code = operator_progress_cli.main(
            ["run", "--qualification-root", str(qroot), "--json"]
        )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert payload["state"] == "STOPPED_SAFE"
    assert payload["reason_code"] == "OPERATOR_BUSY"


def test_raw_recover_fails_fast_while_process_lock_is_held(tmp_path, capsys) -> None:
    qroot = validate_qualification_root(tmp_path / "qualification")
    with ProcessLock(qroot):
        exit_code = operator_progress_cli.main(
            ["recover", "--qualification-root", str(qroot), "--json"]
        )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert payload["state"] == "STOPPED_SAFE"
    assert payload["reason_code"] == "OPERATOR_BUSY"
