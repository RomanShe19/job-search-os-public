from __future__ import annotations

import io

from hh_retrieval.contracts import SessionState
from hh_retrieval.phase1 import Phase1SafeReport, main


class NonTtyInput(io.StringIO):
    def isatty(self) -> bool:
        return False


def test_cli_blocks_live_network_without_explicit_flags(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.stdin", NonTtyInput("Cookie: hhtoken=secret"))

    exit_code = main([])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "RUNTIME_BLOCKED" in captured.err
    assert "secret" not in captured.err
    assert captured.out == ""


def test_cli_emits_only_safe_json_on_ready(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.stdin", NonTtyInput("Cookie: hhtoken=super-secret"))
    monkeypatch.setattr(
        "hh_retrieval.phase1.validate_session_once",
        lambda material, **_kwargs: Phase1SafeReport(
            state=SessionState.READY,
            failure=None,
            host=material.host,
            source_kind=material.source_kind.value,
            reason="validated",
        ),
    )

    exit_code = main(["--live", "--ack-platform-risk"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert '"state": "SESSION_READY"' in captured.out
    assert "super-secret" not in captured.out
    assert "super-secret" not in captured.err


def test_cli_hides_unexpected_exception_text(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.stdin", NonTtyInput("Cookie: hhtoken=super-secret"))

    def fail(_material, **_kwargs):
        raise RuntimeError("request failed with Cookie: hhtoken=super-secret")

    monkeypatch.setattr("hh_retrieval.phase1.validate_session_once", fail)

    exit_code = main(["--live", "--ack-platform-risk"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "UNEXPECTED_ERROR" in captured.err
    assert "super-secret" not in captured.err
    assert "super-secret" not in captured.out
