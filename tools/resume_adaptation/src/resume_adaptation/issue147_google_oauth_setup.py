"""One-time, local Google Sheets OAuth setup for the Ubuntu intake host.

This helper stores credentials only; it does not provide a Sheets transport.
Logger suppression mutates process-global logger state and assumes a single-process,
non-concurrent setup invocation.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import Any

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
TOKEN_NAME = "token.json"
CLIENT_NAME = "client_oauth_desktop.json"
MAX_CLIENT_BYTES = 16384
MAX_TOKEN_BYTES = 65536
_OAUTH_LOGGER_ROOTS = ("requests_oauthlib", "oauthlib", "google_auth_oauthlib")


def _oauth_loggers() -> list[logging.Logger]:
    names = set(_OAUTH_LOGGER_ROOTS)
    names.update(name for name in logging.Logger.manager.loggerDict
                 if any(name.startswith(root + ".") for root in _OAUTH_LOGGER_ROOTS))
    return [logging.getLogger(name) for name in sorted(names)]


class SetupError(RuntimeError):
    """Safe, non-secret diagnostic suitable for terminal output."""


def _open_state_directory(path: Path) -> int:
    """Open the state directory without following any path component symlink."""
    absolute = path.absolute()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.open(absolute.anchor, flags)
    try:
        for part in absolute.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=current)
            except FileNotFoundError:
                try:
                    os.mkdir(part, 0o700, dir_fd=current)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=current)
            os.close(current)
            current = child
        info = os.fstat(current)
        if not stat.S_ISDIR(info.st_mode):
            raise SetupError("OAUTH_STATE_UNSAFE")
        os.fchmod(current, 0o700)
        if stat.S_IMODE(os.fstat(current).st_mode) & 0o077:
            raise SetupError("OAUTH_STATE_PERMISSIONS_INVALID")
        return current
    except BaseException:
        os.close(current)
        raise


def _check_existing_at(directory_fd: int, name: str) -> None:
    try:
        info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise SetupError("OAUTH_FILE_UNSAFE")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise SetupError("OAUTH_FILE_PERMISSIONS_INVALID")


def _client_config(path: Path) -> dict[str, Any]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_CLIENT_BYTES:
            raise SetupError("OAUTH_CLIENT_INVALID")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise SetupError("OAUTH_FILE_PERMISSIONS_INVALID")
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            fd = -1
            data = json.load(stream)
    except (OSError, ValueError, UnicodeError) as exc:
        raise SetupError("OAUTH_CLIENT_INVALID") from exc
    finally:
        if "fd" in locals() and fd >= 0:
            os.close(fd)
    app = data.get("installed") if isinstance(data, dict) else None
    if (not isinstance(app, dict) or not isinstance(app.get("client_id"), str)
            or not app["client_id"].endswith(".apps.googleusercontent.com")
            or not isinstance(app.get("client_secret"), str) or not app["client_secret"]
            or app.get("auth_uri") not in {
                "https://accounts.google.com/o/oauth2/auth",
                "https://accounts.google.com/o/oauth2/v2/auth",
            }
            or app.get("token_uri") != "https://oauth2.googleapis.com/token"
            or not isinstance(app.get("redirect_uris"), list)
            or not app["redirect_uris"]
            or any(uri not in {"http://localhost", "http://127.0.0.1"}
                   for uri in app["redirect_uris"])):
        raise SetupError("OAUTH_DESKTOP_CLIENT_INVALID")
    return data


def _write_new_private(directory_fd: int, name: str, payload: bytes) -> None:
    if not payload or len(payload) > MAX_TOKEN_BYTES:
        raise SetupError("OAUTH_TOKEN_INVALID")
    _check_existing_at(directory_fd, name)
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory_fd)
    except FileExistsError:
        raise SetupError("OAUTH_STATE_EXISTS_REFUSED")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        try:
            os.unlink(name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        raise


def setup(*, client_json: Path, state_dir: Path) -> None:
    directory_fd = _open_state_directory(state_dir)
    try:
        _check_existing_at(directory_fd, TOKEN_NAME)
        _check_existing_at(directory_fd, CLIENT_NAME)
        for name in (TOKEN_NAME, CLIENT_NAME):
            try:
                os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise SetupError("OAUTH_STATE_EXISTS_REFUSED")
        config = _client_config(client_json)
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
        except ImportError:
            raise SetupError("OAUTH_DEPENDENCY_MISSING") from None
        flow = InstalledAppFlow.from_client_config(config, scopes=[SHEETS_SCOPE])
        flow.code_verifier = secrets.token_urlsafe(64)
        loggers = _oauth_loggers()
        previous = [(logger, logger.level, logger.disabled) for logger in loggers]
        try:
            for logger, _, _ in previous:
                logger.setLevel(max(logger.level, logging.WARNING))
                logger.disabled = False
            try:
                credentials = flow.run_local_server(
                    host="127.0.0.1", bind_addr="127.0.0.1", port=0, open_browser=True,
                    access_type="offline", prompt="consent", timeout_seconds=180,
                    success_message="Google authorization completed. Return to the terminal.",
                )
            finally:
                for logger, level, disabled in previous:
                    logger.setLevel(level)
                    logger.disabled = disabled
            record = json.loads(credentials.to_json())
        except SetupError:
            raise
        except Exception:
            raise SetupError("OAUTH_CONSENT_FAILED") from None
        granted = getattr(credentials, "granted_scopes", None)
        if (not isinstance(record, dict)
                or record.get("client_id") != config["installed"]["client_id"]
                or not isinstance(record.get("refresh_token"), str) or not record["refresh_token"]
                or not isinstance(granted, (list, tuple)) or set(granted) != {SHEETS_SCOPE}
                or not isinstance(record.get("scopes"), list)
                or set(record["scopes"]) != {SHEETS_SCOPE}):
            raise SetupError("OAUTH_SCOPE_OR_TOKEN_INVALID")
        client_payload = json.dumps(config, separators=(",", ":")).encode()
        token_payload = json.dumps(record, separators=(",", ":")).encode()
        if (not client_payload or len(client_payload) > MAX_TOKEN_BYTES
                or not token_payload or len(token_payload) > MAX_TOKEN_BYTES):
            raise SetupError("OAUTH_TOKEN_INVALID")
        _write_new_private(directory_fd, CLIENT_NAME, client_payload)
        try:
            _write_new_private(directory_fd, TOKEN_NAME, token_payload)
        except BaseException:
            try:
                os.unlink(CLIENT_NAME, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            raise
    finally:
        os.close(directory_fd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local, Sheets-only Google OAuth setup")
    parser.add_argument("--client-json", type=Path, required=True,
                        help="path to the user-supplied Google Desktop-client JSON")
    parser.add_argument("--state-dir", type=Path,
                        default=Path.home() / ".config" / "job-search-os" / "google-sheets")
    args = parser.parse_args(argv)
    try:
        setup(client_json=args.client_json, state_dir=args.state_dir)
    except SetupError as exc:
        print(f"GOOGLE_OAUTH_SETUP_BLOCKED: {exc}", file=sys.stderr)
        return 2
    except OSError:
        print("GOOGLE_OAUTH_SETUP_BLOCKED: OAUTH_FILESYSTEM_ERROR", file=sys.stderr)
        return 2
    print(f"GOOGLE_OAUTH_SETUP_STORED: {args.state_dir}")
    print("SCOPE: https://www.googleapis.com/auth/spreadsheets")
    print("This Google scope is not restricted to one spreadsheet; runtime workbook allowlisting is separate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
