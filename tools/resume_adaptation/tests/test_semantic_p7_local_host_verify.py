"""Zero-network checks for the Windows one-command no-send host entrypoint."""
from __future__ import annotations

from pathlib import Path

import pytest

import resume_adaptation.semantic_p7_local_host_verify as subject
from resume_adaptation.semantic_authorized_submit import P7Stop
from resume_adaptation.semantic_p7_google_desktop import P7DesktopOAuthError
from resume_adaptation.semantic_p7_local_sheets_preflight import LocalP7SheetsPreflightError


class StubPort:
    def __init__(self, session: object) -> None:
        self.session = session

    def batch_update(self, **_kw: object) -> None:
        raise AssertionError("READONLY_WRITER_MUST_NEVER_BE_CALLED")


def setup_provenance(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    events: list[str] = []

    def windows() -> tuple[str, int]:
        events.append("windows")
        return ("user", 1)

    def session(*, state: Path, client_config: Path) -> tuple[object, object, object]:
        events.append("oauth")
        assert client_config == state / "client_oauth_desktop.json"
        return (object(), object(), object())

    def preflight(port: StubPort) -> None:
        events.append("read")
        assert isinstance(port, StubPort)

    monkeypatch.setattr(subject, "_interactive_windows_session", windows)
    monkeypatch.setattr(subject, "_private_state_dir", lambda: Path("mockstate"))
    monkeypatch.setattr(subject, "verified_session", session)
    monkeypatch.setattr(subject, "P7GoogleReadOnlyPort", StubPort)
    monkeypatch.setattr(subject, "verify_connected_p7_readonly", preflight)
    return events


def test_nosend_host_verifies_windows_then_google_then_sheets(monkeypatch):
    events = setup_provenance(monkeypatch)
    subject.verify_local_host_nosend()
    assert events == ["windows", "oauth", "read"]


@pytest.mark.parametrize("session", [("", 1), ("user", -1), ("user", True)])
def test_nosend_rejects_invalid_session_identity_before_google(monkeypatch, session):
    events = setup_provenance(monkeypatch)
    monkeypatch.setattr(subject, "_interactive_windows_session", lambda: session)
    with pytest.raises(subject.P7LocalHostVerificationError, match="SESSION_UNVERIFIED"):
        subject.verify_local_host_nosend()
    assert events == []


@pytest.mark.parametrize("error", [
    P7Stop("P7_WINDOWS_SESSION_NOT_ACTIVE"),
    P7DesktopOAuthError("P7_GOOGLE_DESKTOP_TOKEN_REFRESH_FAILED"),
    LocalP7SheetsPreflightError("P7_LOCAL_HISTORY_READBACK_DRIFT"),
    subject.P7LocalHostVerificationError("P7_LOCAL_WINDOWS_SESSION_UNVERIFIED"),
])
def test_nosend_failures_stop_closed_without_traceback(monkeypatch, capsys, error):
    setup_provenance(monkeypatch)
    monkeypatch.setattr(subject, "verify_local_host_nosend", lambda: (_ for _ in ()).throw(error))
    assert subject.main(()) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("P7_LOCAL_HOST_BLOCKED:")
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("args", [("send",), ("--send",), ("--approve",),
                                   ("--write",), ("OPP-0064",), ("verify",)])
def test_nosend_rejects_cli_flags_before_identity_check(monkeypatch, capsys, args):
    called = []
    monkeypatch.setattr(subject, "verify_local_host_nosend", lambda: called.append(True))
    assert subject.main(args) == 2
    assert called == []
    assert "UNSUPPORTED_ARGUMENT" in capsys.readouterr().err


def test_nosend_main_success_exposes_only_safe_result(monkeypatch, capsys):
    events = setup_provenance(monkeypatch)
    assert subject.main(()) == 0
    assert events == ["windows", "oauth", "read"]
    assert capsys.readouterr().out.splitlines() == [
        "P7_LOCAL_TRUSTED_HOST_NOSEND_PASS",
        "P7_GOOGLE_PRODUCTION_WRITES_DISABLED",
        "P7_NO_HH_SUBMIT",
    ]


def test_nosend_pyentry_does_not_import_native_writer_source():
    text = Path(subject.__file__).read_text(encoding="utf-8")
    for fragment in ("NativeP7HH", "run_trusted_p7", "submit_once(", "P7GoogleWriteTransport",
                     "P7LocalReceiptBoundPort", "windows_send_authority("):
        assert fragment not in text


def test_windows_launcher_exposes_only_readonly_modes():
    root_launcher = Path(__file__).resolve().parents[3] / "p7.ps1"
    content = root_launcher.read_text(encoding="utf-8")
    assert "ValidateSet('verify', 'audit-recovery', 'hh-readonly')" in content
    assert "-m resume_adaptation.semantic_p7_local_host_verify" in content
    assert "-m resume_adaptation.semantic_p7_recovery_audit" in content
    assert "-m resume_adaptation.semantic_p7_hh_exact_readonly" in content
    assert "P7_HH_READONLY_REJECTS_RECOVERY_ARGUMENTS" in content
    assert "P7_VERIFY_REJECTS_RECOVERY_ARGUMENTS" in content
    assert "P7_RECOVERY_REQUIRES_EXACT_STATE_ROOT_AND_OPP" in content
    assert "P7_RECOVERY_STATE_ROOT_NOT_FOUND" in content
    for forbidden in (
        "run_trusted_p7", "semantic_p7_google_write_transport", "submit_once",
        "P7GoogleWriteTransport", "P7LocalReceiptBoundPort", "-Mode send",
    ):
        assert forbidden not in content
