from __future__ import annotations

import importlib

import subprocess
import sys
from pathlib import Path

import pytest

from hh_retrieval import vps_extension_launcher as launcher


def _ready(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[dict[str, str], list[tuple[list[str], dict[str, object]]]]:
    profile = tmp_path / "profile"
    profile.mkdir(mode=0o700)
    profile.chmod(0o700)
    chrome = tmp_path / "chrome"
    chrome.touch()
    monkeypatch.setattr(launcher, "PROFILE", profile)
    monkeypatch.setattr(launcher, "CHROME", chrome)
    monkeypatch.setattr(launcher, "EXTENSION_ROOT", Path(__file__).parents[1] / "browser_extension" / "phase15_native")
    env = {"DISPLAY": ":91", "XAUTHORITY": "/home/operator/.local/state/job-search-os-vps/desktop/Xauthority"}
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_popen(command: list[str], **kwargs: object) -> object:
        calls.append((command, kwargs))
        return object()

    monkeypatch.setattr(launcher.subprocess, "Popen", fake_popen)
    return env, calls


def test_import_has_no_process_or_browser_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: calls.append(args))
    sys.modules.pop("hh_retrieval.vps_extension_launcher", None)
    importlib.import_module("hh_retrieval.vps_extension_launcher")
    assert calls == []
    sys.modules["hh_retrieval.vps_extension_launcher"] = launcher


def test_launches_native_existing_profile_wake_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env, calls = _ready(monkeypatch, tmp_path)
    monkeypatch.setattr(launcher, "_validate_vps_context", lambda _env: None)
    monkeypatch.setattr(launcher, "PROFILE", Path("/home/operator/.local/state/job-search-os-vps/chromium-profile"))
    monkeypatch.setattr(launcher, "CHROME", Path("/usr/bin/google-chrome"))
    monkeypatch.setattr(launcher, "_private_owned_directory", lambda path: None)
    monkeypatch.setattr(launcher, "_validate_native_chrome", lambda path: None)
    launcher.launch_vps_extension_wake(authorized=True, environ=env)
    command, kwargs = calls[0]
    assert command == ["/usr/bin/google-chrome", "--user-data-dir=/home/operator/.local/state/job-search-os-vps/chromium-profile", f"chrome-extension://{launcher.EXTENSION_ID}/m23_wake.html"]
    assert kwargs["shell"] is False
    assert kwargs["stdout"] is subprocess.DEVNULL and kwargs["stderr"] is subprocess.DEVNULL
    assert not any("cdp" in arg.casefold() or "debugging" in arg.casefold() or arg.startswith("--no-sandbox") for arg in command)


@pytest.mark.parametrize("authorized,env", [(False, {}), (True, {"CI": "true"}), (True, {"DISPLAY": ":91", "XAUTHORITY": "/home/operator/.local/state/job-search-os-vps/desktop/Xauthority", "CLOUD_EXECUTION": "1"})])
def test_refuses_optout_and_ci_cloud(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, authorized: bool, env: dict[str, str]) -> None:
    _ready(monkeypatch, tmp_path)
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher.launch_vps_extension_wake(authorized=authorized, environ=env)


def test_refuses_wrong_display_or_extension_id(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env, calls = _ready(monkeypatch, tmp_path)
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher.launch_vps_extension_wake(authorized=True, environ={**env, "DISPLAY": ":92"})
    monkeypatch.setattr(launcher, "EXTENSION_ID", "a" * 32)
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher.launch_vps_extension_wake(authorized=True, environ=env)
    assert calls == []


def test_refuses_symlink_parent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env, calls = _ready(monkeypatch, tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    target.chmod(0o700)
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(launcher, "PROFILE", link / "profile")
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher.launch_vps_extension_wake(authorized=True, environ=env)
    assert calls == []
