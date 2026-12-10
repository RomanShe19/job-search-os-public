"""Linux OAuth adapter. No desktop credential decryption or interactive login.

Token provisioning is a separate user-authorized operation. Credentials remain
outside the repository; token contents and provider exceptions are never logged.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from .issue147_google_sheets_port import GoogleSheetsPortError, Issue147GoogleSheetsPort


def vps_sheets_oauth_port(token_path: Path | None = None) -> Issue147GoogleSheetsPort:
    path = token_path or Path.home() / ".config/job-search-os/google-sheets/token.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
                raise GoogleSheetsPortError("VPS_OAUTH_TOKEN_NOT_PRIVATE")
            import json
            token = json.load(stream)
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import AuthorizedSession
        credentials = Credentials.from_authorized_user_info(
            token, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        return Issue147GoogleSheetsPort(AuthorizedSession(credentials))
    except GoogleSheetsPortError:
        raise
    except Exception:
        raise GoogleSheetsPortError("VPS_OAUTH_UNAVAILABLE") from None
