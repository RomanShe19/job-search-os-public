"""Synthetic-only tests for the issue 147 local OAuth setup helper."""
from __future__ import annotations

import json
import stat
import sys
from types import SimpleNamespace

import pytest

from resume_adaptation import issue147_google_oauth_setup as mod


def client_config() -> dict:
    return {"installed": {"client_id": "synthetic.apps.googleusercontent.com",
        "client_secret": "SYNTHETIC_SECRET",
        "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"]}}


def token() -> dict:
    return {"client_id": client_config()["installed"]["client_id"],
        "client_secret": "SYNTHETIC_SECRET", "refresh_token": "SYNTHETIC_REFRESH",
        "token": "SYNTHETIC_ACCESS", "scopes": [mod.SHEETS_SCOPE]}


def put_client(path):
    path.write_text(json.dumps(client_config()), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_setup_pkce_loopback_exact_scope_and_private_storage(tmp_path, monkeypatch, capsys):
    source = put_client(tmp_path / "source.json")
    calls = []

    class Flow:
        code_verifier = None

        @classmethod
        def from_client_config(cls, config, scopes):
            calls.append((config, scopes))
            assert scopes == [mod.SHEETS_SCOPE]
            return cls()

        def run_local_server(self, **kwargs):
            calls.append((self.code_verifier, kwargs))
            return SimpleNamespace(to_json=lambda: json.dumps(token()), granted_scopes=[mod.SHEETS_SCOPE])

    monkeypatch.setitem(sys.modules, "google_auth_oauthlib", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", SimpleNamespace(InstalledAppFlow=Flow))
    destination = tmp_path / "private"
    mod.setup(client_json=source, state_dir=destination)
    verifier, options = calls[1]
    assert verifier and options["host"] == "127.0.0.1" and options["port"] == 0
    assert options["timeout_seconds"] == 180 and options["open_browser"] is True
    assert options["access_type"] == "offline" and options["prompt"] == "consent"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    for name in (mod.CLIENT_NAME, mod.TOKEN_NAME):
        assert stat.S_IMODE((destination / name).stat().st_mode) == 0o600
    assert json.loads((destination / mod.TOKEN_NAME).read_text())["scopes"] == [mod.SHEETS_SCOPE]
    output = capsys.readouterr().out
    assert "SYNTHETIC" not in output and "auth code" not in output.lower()


def test_rejects_broader_scope_before_persisting(tmp_path, monkeypatch):
    source = put_client(tmp_path / "source.json")

    class Flow:
        @staticmethod
        def from_client_config(config, scopes):
            assert scopes == [mod.SHEETS_SCOPE]
            return Flow()

        def run_local_server(self, **kwargs):
            extra = "https://www.googleapis.com/auth/drive"
            return SimpleNamespace(to_json=lambda: json.dumps({**token(), "scopes": [mod.SHEETS_SCOPE, extra]}),
                                   granted_scopes=[mod.SHEETS_SCOPE, extra])

    monkeypatch.setitem(sys.modules, "google_auth_oauthlib", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", SimpleNamespace(InstalledAppFlow=Flow))
    destination = tmp_path / "private"
    with pytest.raises(mod.SetupError, match="OAUTH_SCOPE_OR_TOKEN_INVALID"):
        mod.setup(client_json=source, state_dir=destination)
    assert not (destination / mod.TOKEN_NAME).exists()
    assert not (destination / mod.CLIENT_NAME).exists()


def test_rejects_missing_effective_grant_even_when_token_scope_claims_sheets(tmp_path, monkeypatch):
    source = put_client(tmp_path / "source.json")

    class Flow:
        @staticmethod
        def from_client_config(config, scopes):
            return Flow()

        def run_local_server(self, **kwargs):
            return SimpleNamespace(to_json=lambda: json.dumps(token()), granted_scopes=None)

    monkeypatch.setitem(sys.modules, "google_auth_oauthlib", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", SimpleNamespace(InstalledAppFlow=Flow))
    with pytest.raises(mod.SetupError, match="OAUTH_SCOPE_OR_TOKEN_INVALID"):
        mod.setup(client_json=source, state_dir=tmp_path / "private")


def test_oauth_failure_exception_details_are_redacted_and_logger_restored(tmp_path, monkeypatch, capsys):
    source = put_client(tmp_path / "source.json")
    secret_failure = RuntimeError("SYNTHETIC_AUTH_CODE SYNTHETIC_SECRET")

    class Flow:
        @staticmethod
        def from_client_config(config, scopes):
            return Flow()

        def run_local_server(self, **kwargs):
            raise secret_failure

    monkeypatch.setitem(sys.modules, "google_auth_oauthlib", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", SimpleNamespace(InstalledAppFlow=Flow))
    prior = (mod.logging.getLogger("google_auth_oauthlib").level,
             mod.logging.getLogger("google_auth_oauthlib").disabled)
    with pytest.raises(mod.SetupError, match="OAUTH_CONSENT_FAILED") as error:
        mod.setup(client_json=source, state_dir=tmp_path / "private")
    assert error.value.__cause__ is None
    logger = mod.logging.getLogger("google_auth_oauthlib")
    assert (logger.level, logger.disabled) == prior
    assert "SYNTHETIC" not in capsys.readouterr().err


def test_existing_state_refused_without_overwrite(tmp_path):
    source = put_client(tmp_path / "source.json")
    destination = tmp_path / "private"
    destination.mkdir(mode=0o700)
    marker = destination / mod.TOKEN_NAME
    marker.write_text("SYNTHETIC_EXISTING", encoding="utf-8")
    marker.chmod(0o600)
    with pytest.raises(mod.SetupError, match="OAUTH_STATE_EXISTS_REFUSED"):
        mod.setup(client_json=source, state_dir=destination)
    assert marker.read_text(encoding="utf-8") == "SYNTHETIC_EXISTING"


def test_client_secret_redaction_on_failure(tmp_path, capsys):
    source = tmp_path / "bad.json"
    invalid = client_config()
    invalid["installed"]["redirect_uris"] = ["https://example.invalid/callback"]
    source.write_text(json.dumps(invalid), encoding="utf-8")
    source.chmod(0o600)
    assert mod.main(["--client-json", str(source), "--state-dir", str(tmp_path / "state")]) == 2
    output = capsys.readouterr().err
    assert "OAUTH_DESKTOP_CLIENT_INVALID" in output
    assert "SYNTHETIC_SECRET" not in output and "example.invalid" not in output


@pytest.mark.parametrize("granted", [None, [mod.SHEETS_SCOPE, "https://www.googleapis.com/auth/drive"]])
def test_rejects_absent_or_wider_granted_scopes(tmp_path, monkeypatch, granted):
    source = put_client(tmp_path / "source.json")

    class Flow:
        @staticmethod
        def from_client_config(config, scopes):
            return Flow()

        def run_local_server(self, **kwargs):
            return SimpleNamespace(to_json=lambda: json.dumps(token()), granted_scopes=granted)

    monkeypatch.setitem(sys.modules, "google_auth_oauthlib", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", SimpleNamespace(InstalledAppFlow=Flow))
    with pytest.raises(mod.SetupError, match="OAUTH_SCOPE_OR_TOKEN_INVALID"):
        mod.setup(client_json=source, state_dir=tmp_path / "private")


def test_directory_descriptor_closed_after_initial_check_failure(tmp_path, monkeypatch):
    source = put_client(tmp_path / "source.json")
    real_open = mod._open_state_directory
    opened = []

    def tracked(path):
        fd = real_open(path)
        opened.append(fd)
        return fd

    monkeypatch.setattr(mod, "_open_state_directory", tracked)
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / mod.TOKEN_NAME).symlink_to(source)
    with pytest.raises(mod.SetupError, match="OAUTH_FILE_UNSAFE"):
        mod.setup(client_json=source, state_dir=tmp_path / "private")
    with pytest.raises(OSError):
        mod.os.fstat(opened[0])


def test_invalid_payload_is_rejected_before_opening_output(tmp_path, monkeypatch):
    put_client(tmp_path / "source.json")
    called = []
    monkeypatch.setattr(mod.os, "open", lambda *args, **kwargs: called.append(args) or 999)
    with pytest.raises(mod.SetupError, match="OAUTH_TOKEN_INVALID"):
        mod._write_new_private(55, mod.TOKEN_NAME, b"")
    assert called == []


def test_oauth_logger_family_levels_and_disabled_flags_restore(tmp_path, monkeypatch):
    source = put_client(tmp_path / "source.json")
    loggers = [mod.logging.getLogger(name) for name in (
        "requests_oauthlib", "oauthlib", "oauthlib.oauth2", "google_auth_oauthlib.flow")]
    before = [(logger.level, logger.disabled) for logger in loggers]
    for i, logger in enumerate(loggers):
        logger.setLevel(10 + i)
        logger.disabled = i % 2 == 1

    class Flow:
        @staticmethod
        def from_client_config(config, scopes):
            return Flow()

        def run_local_server(self, **kwargs):
            assert all(logger.level >= mod.logging.WARNING for logger in loggers)
            return SimpleNamespace(to_json=lambda: json.dumps(token()), granted_scopes=[mod.SHEETS_SCOPE])


    monkeypatch.setitem(sys.modules, "google_auth_oauthlib", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", SimpleNamespace(InstalledAppFlow=Flow))
    try:
        mod.setup(client_json=source, state_dir=tmp_path / "state")
        assert [(logger.level, logger.disabled) for logger in loggers] == [
            (10 + i, i % 2 == 1) for i, logger in enumerate(loggers)]
    finally:
        for logger, (level, disabled) in zip(loggers, before):
            logger.setLevel(level)
            logger.disabled = disabled


def test_filesystem_cli_error_is_stable_and_sanitized(tmp_path, monkeypatch, capsys):
    def fail(**kwargs):
        raise OSError("/sensitive/path SYNTHETIC_SECRET")

    monkeypatch.setattr(mod, "setup", fail)
    assert mod.main(["--client-json", str(tmp_path / "client.json"), "--state-dir", str(tmp_path / "state")]) == 2
    assert capsys.readouterr().err.strip() == "GOOGLE_OAUTH_SETUP_BLOCKED: OAUTH_FILESYSTEM_ERROR"


def test_symlink_ancestor_rejected(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(OSError):
        mod._open_state_directory(link / "state")


def test_rejects_client_file_with_broad_permissions(tmp_path):
    source = tmp_path / "loose.json"
    source.write_text(json.dumps(client_config()), encoding="utf-8")
    source.chmod(0o644)
    with pytest.raises(mod.SetupError, match="OAUTH_FILE_PERMISSIONS_INVALID"):
        mod._client_config(source)
