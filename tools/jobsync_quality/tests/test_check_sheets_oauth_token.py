from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_sheets_oauth_token.py"


@pytest.mark.parametrize(("age", "mode", "status", "code"), [
    (1, 0o600, "OK", 0), (5.5, 0o600, "EXPIRING_SOON", 1),
    (8, 0o600, "EXPIRED", 2), (1, 0o644, "PERMISSIONS_ERROR", 2),
    (None, 0o600, "MISSING", 2),
])
@pytest.mark.parametrize("json_output", [True, False])
def test_read_only_status_and_no_secret_leakage(tmp_path, age, mode, status, code, json_output):
    token = tmp_path / "token.json"
    secret = "DO_NOT_LEAK_CREDENTIAL_SENTINEL"
    original = json.dumps({"access_token": secret, "refresh_token": secret,
                           "client_secret": secret, "expiry": "2020-01-01T00:00:00Z"})
    if age is not None:
        token.write_text(original)
        token.chmod(mode)
        timestamp = time.time() - age * 86400
        os.utime(token, (timestamp, timestamp))
        before = token.stat()
    output = subprocess.run([sys.executable, str(SCRIPT), "--token-path", str(token),
                             *(["--json"] if json_output else [])],
                            capture_output=True, text=True, check=False)
    assert output.returncode == code
    assert secret not in output.stdout + output.stderr
    assert not output.stderr
    if json_output:
        assert json.loads(output.stdout)["status"] == status
    else:
        assert output.stdout.startswith(status + ":")
    if age is not None:
        assert token.read_text() == original
        assert token.stat().st_mtime_ns == before.st_mtime_ns
        assert token.stat().st_mode == before.st_mode


def test_symlink_is_rejected_without_opening_target(tmp_path):
    target = tmp_path / "private.json"
    target.write_text('{"access_token":"PRIVATE_SENTINEL"}')
    target.chmod(0o600)
    link = tmp_path / "token.json"
    link.symlink_to(target)
    result = subprocess.run([sys.executable, str(SCRIPT), "--token-path", str(link), "--json"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "PERMISSIONS_ERROR"
    assert "PRIVATE_SENTINEL" not in result.stdout + result.stderr


def test_invalid_expiry_is_never_echoed(tmp_path):
    token = tmp_path / "token.json"
    token.write_text('{"expiry":"PRIVATE_SENTINEL"}')
    token.chmod(0o600)
    result = subprocess.run([sys.executable, str(SCRIPT), "--token-path", str(token), "--json"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert "PRIVATE_SENTINEL" not in result.stdout + result.stderr


def test_deeply_nested_json_returns_exit_2_without_traceback(tmp_path):
    token = tmp_path / "token.json"
    token.write_text("[" * 5000 + "]" * 5000)
    token.chmod(0o600)
    result = subprocess.run([sys.executable, str(SCRIPT), "--token-path", str(token), "--json"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 2
    assert not result.stderr
    assert json.loads(result.stdout)["status"] == "INVALID_TOKEN_JSON"
