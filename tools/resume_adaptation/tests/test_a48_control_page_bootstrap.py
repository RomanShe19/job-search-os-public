from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "a48_control_page_bootstrap.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("a48_control_page_bootstrap_tested", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_extension_source(module, root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(
        json.dumps({"name": module._EXTENSION_NAME, "version": module._EXTENSION_VERSION}),
        encoding="utf-8",
    )


def _write_profile_preferences(
    module,
    profile: Path,
    extension_root: Path,
    *,
    extension_id: str = "abcdefghijklmnopabcdefghijklmnop",
    state: int = 1,
) -> None:
    profile.mkdir(parents=True, exist_ok=True)
    payload = {
        "extensions": {
            "settings": {
                extension_id: {
                    "location": module._UNPACKED_LOCATION,
                    "path": str(extension_root.resolve()),
                    "state": state,
                    "disable_reasons": 0,
                }
            }
        }
    }
    (profile / "Preferences").write_text(json.dumps(payload), encoding="utf-8")


def test_discovers_exact_profile_with_enabled_unpacked_extension(tmp_path: Path) -> None:
    module = _load_module()
    source = tmp_path / "source"
    profile_root = tmp_path / "profile-root"
    _write_extension_source(module, source)
    _write_profile_preferences(module, profile_root / "Default", source)

    assert module._discover_extension_profile(profile_root) == "Default"


def test_rejects_ambiguous_extension_profiles(tmp_path: Path) -> None:
    module = _load_module()
    source = tmp_path / "source"
    profile_root = tmp_path / "profile-root"
    _write_extension_source(module, source)
    _write_profile_preferences(module, profile_root / "Default", source)
    _write_profile_preferences(
        module,
        profile_root / "Profile 1",
        source,
        extension_id="bcdefghijklmnopabcdefghijklmnopa",
    )

    with pytest.raises(
        module.A48ControlPageBootstrapError,
        match="A48_CONTROL_EXTENSION_AMBIGUOUS",
    ):
        module._discover_extension_profile(profile_root)


def test_ignores_disabled_extension(tmp_path: Path) -> None:
    module = _load_module()
    source = tmp_path / "source"
    profile_root = tmp_path / "profile-root"
    _write_extension_source(module, source)
    _write_profile_preferences(module, profile_root / "Default", source, state=0)

    with pytest.raises(
        module.A48ControlPageBootstrapError,
        match="A48_CONTROL_EXTENSION_NOT_FOUND",
    ):
        module._discover_extension_profile(profile_root)


def test_launch_uses_same_profile_control_url_without_new_window(monkeypatch, tmp_path: Path) -> None:
    module = _load_module()
    captured: dict[str, object] = {}

    class _Process:
        pass

    def fake_popen(args, **kwargs):
        captured["args"] = list(args)
        captured["kwargs"] = dict(kwargs)
        return _Process()

    monkeypatch.setattr(module.subprocess, "Popen", fake_popen)
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    user_data = tmp_path / "profile-root"
    user_data.mkdir()

    module._launch_control_page(
        chrome=chrome,
        user_data_root=user_data,
        profile_directory="Default",
    )

    args = captured["args"]
    assert isinstance(args, list)
    assert args[0] == str(chrome)
    assert f"--user-data-dir={user_data}" in args
    assert "--profile-directory=Default" in args
    assert module._CONTROL_URL in args
    assert "--new-window" not in args
    assert not any(str(value).startswith("chrome-extension://") for value in args)


def test_bootstrap_source_has_no_hh_write_surface() -> None:
    raw = _SCRIPT.read_text(encoding="utf-8")
    assert "--load-extension" not in raw
    assert "--disable-extensions-except" not in raw
    assert "Stop-Process" not in raw
    assert 'method="POST"' not in raw
    assert 'method="PUT"' not in raw
    assert 'method="PATCH"' not in raw
    assert 'method="DELETE"' not in raw
