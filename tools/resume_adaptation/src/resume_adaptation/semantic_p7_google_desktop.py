"""Explicit Windows Desktop OAuth for a *read-only* P7 Google Sheets probe.

The requested OAuth scope supports a later separately authorized writer, but
this module contains no write endpoint and never authorizes a P7 HH submission.
Tokens are encrypted with current-user Windows DPAPI (not machine-wide DPAPI).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import secrets
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .semantic_p7_google_readonly import P7GoogleReadOnlyPort, P7GoogleReadOnlyError
from .semantic_sheets_host import SPREADSHEET_ID

_SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
_MAX_TOKEN_BYTES = 65536
_MAX_CONFIG_BYTES = 16384
_TOKEN_NAME = "token-current-user.dpapi"
_CONFIG_NAME = "client_oauth_desktop.json"
_ALLOWED_AUTH_URI = frozenset({
    "https://accounts.google.com/o/oauth2/auth",
    "https://accounts.google.com/o/oauth2/v2/auth",
})
_TOKEN_URI = "https://oauth2.googleapis.com/token"


class P7DesktopOAuthError(RuntimeError):
    """Error codes deliberately contain no credential material."""


class _Protector(Protocol):
    def protect(self, content: bytes) -> bytes: ...
    def unprotect(self, content: bytes) -> bytes: ...


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_transform(content: bytes, *, encrypt: bool) -> bytes:
    if os.name != "nt":
        raise P7DesktopOAuthError("P7_GOOGLE_WINDOWS_REQUIRED")
    if not isinstance(content, bytes) or not 0 < len(content) <= _MAX_TOKEN_BYTES:
        raise P7DesktopOAuthError("P7_GOOGLE_TOKEN_SIZE_INVALID")
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        method = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
        method.restype = wintypes.BOOL
        method.argtypes = (
            [ctypes.POINTER(_DataBlob), ctypes.c_wchar_p,
             ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
             wintypes.DWORD, ctypes.POINTER(_DataBlob)]
            if encrypt else
            [ctypes.POINTER(_DataBlob), ctypes.c_void_p,
             ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
             wintypes.DWORD, ctypes.POINTER(_DataBlob)]
        )
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        buf = ctypes.create_string_buffer(content)
        source = _DataBlob(len(content), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
        result = _DataBlob()
        # CRYPTPROTECT_UI_FORBIDDEN=1; never CRYPTPROTECT_LOCAL_MACHINE=4.
        if encrypt:
            ok = method(ctypes.byref(source), "JobSearchOS P7 Google user token",
                        None, None, None, 1, ctypes.byref(result))
        else:
            ok = method(ctypes.byref(source), None,
                        None, None, None, 1, ctypes.byref(result))
        if not ok:
            raise P7DesktopOAuthError("P7_GOOGLE_DPAPI_OPERATION_FAILED")
        try:
            output = ctypes.string_at(result.pbData, result.cbData)
        finally:
            kernel32.LocalFree(ctypes.cast(result.pbData, ctypes.c_void_p))
        return output
    except (OSError, AttributeError, ValueError) as exc:
        raise P7DesktopOAuthError("P7_GOOGLE_DPAPI_OPERATION_FAILED") from exc


class WindowsUserDPAPI:
    """Only user-scoped Windows DPAPI; disallows machine-scoped encryption."""

    def protect(self, content: bytes) -> bytes:
        return _dpapi_transform(content, encrypt=True)

    def unprotect(self, content: bytes) -> bytes:
        return _dpapi_transform(content, encrypt=False)


def _require_windows() -> None:
    if os.name != "nt":
        raise P7DesktopOAuthError("P7_GOOGLE_WINDOWS_REQUIRED")


def _private_state_dir() -> Path:
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        raise P7DesktopOAuthError("P7_GOOGLE_WINDOWS_LOCALAPPDATA_REQUIRED")
    return Path(os.environ["LOCALAPPDATA"]) / "JobSearchOS" / "P7Google"


def _safe_file(path: Path) -> None:
    if path.is_symlink():
        raise P7DesktopOAuthError("P7_GOOGLE_SYMLINK_REFUSED")
    if path.exists() and not path.is_file():
        raise P7DesktopOAuthError("P7_GOOGLE_FILE_TYPE_REFUSED")


@dataclass(slots=True)
class DPAPITokenStore:
    directory: Path
    protector: _Protector

    @property
    def token_path(self) -> Path:
        return self.directory / _TOKEN_NAME

    def load(self) -> dict[str, Any]:
        if self.directory.is_symlink():
            raise P7DesktopOAuthError("P7_GOOGLE_SYMLINK_REFUSED")
        _safe_file(self.token_path)
        if not self.token_path.is_file():
            raise P7DesktopOAuthError("P7_GOOGLE_DESKTOP_TOKEN_MISSING")
        try:
            if not 0 < self.token_path.stat().st_size <= _MAX_TOKEN_BYTES:
                raise P7DesktopOAuthError("P7_GOOGLE_TOKEN_SIZE_INVALID")
            decrypted = self.protector.unprotect(self.token_path.read_bytes())
            record = json.loads(decrypted)
        except (OSError, ValueError, UnicodeError) as exc:
            raise P7DesktopOAuthError("P7_GOOGLE_ENCRYPTED_TOKEN_INVALID") from exc
        if not isinstance(record, dict):
            raise P7DesktopOAuthError("P7_GOOGLE_ENCRYPTED_TOKEN_INVALID")
        return record

    def save(self, data: dict[str, Any]) -> None:
        if self.directory.is_symlink():
            raise P7DesktopOAuthError("P7_GOOGLE_SYMLINK_REFUSED")
        _safe_file(self.token_path)
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if not 0 < len(payload) <= _MAX_TOKEN_BYTES:
            raise P7DesktopOAuthError("P7_GOOGLE_TOKEN_SIZE_INVALID")
        encrypted = self.protector.protect(payload)
        if not 0 < len(encrypted) <= _MAX_TOKEN_BYTES:
            raise P7DesktopOAuthError("P7_GOOGLE_TOKEN_SIZE_INVALID")
        self.directory.mkdir(parents=True, exist_ok=True)
        name = f".{_TOKEN_NAME}.{secrets.token_hex(10)}.tmp"
        target = self.directory / name
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as file:
                file.write(encrypted)
                file.flush()
                os.fsync(file.fileno())
            os.replace(target, self.token_path)
        finally:
            target.unlink(missing_ok=True)


def _read_client_config(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise P7DesktopOAuthError("P7_GOOGLE_OAUTH_CLIENT_FILE_MISSING_OR_UNSAFE")
    try:
        if not 0 < path.stat().st_size <= _MAX_CONFIG_BYTES:
            raise P7DesktopOAuthError("P7_GOOGLE_OAUTH_CLIENT_INVALID")
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise P7DesktopOAuthError("P7_GOOGLE_OAUTH_CLIENT_INVALID") from exc
    app = body.get("installed") if isinstance(body, dict) else None
    if (not isinstance(app, dict) or not isinstance(app.get("client_id"), str)
        or not app["client_id"].endswith(".apps.googleusercontent.com")
        or not isinstance(app.get("client_secret"), str)
        or not app["client_secret"]
        or app.get("auth_uri") not in _ALLOWED_AUTH_URI
        or app.get("token_uri") != _TOKEN_URI
        or not isinstance(app.get("redirect_uris"), list)
        or not app["redirect_uris"]
        or any(uri not in ("http://localhost", "http://127.0.0.1")
               for uri in app["redirect_uris"])):
        raise P7DesktopOAuthError("P7_GOOGLE_OAUTH_DESKTOP_CLIENT_INVALID")
    return body


def _load_modules() -> tuple[Any, Any, Any, Any]:
    try:
        from google.auth.transport.requests import AuthorizedSession, Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise P7DesktopOAuthError("P7_GOOGLE_DESKTOP_DEPENDENCIES_MISSING") from exc
    return AuthorizedSession, Request, Credentials, InstalledAppFlow


def _assert_credential_info(data: dict[str, Any], config: dict[str, Any]) -> None:
    if (data.get("client_id") != config["installed"]["client_id"]
        or data.get("token_uri") != _TOKEN_URI
        or not isinstance(data.get("refresh_token"), str)
        or not data["refresh_token"]
        or not isinstance(data.get("scopes"), list)
        or _SHEETS_SCOPE not in data["scopes"]):
        raise P7DesktopOAuthError("P7_GOOGLE_TOKEN_SCOPE_OR_CLIENT_INVALID")


def authorize(*, state: Path, client_config: Path) -> None:
    _require_windows()
    config = _read_client_config(client_config)
    _, _, _, InstalledAppFlow = _load_modules()
    flow = InstalledAppFlow.from_client_config(config, scopes=[_SHEETS_SCOPE])
    # Explicit login ONLY here. Never invoked by verify, status or P7 runtime.
    try:
        credentials = flow.run_local_server(
            host="127.0.0.1", port=0, open_browser=True,
            access_type="offline", prompt="consent", timeout_seconds=180,
            success_message="P7 Google authorization completed. Return to PowerShell.",
        )
        data = json.loads(credentials.to_json())
    except Exception as exc:
        raise P7DesktopOAuthError("P7_GOOGLE_BROWSER_AUTH_FAILED") from exc
    _assert_credential_info(data, config)
    DPAPITokenStore(state, WindowsUserDPAPI()).save(data)


def verified_session(*, state: Path, client_config: Path) -> tuple[Any, Any, DPAPITokenStore]:
    """Get credentials for a read-only action; re-encrypt if token was refreshed."""
    _require_windows()
    config = _read_client_config(client_config)
    store = DPAPITokenStore(state, WindowsUserDPAPI())
    info = store.load()
    _assert_credential_info(info, config)
    AuthorizedSession, Request, Credentials, _ = _load_modules()
    try:
        credentials = Credentials.from_authorized_user_info(info, scopes=[_SHEETS_SCOPE])
        if not credentials.valid:
            credentials.refresh(Request())
            updated = json.loads(credentials.to_json())
            _assert_credential_info(updated, config)
            store.save(updated)
        return AuthorizedSession(credentials), credentials, store
    except P7DesktopOAuthError:
        raise
    except Exception as exc:
        raise P7DesktopOAuthError("P7_GOOGLE_DESKTOP_TOKEN_REFRESH_FAILED") from exc


def verify_readonly(*, state: Path, client_config: Path) -> None:
    """Four existing historical reads only. This function has no write path."""
    session, _credentials, _store = verified_session(state=state, client_config=client_config)
    port = P7GoogleReadOnlyPort(session)
    try:
        opp = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!Y157:Y157",
                        value_render_option="FORMATTED_VALUE")
        sent = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!U157:W157",
                         value_render_option="FORMATTED_VALUE")
        formula = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!Q157:Q157",
                            value_render_option="FORMULA")
        log = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="ApplicationLog!A23:I23",
                        value_render_option="FORMATTED_VALUE")
    except P7GoogleReadOnlyError as exc:
        raise P7DesktopOAuthError(str(exc)) from None
    if (opp != [["OPP-0064"]] or len(sent) != 1 or len(sent[0]) < 3
        or sent[0][0] != "Отклик отправлен" or not formula or not formula[0]
        or not str(formula[0][0]).startswith("=IF(")
        or not log or log[0][:2] != ["SUB-0023", "OPP-0064"]):
        raise P7DesktopOAuthError("P7_GOOGLE_HISTORICAL_READBACK_MISMATCH")
    print("P7_GOOGLE_DESKTOP_OAUTH_READONLY_PASS")
    print("P7_GOOGLE_PRODUCTION_WRITES_DISABLED")
    print("P7_NO_HH_SUBMIT")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P7 Google Desktop OAuth: status/auth/verify")
    parser.add_argument("mode", choices=("status", "auth", "verify"))
    options = parser.parse_args(argv)
    try:
        state = _private_state_dir()
        config = state / _CONFIG_NAME
        if options.mode == "status":
            if state.is_symlink():
                raise P7DesktopOAuthError("P7_GOOGLE_SYMLINK_REFUSED")
            _safe_file(state / _TOKEN_NAME)
            print("P7_GOOGLE_DESKTOP_TOKEN_PRESENT" if (state / _TOKEN_NAME).is_file()
                  else "P7_GOOGLE_DESKTOP_TOKEN_MISSING")
            print("P7_GOOGLE_OAUTH_CLIENT_PRESENT" if config.is_file()
                  else "P7_GOOGLE_OAUTH_CLIENT_MISSING")
        elif options.mode == "auth":
            authorize(state=state, client_config=config)
            print("P7_GOOGLE_DESKTOP_OAUTH_STORED_DPAPI")
            print("P7_GOOGLE_NO_SHEETS_WRITES_OR_HH_SUBMITS")
        else:
            verify_readonly(state=state, client_config=config)
    except P7DesktopOAuthError as exc:
        print(f"P7_GOOGLE_DESKTOP_BLOCKED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
