from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "m48_python_dispatch.py"


def _load_dispatcher():
    spec = importlib.util.spec_from_file_location("m48_python_dispatch_tested", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_source_set(module, root: Path, prefix: str = "baseline") -> None:
    root.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(module._SOURCE_FILES):
        (root / name).write_text(f"{prefix}-{index}\n", encoding="utf-8")


def test_normalized_git_blob_sha_ignores_only_line_endings(tmp_path: Path) -> None:
    module = _load_dispatcher()
    left = tmp_path / "left.js"
    right = tmp_path / "right.js"
    left.write_bytes(b"line-one\nline-two\n")
    right.write_bytes(b"line-one\r\nline-two\r\n")

    assert module._normalized_git_blob_sha(left) == module._normalized_git_blob_sha(right)

    right.write_bytes(b"line-one\r\nsemantic-drift\r\n")
    assert module._normalized_git_blob_sha(left) != module._normalized_git_blob_sha(right)


def test_approved_profiles_derive_baseline_and_pin_f0(tmp_path: Path) -> None:
    module = _load_dispatcher()
    baseline = tmp_path / "baseline"
    _write_source_set(module, baseline)

    profiles = module._approved_source_profiles(baseline)

    assert profiles["BASELINE_EXACT_HEAD"] == module._source_blob_map(baseline)
    assert profiles["F0_HARDENED_40CFFEDC"] == module._F0_HARDENED_PROFILE
    assert set(profiles) == {"BASELINE_EXACT_HEAD", "F0_HARDENED_40CFFEDC"}


def test_source_profile_accepts_exact_reviewed_f0_identity(tmp_path: Path) -> None:
    module = _load_dispatcher()
    baseline = tmp_path / "baseline"
    _write_source_set(module, baseline)
    profiles = module._approved_source_profiles(baseline)

    assert (
        module._match_source_profile(dict(module._F0_HARDENED_PROFILE), profiles=profiles)
        == "F0_HARDENED_40CFFEDC"
    )


def test_source_profile_rejects_single_file_drift(tmp_path: Path) -> None:
    module = _load_dispatcher()
    baseline = tmp_path / "baseline"
    _write_source_set(module, baseline)
    profiles = module._approved_source_profiles(baseline)
    actual = dict(module._F0_HARDENED_PROFILE)
    actual["service_worker.js"] = "0" * 40

    with pytest.raises(RuntimeError, match="M48_INSTALLED_EXTENSION_SOURCE_UNAPPROVED"):
        module._match_source_profile(actual, profiles=profiles)


def test_source_blob_map_fails_closed_on_missing_file(tmp_path: Path) -> None:
    module = _load_dispatcher()
    for name in module._SOURCE_FILES[:-1]:
        (tmp_path / name).write_text("x\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="M48_INSTALLED_EXTENSION_SOURCE_INVALID"):
        module._source_blob_map(tmp_path)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://hh.ru/applicant/profile/me", True),
        ("https://hh.ru/applicant/profile/me/", True),
        ("https://hh.ru/applicant/profile/me?from=test", True),
        ("https://foo.hh.ru/applicant/profile/me", True),
        ("http://hh.ru/applicant/profile/me", False),
        ("https://example.com/applicant/profile/me", False),
        ("https://hh.ru/resume/example", False),
    ],
)
def test_control_url_boundary(url: str, expected: bool) -> None:
    module = _load_dispatcher()
    assert module._is_control_url(url) is expected


def test_owned_tab_lifecycle_dispatches_wake_and_reload_once() -> None:
    module = _load_dispatcher()
    bridge = module._OwnedTabLifecycleBridge()
    extension_id = "abcdefghijklmnopabcdefghijklmnop"

    assert bridge.control_command("https://hh.ru/applicant/profile/me") == {"action": "wait"}

    bridge.configure_extension(extension_id)
    wake = bridge.control_command("https://hh.ru/applicant/profile/me")
    assert wake == {
        "action": "navigate",
        "request_id": module._WAKE_REQUEST_ID,
        "url": f"chrome-extension://{extension_id}/m23_wake.html",
    }
    assert bridge.control_command("https://hh.ru/applicant/profile/me") == {"action": "wait"}

    bridge.arm_reload()
    reload_command = bridge.control_command("https://hh.ru/applicant/profile/me")
    assert reload_command == {
        "action": "navigate",
        "request_id": module._RELOAD_REQUEST_ID,
        "url": f"chrome-extension://{extension_id}/m23_reload.html",
    }
    assert bridge.control_command("https://hh.ru/applicant/profile/me") == {"action": "wait"}
    assert bridge.wake_navigation_count == 1
    assert bridge.reload_navigation_count == 1


def test_owned_tab_lifecycle_rejects_reload_before_wake() -> None:
    module = _load_dispatcher()
    bridge = module._OwnedTabLifecycleBridge()

    with pytest.raises(RuntimeError, match="M48_EXTENSION_WAKE_NOT_ISSUED"):
        bridge.arm_reload()


def test_owned_tab_lifecycle_never_navigates_from_non_control_page() -> None:
    module = _load_dispatcher()
    bridge = module._OwnedTabLifecycleBridge()
    bridge.configure_extension("abcdefghijklmnopabcdefghijklmnop")

    assert bridge.control_command("https://hh.ru/resume/example") == {"action": "wait"}
    assert bridge.wake_navigation_count == 0
    assert bridge.reload_navigation_count == 0


def test_failure_output_records_only_navigation_actually_issued(tmp_path: Path) -> None:
    module = _load_dispatcher()
    bridge = module._OwnedTabLifecycleBridge()
    bridge.configure_extension("abcdefghijklmnopabcdefghijklmnop")
    bridge.control_command("https://hh.ru/applicant/profile/me")

    safe = tmp_path / "safe.json"
    safe.write_text(
        json.dumps(
            {
                "state": "STOPPED_SAFE",
                "extension_wake_navigation_count": 1,
                "extension_reload_navigation_count": 1,
            }
        ),
        encoding="utf-8",
    )

    rewritten = module._rewrite_lifecycle_outputs(
        ["--safe-output", str(safe), "--private-output", str(tmp_path / "missing.json")],
        bridge,
    )

    assert rewritten is not None
    assert rewritten["extension_wake_navigation_count"] == 1
    assert rewritten["extension_reload_navigation_count"] == 0
    assert rewritten["extension_lifecycle_transport"] == module._LIFECYCLE_TRANSPORT


def test_success_output_rehashes_private_packet_after_lifecycle_rewrite(tmp_path: Path) -> None:
    module = _load_dispatcher()
    bridge = module._OwnedTabLifecycleBridge()
    bridge.configure_extension("abcdefghijklmnopabcdefghijklmnop")
    bridge.control_command("https://hh.ru/applicant/profile/me")
    bridge.arm_reload()
    bridge.control_command("https://hh.ru/applicant/profile/me")

    private = tmp_path / "private.json"
    private.write_text(json.dumps({"state": "PASS"}), encoding="utf-8")
    safe = tmp_path / "safe.json"
    safe.write_text(
        json.dumps({"state": "PASS", "private_packet_sha256": "stale"}),
        encoding="utf-8",
    )

    rewritten = module._rewrite_lifecycle_outputs(
        ["--safe-output", str(safe), "--private-output", str(private)],
        bridge,
    )

    assert rewritten is not None
    assert rewritten["extension_wake_navigation_count"] == 1
    assert rewritten["extension_reload_navigation_count"] == 1
    assert rewritten["private_packet_sha256"] == hashlib.sha256(private.read_bytes()).hexdigest()

    private_payload = json.loads(private.read_text(encoding="utf-8"))
    assert private_payload["extension_lifecycle_transport"] == module._LIFECYCLE_TRANSPORT


def test_dispatcher_uses_no_external_extension_page_launcher() -> None:
    raw = _SCRIPT.read_text(encoding="utf-8")

    assert "Popen(" not in raw
    assert "--load-extension" not in raw
    assert "--disable-extensions-except" not in raw
    assert "F1_INTERNAL_WAKE" not in raw
