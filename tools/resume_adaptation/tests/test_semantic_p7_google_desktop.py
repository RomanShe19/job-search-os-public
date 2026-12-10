"""Offline tests only; no Google login, network connection or Sheets writes."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from resume_adaptation import semantic_p7_google_desktop as mod
from resume_adaptation.semantic_p7_google_readonly import P7GoogleReadOnlyError
from resume_adaptation.semantic_sheets_host import SPREADSHEET_ID


class FakeProtector:
    def protect(self, content: bytes) -> bytes:
        return b"TEST-NOT-SECURE:" + content[::-1]

    def unprotect(self, content: bytes) -> bytes:
        if not content.startswith(b"TEST-NOT-SECURE:"):
            raise ValueError("bad fake ciphertext")
        return content[len(b"TEST-NOT-SECURE:"):][::-1]


class Response:
    def __init__(self, data):
        self.status_code = 200
        self.data = data

    def json(self):
        return {"values": self.data}


class ReadSession:
    def __init__(self, ranges):
        self.ranges = ranges
        self.calls = []

    def get(self, url, *, params, timeout):
        self.calls.append((url, params, timeout))
        from urllib.parse import unquote
        key = unquote(url.split("/values/", 1)[1])
        return Response(self.ranges[key])


def good_client() -> dict:
    return {"installed": {"client_id": "sample.apps.googleusercontent.com",
        "client_secret": "desktop-app-value", "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"]}}


def good_token() -> dict:
    return {"client_id": good_client()["installed"]["client_id"],
        "client_secret": "desktop-app-value", "token_uri": "https://oauth2.googleapis.com/token",
        "refresh_token": "DUMMY_TEST_REFRESH_TOKEN", "token": "DUMMY_TEST_ACCESS_TOKEN",
        "scopes": [mod._SHEETS_SCOPE]}


def test_dpapi_store_rejects_non_windows():
    if mod.os.name != "nt":
        with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_WINDOWS_REQUIRED"):
            mod.WindowsUserDPAPI().protect(b"not-real-token")


def test_dpapi_test_seam_encrypts_and_reads_without_plaintext(tmp_path):
    store = mod.DPAPITokenStore(tmp_path / "private", FakeProtector())
    store.save(good_token())
    assert store.token_path.exists()
    assert b"DUMMY_TEST_REFRESH_TOKEN" not in store.token_path.read_bytes()
    assert store.load() == good_token()
    assert list(store.directory.iterdir()) == [store.token_path]


def test_dpapi_store_rejects_missing_token(tmp_path):
    store = mod.DPAPITokenStore(tmp_path, FakeProtector())
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_DESKTOP_TOKEN_MISSING"):
        store.load()


def test_dpapi_store_rejects_corrupted_ciphertext(tmp_path):
    store = mod.DPAPITokenStore(tmp_path, FakeProtector())
    store.token_path.write_bytes(b"bad")
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_ENCRYPTED_TOKEN_INVALID"):
        store.load()


def test_dpapi_store_refuses_symlink_to_token(tmp_path, monkeypatch):
    store = mod.DPAPITokenStore(tmp_path, FakeProtector())
    source = tmp_path / "not_a_token"
    source.write_bytes(b"x")
    try:
        store.token_path.symlink_to(source)
    except OSError as exc:
        # Default Windows accounts cannot create symlinks without Developer Mode
        # or SeCreateSymbolicLinkPrivilege. Test the guard without elevating rights.
        if getattr(exc, "winerror", None) != 1314:
            raise
        path_type = type(store.token_path)
        original_is_symlink = path_type.is_symlink

        def forced_token_symlink(path):
            if path == store.token_path:
                return True
            return original_is_symlink(path)

        monkeypatch.setattr(path_type, "is_symlink", forced_token_symlink)
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_SYMLINK_REFUSED"):
        store.load()
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_SYMLINK_REFUSED"):
        store.save(good_token())


def test_client_accepts_exact_installed_google_oauth(tmp_path):
    p = tmp_path / "client.json"
    p.write_text(json.dumps(good_client()), encoding="utf-8")
    assert mod._read_client_config(p) == good_client()


@pytest.mark.parametrize("mutation", [
    {"type": "web"}, {"type": "missing"}, {"type": "evil_auth"},
    {"type": "evil_token"}, {"type": "bad_id"}, {"type": "empty_secret"},
    {"type": "evil_redirect"},
])
def test_client_rejects_wrong_type_or_auth_urls(tmp_path, mutation):
    value = good_client()
    kind = mutation["type"]
    if kind == "web":
        value = {"web": value["installed"]}
    elif kind == "missing":
        value["installed"].pop("client_id")
    elif kind == "evil_auth":
        value["installed"]["auth_uri"] = "https://example.invalid/auth"
    elif kind == "evil_token":
        value["installed"]["token_uri"] = "https://example.invalid/token"
    elif kind == "bad_id":
        value["installed"]["client_id"] = "not a google app"
    elif kind == "empty_secret":
        value["installed"]["client_secret"] = ""
    elif kind == "evil_redirect":
        value["installed"]["redirect_uris"] = ["https://example.invalid/callback"]
    p = tmp_path / "client.json"
    p.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_OAUTH_DESKTOP_CLIENT_INVALID"):
        mod._read_client_config(p)


def test_no_client_config_fails_before_browser(tmp_path):
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_OAUTH_CLIENT_FILE_MISSING_OR_UNSAFE"):
        mod._read_client_config(tmp_path / "missing.json")


@pytest.mark.parametrize("change", [
    {"refresh_token": None}, {"scopes": ["https://www.googleapis.com/auth/spreadsheets.readonly"]},
    {"client_id": "other.apps.googleusercontent.com"},
    {"scopes": mod._SHEETS_SCOPE},
    {"token_uri": "https://example.invalid"},
])
def test_token_rejects_wrong_authority(change):
    token = {**good_token(), **change}
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_TOKEN_SCOPE_OR_CLIENT_INVALID"):
        mod._assert_credential_info(token, good_client())


def test_authorize_uses_explicit_browser_flow_and_dpapi_store(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_require_windows", lambda: None)
    monkeypatch.setattr(mod, "WindowsUserDPAPI", FakeProtector)
    p = tmp_path / "client.json"
    p.write_text(json.dumps(good_client()), encoding="utf-8")
    calls = []

    class Flow:
        @staticmethod
        def from_client_config(config, scopes):
            calls.append(("config", config, scopes))
            return Flow()

        def run_local_server(self, **kwargs):
            calls.append(("browser", kwargs))
            return SimpleNamespace(to_json=lambda: json.dumps(good_token()))

    monkeypatch.setattr(mod, "_load_modules", lambda: (None, None, None, Flow))
    mod.authorize(state=tmp_path, client_config=p)
    assert len(calls) == 2
    assert calls[0][2] == [mod._SHEETS_SCOPE]
    assert calls[1][1]["host"] == "127.0.0.1"
    assert calls[1][1]["port"] == 0
    assert calls[1][1]["prompt"] == "consent"
    assert mod.DPAPITokenStore(tmp_path, FakeProtector()).load() == good_token()


def test_browser_token_without_refresh_is_not_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_require_windows", lambda: None)
    p = tmp_path / "client.json"
    p.write_text(json.dumps(good_client()), encoding="utf-8")

    class Flow:
        @staticmethod
        def from_client_config(config, scopes):
            return Flow()

        def run_local_server(self, **kwargs):
            return SimpleNamespace(to_json=lambda: json.dumps({**good_token(), "refresh_token": None}))

    monkeypatch.setattr(mod, "_load_modules", lambda: (None, None, None, Flow))
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_TOKEN_SCOPE_OR_CLIENT_INVALID"):
        mod.authorize(state=tmp_path, client_config=p)
    assert not (tmp_path / mod._TOKEN_NAME).exists()


def test_verify_reads_historical_cells_without_post(tmp_path, monkeypatch, capsys):
    seen = ReadSession({
        "Pipeline!Y157:Y157": [["OPP-0064"]],
        "Pipeline!U157:W157": [["Отклик отправлен", "13.10.2026", "Ожидать ответа"]],
        "Pipeline!Q157:Q157": [["=IF(Y157=\"\",\"\",\"История\")"]],
        "ApplicationLog!A23:I23": [["SUB-0023", "OPP-0064"]],
    })
    monkeypatch.setattr(mod, "verified_session", lambda **kwargs: (seen, None, None))
    mod.verify_readonly(state=tmp_path, client_config=tmp_path / "client.json")
    output = capsys.readouterr().out
    assert "P7_GOOGLE_DESKTOP_OAUTH_READONLY_PASS" in output
    assert "P7_GOOGLE_PRODUCTION_WRITES_DISABLED" in output
    assert len(seen.calls) == 4
    assert all(SPREADSHEET_ID in url for url, _, _ in seen.calls)


def test_verify_rejects_history_mutation(tmp_path, monkeypatch):
    seen = ReadSession({
        "Pipeline!Y157:Y157": [["OPP-9999"]],
        "Pipeline!U157:W157": [["Отклик отправлен", "13.10.2026", "Ожидать ответа"]],
        "Pipeline!Q157:Q157": [["=IF(Y157=\"\",\"\",\"История\")"]],
        "ApplicationLog!A23:I23": [["SUB-0023", "OPP-0064"]],
    })
    monkeypatch.setattr(mod, "verified_session", lambda **kwargs: (seen, None, None))
    with pytest.raises(mod.P7DesktopOAuthError, match="P7_GOOGLE_HISTORICAL_READBACK_MISMATCH"):
        mod.verify_readonly(state=tmp_path, client_config=tmp_path / "client.json")


def test_port_still_prohibits_google_writes():
    from resume_adaptation.semantic_p7_google_readonly import P7GoogleReadOnlyPort
    with pytest.raises(P7GoogleReadOnlyError, match="P7_GOOGLE_PRODUCTION_WRITES_NOT_AUTHORIZED"):
        P7GoogleReadOnlyPort(ReadSession({})).batch_update(spreadsheet_id=SPREADSHEET_ID, requests=[])


@pytest.mark.skipif(mod.os.name != "nt", reason="Real DPAPI is only available on Windows")
def test_real_windows_dpapi_roundtrip_synthetic_only():
    data = b"P7-NON-SECRET-DPAPI-SMOKE"
    protected = mod.WindowsUserDPAPI().protect(data)
    assert protected != data
    assert mod.WindowsUserDPAPI().unprotect(protected) == data


@pytest.mark.parametrize("expired", [False, True])
def test_verified_session_never_launches_browser_and_persists_only_refresh(tmp_path, monkeypatch, expired):
    monkeypatch.setattr(mod, "_require_windows", lambda: None)
    monkeypatch.setattr(mod, "WindowsUserDPAPI", FakeProtector)
    client = tmp_path / "client.json"
    client.write_text(json.dumps(good_client()), encoding="utf-8")
    store = mod.DPAPITokenStore(tmp_path, FakeProtector())
    store.save(good_token())
    trace = []

    class Credentials:
        valid = not expired

        @staticmethod
        def from_authorized_user_info(info, scopes):
            assert info == good_token()
            assert scopes == [mod._SHEETS_SCOPE]
            trace.append("loaded")
            return Credentials()

        def refresh(self, _request):
            trace.append("refresh")
            self.valid = True

        def to_json(self):
            return json.dumps({**good_token(), "token": "AFTER_REFRESH"})

    class Session:
        def __init__(self, credentials):
            trace.append("session")
            self.credentials = credentials

    monkeypatch.setattr(mod, "_load_modules", lambda: (Session, object, Credentials, None))
    session, creds, returned_store = mod.verified_session(state=tmp_path, client_config=client)
    assert isinstance(session, Session)
    assert isinstance(creds, Credentials)
    assert returned_store.token_path == store.token_path
    assert trace == (["loaded", "refresh", "session"] if expired else ["loaded", "session"])
    expected_token = "AFTER_REFRESH" if expired else good_token()["token"]
    assert store.load()["token"] == expected_token


def test_cli_status_has_no_browser_side_effect(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mod, "_private_state_dir", lambda: tmp_path)
    assert mod.main(["status"]) == 0
    stdout = capsys.readouterr().out
    assert "P7_GOOGLE_DESKTOP_TOKEN_MISSING" in stdout
    assert "P7_GOOGLE_OAUTH_CLIENT_MISSING" in stdout
    assert list(tmp_path.iterdir()) == []
