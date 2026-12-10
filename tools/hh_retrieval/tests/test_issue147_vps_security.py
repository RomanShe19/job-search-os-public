from __future__ import annotations

import os

from pathlib import Path

import pytest

from hh_retrieval import vps_extension_launcher as launcher


def _xauth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    parent = tmp_path / "private"
    parent.mkdir(mode=0o700)
    parent.chmod(0o700)
    path = parent / "Xauthority"
    path.write_bytes(b"synthetic credential bytes")
    path.chmod(0o600)
    monkeypatch.setattr(launcher, "XAUTHORITY", path)
    return path


def test_xauthority_private_regular_file_is_accepted(tmp_path, monkeypatch) -> None:
    path = _xauth(tmp_path, monkeypatch)
    original = Path.stat

    def trust_only_harness_ancestors(self: Path, *args, **kwargs):
        info = original(self, *args, **kwargs)
        if self == tmp_path or tmp_path in self.parents:
            return info
        if not self.is_dir():
            return info
        values = list(info)
        values[0] &= ~0o022
        values[4] = 0
        return os.stat_result(values)

    monkeypatch.setattr(Path, "stat", trust_only_harness_ancestors)
    launcher._validate_xauthority(path)


@pytest.mark.parametrize("kind", ["leaf_symlink", "ancestor_symlink"])
def test_xauthority_refuses_symlinks(tmp_path, monkeypatch, kind) -> None:
    path = _xauth(tmp_path, monkeypatch)
    if kind == "leaf_symlink":
        path.unlink()
        path.symlink_to("missing-target")
    else:
        parent = path.parent
        moved = tmp_path / "moved"
        parent.rename(moved)
        parent.symlink_to(moved, target_is_directory=True)
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher._validate_xauthority(path)


def test_xauthority_refuses_public_mode_and_nonregular_file(tmp_path, monkeypatch) -> None:
    path = _xauth(tmp_path, monkeypatch)
    path.chmod(0o644)
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher._validate_xauthority(path)
    path.unlink()
    path.mkdir(mode=0o700)
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher._validate_xauthority(path)


def test_xauthority_refuses_missing_file(tmp_path, monkeypatch) -> None:
    path = _xauth(tmp_path, monkeypatch)
    path.unlink()
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher._validate_xauthority(path)


def test_xauthority_refuses_wrong_owner_from_stat(tmp_path, monkeypatch) -> None:
    path = _xauth(tmp_path, monkeypatch)
    original = Path.stat

    def wrong_owner(self: Path, *args, **kwargs):
        info = original(self, *args, **kwargs)
        if self == path:
            values = list(info)
            values[4] = os.getuid() + 1
            return os.stat_result(values)
        return info

    monkeypatch.setattr(Path, "stat", wrong_owner)
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher._validate_xauthority(path)


@pytest.mark.parametrize("validator", ["profile", "xauthority"])
def test_path_refuses_unsafe_synthetic_ancestor(tmp_path, monkeypatch, validator) -> None:
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o777)
    unsafe.chmod(0o777)
    if validator == "profile":
        profile = unsafe / "profile"
        profile.mkdir(mode=0o700)
        profile.chmod(0o700)
        with pytest.raises(launcher.VpsLauncherRefused):
            launcher._private_owned_directory(profile)
    else:
        path = unsafe / "Xauthority"
        path.write_bytes(b"synthetic")
        path.chmod(0o600)
        monkeypatch.setattr(launcher, "XAUTHORITY", path)
        with pytest.raises(launcher.VpsLauncherRefused):
            launcher._validate_xauthority(path)


def test_both_launch_phases_use_bounded_sanitized_child_environment(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(launcher, "_validate_vps_context", lambda _env: None)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda command, **kwargs: calls.append(kwargs) or object())
    hostile = {
        launcher.VPS_OPT_IN: "1", "DISPLAY": launcher.DISPLAY,
        "XAUTHORITY": str(launcher.XAUTHORITY), "HOME": "/tmp/attacker",
        "PATH": "/tmp/attacker", "FAKE_PROVIDER_SECRET": "synthetic-secret",
        "OPENAI_API_KEY": "synthetic-key", "LD_PRELOAD": "/tmp/fake.so",
        "CHROME_WRAPPER": "/tmp/fake-wrapper", "CHROMIUM_USER_FLAGS": "--headless",
    }
    launcher.launch_vps_phase15_browser(environ=hostile)
    launcher.launch_vps_extension_wake(authorized=True, environ=hostile)
    expected = {
        "HOME": "/home/operator",
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "DISPLAY": launcher.DISPLAY,
        "XAUTHORITY": str(launcher.XAUTHORITY),
        "XDG_SESSION_TYPE": "x11",
    }
    assert len(calls) == 2
    for kwargs in calls:
        assert kwargs["env"] == expected
        assert not ({"FAKE_PROVIDER_SECRET", "OPENAI_API_KEY", "LD_PRELOAD", "CHROME_WRAPPER", "CHROMIUM_USER_FLAGS"} & kwargs["env"].keys())
