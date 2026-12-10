"""Synthetic dispatch checks: never access HH or Sheets."""
import json
from unittest.mock import Mock

import pytest

from hh_retrieval import vps_operator_cli as cli


@pytest.mark.parametrize("argv", [[], ["action2"], ["action3"], ["action4"],
    ["action4", "--consent", "c", "--replay-store", "r"],
    ["action1", "--mode", "unbounded"], ["action4", "--submit"]])
def test_required_arguments_fail_closed(argv):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2


def test_status_json_without_windows_environment(monkeypatch, capsys):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(cli.subprocess, "run", Mock(return_value=Mock(stdout="codex-cli 0.172.0")))
    assert cli.main(["status", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["codex_cli"] == "codex-cli 0.172.0"
    assert report["semantic_model"]
    assert report["extension_live_readiness"] == "NOT_PROBED"
    assert report["invalidation_store_status"] in {"VALID", "MISSING", "INVALID"}


@pytest.mark.parametrize("mode,command", [("routine", "run"), ("recover", "recover")])
def test_action1_dispatch(monkeypatch, mode, command):
    from hh_retrieval import operator_cli, verification_cli
    operator = Mock(return_value=0)
    verify = Mock(return_value=0)
    monkeypatch.setattr(operator_cli, "main", operator)
    monkeypatch.setattr(verification_cli, "main", verify)
    assert cli.main(["action1", "--mode", mode, "--json"]) == 0
    assert operator.call_args_list[0].args[0] == [command, "--json"]
    assert operator.call_args_list[1].args[0] == ["qualify", "--json"]
    verify.assert_called_once_with(["--sourcing-only", "--semantic-workers", "6", "--use-semantic-cache", "--json"])


def test_action1_stops_on_failure(monkeypatch):
    from hh_retrieval import operator_cli, verification_cli
    monkeypatch.setattr(operator_cli, "main", Mock(return_value=1))
    verify = Mock()
    monkeypatch.setattr(verification_cli, "main", verify)
    assert cli.main(["action1"]) == 1
    verify.assert_not_called()


def test_dry_run_no_dispatch(monkeypatch, capsys):
    from hh_retrieval import operator_cli
    dispatch = Mock()
    monkeypatch.setattr(operator_cli, "main", dispatch)
    assert cli.main(["action1", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["partitions"] == 36
    dispatch.assert_not_called()


@pytest.mark.parametrize("action,flags", [
    ("action2", ["--packet", "p", "--acceptances", "a", "--installed-root", "i", "--run-id", "r"]),
    ("action3", ["--targets", "t", "--create-store-if-missing"]),
    ("action4", ["--consent", "c", "--invalidation-store", "i", "--replay-store", "r", "--signing-key", "k"]),
])
def test_dispatch_and_safe_errors(monkeypatch, capsys, action, flags):
    handler = Mock(return_value={"status": "MOCK_PASS"})
    monkeypatch.setattr(cli, action, handler)
    assert cli.main([action, *flags, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "MOCK_PASS"
    if action == "action4":
        assert handler.call_args.args[0].preflight_only is True
    handler.side_effect = ValueError("private authenticated text")
    assert cli.main([action, *flags]) == 1
    output = capsys.readouterr().out
    assert "private authenticated text" not in output
    assert "STOPPED_SAFE" in output


def test_action3_service_dispatch(monkeypatch, tmp_path):
    from hh_retrieval import action3_targeted_refresh, phase10
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps([dict(opportunity_id="OPP-0001", vacancy_id="123456",
        exact_url="https://hh.ru/vacancy/123456", accepted_exact_jd_sha256="sha256:" + "a" * 64)]))
    service = Mock(return_value={"hh_submits": 0})
    monkeypatch.setattr(action3_targeted_refresh, "run_targeted_action3_refresh", service)
    monkeypatch.setattr(phase10, "Phase10GroundTruthStore", Mock())
    assert cli.main(["action3", "--targets", str(targets)]) == 0
    assert service.call_args.args[0][0].opportunity_id == "OPP-0001"
    assert service.call_args.kwargs["create_if_missing"] is False


def test_action2_service_dispatch(monkeypatch, tmp_path):
    from resume_adaptation import issue144_prepare_only, vps_application_runtime, vps_sheets_oauth_port
    packet = tmp_path / "packet.json"
    approvals = tmp_path / "approvals.json"
    packet.write_text('{}')
    approvals.write_text(json.dumps(dict(inspected_count=1, approved_targets=[], cover_acceptances={})))
    service = Mock(return_value={"hh_submits": 0})
    monkeypatch.setattr(issue144_prepare_only, "run_prepare_only", service)
    monkeypatch.setattr(vps_application_runtime, "build_vps_prepare_runtime", Mock())
    monkeypatch.setattr(vps_sheets_oauth_port, "vps_sheets_oauth_port", Mock())
    assert cli.main(["action2", "--packet", str(packet), "--acceptances", str(approvals),
                     "--installed-root", str(tmp_path), "--run-id", "test"]) == 0
    assert service.call_args.kwargs["mode"] == "PLAN_ONLY"


def test_action4_missing_files_never_pass(tmp_path):
    assert cli.main(["action4", "--consent", str(tmp_path / "missing"),
        "--replay-store", "missing", "--invalidation-store", "missing", "--signing-key", "missing"]) == 1


def test_action4_valid_preflight_does_not_consume_or_send(monkeypatch, tmp_path):
    from dataclasses import asdict
    from datetime import UTC, datetime, timedelta

    from resume_adaptation.semantic_authorized_submit import ApprovedTarget
    from resume_adaptation.semantic_p7_linux_consent import issue_linux_send_consent

    from hh_retrieval import action3_jd_invalidation

    tmp_path.chmod(0o700)
    now = datetime.now(UTC)
    key = tmp_path / "key"
    key.write_bytes(b"synthetic-key-for-unit-tests-only!!")
    key.chmod(0o600)
    consent = issue_linux_send_consent(
        targets=(ApprovedTarget("OPP-0001", "123456", "Company", "PM"),),
        bindings=(("OPP-0001", "sha256:" + "a" * 64, "sha256:" + "b" * 64, "family"),),
        presented_at=(now - timedelta(seconds=2)).isoformat(),
        approved_at=(now - timedelta(seconds=1)).isoformat(),
        expires_at=(now + timedelta(minutes=2)).isoformat(), max_sends=1,
        signing_key=key.read_bytes(), user_decision=lambda: True, now=now)
    packet = tmp_path / "consent.json"
    packet.write_text(json.dumps(asdict(consent)))
    replay = tmp_path / "replay.json"
    replay.write_text('[]')
    replay.chmod(0o600)
    guard = Mock()
    monkeypatch.setattr(action3_jd_invalidation, "assert_not_invalidated", guard)
    args = ["action4", "--consent", str(packet), "--signing-key", str(key),
            "--replay-store", str(replay), "--invalidation-store", str(tmp_path / "store")]
    assert cli.main(args) == 0
    guard.assert_called_once()
    assert replay.read_text() == '[]'
    guard.side_effect = ValueError("invalidated")
    assert cli.main(args) == 1
    assert replay.read_text() == '[]'


def test_entrypoint_has_no_windows_dependencies():
    from pathlib import Path
    source = Path(cli.__file__).read_text()
    assert "LOCALAPPDATA" not in source
    assert "WinDLL" not in source
    wrapper = Path(__file__).resolve().parents[3] / "hh-vps"
    assert wrapper.stat().st_mode & 0o111
    assert '-m hh_retrieval.vps_operator_cli "$@"' in wrapper.read_text()


def test_action3_unknown_receipt_is_not_success(monkeypatch):
    monkeypatch.setattr(cli, "action3", Mock(return_value={"items": [{"state": "UNKNOWN"}]}))
    assert cli.main(["action3", "--targets", "synthetic"]) == 1
