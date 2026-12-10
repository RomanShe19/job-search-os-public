from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from hh_retrieval.browser_extension_get_only import (
    ExtensionGetOnlyCaptureCoordinator,
    _discover_m23_extension,
)
from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError, BrowserSpikeTransportError


def _extension_root() -> Path:
    return Path(__file__).resolve().parents[1] / "browser_extension" / "phase15_native"


def test_get_only_coordinator_dispatches_explicit_fetch_without_navigation() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    target = "https://hh.ru/applicant/profile/me"

    request_id = coordinator.begin_capture(target)
    command = coordinator.command()

    assert command == {"action": "fetch_get", "request_id": request_id, "url": target}
    assert coordinator.command() == {"action": "wait"}

    coordinator.submit_capture(
        request_id=request_id,
        status_code=200,
        final_url=target,
        html="<html></html>",
    )
    capture = coordinator.wait_capture(request_id, 0.1)
    assert capture.status_code == 200
    assert capture.final_url == target


def test_get_only_command_long_poll_wakes_when_capture_becomes_active() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    target = "https://hh.ru/applicant/profile/me"
    result: dict[str, object] = {}

    def wait_for_command() -> None:
        result.update(coordinator.command(wait_seconds=0.5))

    waiter = threading.Thread(target=wait_for_command, daemon=True)
    waiter.start()
    time.sleep(0.02)
    request_id = coordinator.begin_capture(target)
    waiter.join(timeout=1.0)

    assert not waiter.is_alive()
    assert result == {"action": "fetch_get", "request_id": request_id, "url": target}


def test_get_only_command_long_poll_returns_wait_after_bound() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()

    started = time.monotonic()
    result = coordinator.command(wait_seconds=0.02)
    elapsed = time.monotonic() - started

    assert result == {"action": "wait"}
    assert elapsed >= 0.01


def test_extension_page_ready_binds_exact_id_and_runtime_version() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    extension_id = "a" * 32

    coordinator.submit_extension_page_ready(extension_id=extension_id, version="0.2.4")
    coordinator.wait_extension_page_ready(
        expected_extension_id=extension_id,
        timeout_seconds=0.1,
    )


def test_extension_page_ready_rejects_stale_runtime_version() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    extension_id = "a" * 32
    coordinator.submit_extension_page_ready(extension_id=extension_id, version="0.2.2")

    with pytest.raises(BrowserSpikeTransportError, match="runtime version is not current"):
        coordinator.wait_extension_page_ready(
            expected_extension_id=extension_id,
            timeout_seconds=0.1,
        )


def test_extension_worker_ready_binds_exact_id_version_and_contract() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    extension_id = "a" * 32

    coordinator.submit_extension_worker_ready(
        extension_id=extension_id,
        version="0.2.4",
        contract="m23-get-only-worker-v1",
    )
    coordinator.wait_extension_worker_ready(
        expected_extension_id=extension_id,
        timeout_seconds=0.1,
    )


def _write_fake_installed_extension(
    root: Path,
    *,
    extension_id: str = "a" * 32,
    version: str = "0.2.4",
    state: int | None = 1,
    disable_reasons: object | None = None,
) -> Path:
    profile = root / "Default"
    profile.mkdir(parents=True)
    extension_root = root / "unpacked-phase15"
    extension_root.mkdir()
    (extension_root / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 3,
                "name": "Job Search OS Phase15 Native Capture",
                "version": version,
            }
        ),
        encoding="utf-8",
    )
    (extension_root / "m23_wake.html").write_text("<!doctype html>", encoding="utf-8")
    (extension_root / "m23_wake.js").write_text('"use strict";', encoding="utf-8")
    (extension_root / "m23_reload.html").write_text("<!doctype html>", encoding="utf-8")
    (extension_root / "m23_reload.js").write_text(
        '"use strict";\nchrome.runtime.reload();',
        encoding="utf-8",
    )
    (extension_root / "service_worker.js").write_text('"use strict";', encoding="utf-8")
    entry: dict[str, object] = {
        "location": 4,
        "path": str(extension_root),
    }
    if state is not None:
        entry["state"] = state
    if disable_reasons is not None:
        entry["disable_reasons"] = disable_reasons
    (profile / "Preferences").write_text(
        json.dumps(
            {
                "extensions": {
                    "settings": {
                        extension_id: entry
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return extension_root


def test_discover_m23_extension_from_enabled_unpacked_profile(tmp_path: Path) -> None:
    extension_root = _write_fake_installed_extension(tmp_path)

    installed = _discover_m23_extension(tmp_path, expected_source_root=extension_root)

    assert installed.extension_id == "a" * 32
    assert installed.root == extension_root.resolve()
    assert installed.version == "0.2.4"


def test_discover_m23_extension_rejects_stale_version(tmp_path: Path) -> None:
    _write_fake_installed_extension(tmp_path, version="0.2.2")

    with pytest.raises(BrowserSpikeTransportError, match="version is not current"):
        _discover_m23_extension(tmp_path, expected_source_root=tmp_path / "unpacked-phase15")


def test_discover_m23_extension_rejects_disabled_install(tmp_path: Path) -> None:
    _write_fake_installed_extension(tmp_path, state=0)

    with pytest.raises(BrowserSpikeTransportError, match="explicitly disabled"):
        _discover_m23_extension(tmp_path, expected_source_root=tmp_path / "unpacked-phase15")


def test_discover_m23_extension_accepts_chrome_schema_without_state(tmp_path: Path) -> None:
    extension_root = _write_fake_installed_extension(tmp_path, state=None)

    installed = _discover_m23_extension(tmp_path, expected_source_root=extension_root)

    assert installed.root == extension_root.resolve()


def test_discover_m23_extension_rejects_disable_reasons_without_state(tmp_path: Path) -> None:
    extension_root = _write_fake_installed_extension(
        tmp_path,
        state=None,
        disable_reasons=[1],
    )

    with pytest.raises(BrowserSpikeTransportError, match="explicitly disabled"):
        _discover_m23_extension(tmp_path, expected_source_root=extension_root)


def test_discover_m23_extension_rejects_same_version_source_mismatch(tmp_path: Path) -> None:
    extension_root = _write_fake_installed_extension(tmp_path, state=None)
    expected_root = tmp_path / "expected-source"
    expected_root.mkdir()
    for name in (
        "manifest.json",
        "service_worker.js",
        "m23_reload.html",
        "m23_reload.js",
        "m23_wake.html",
        "m23_wake.js",
    ):
        (expected_root / name).write_bytes((extension_root / name).read_bytes())
    (extension_root / "service_worker.js").write_text(
        '"use strict";\n// stale',
        encoding="utf-8",
    )

    with pytest.raises(BrowserSpikeTransportError, match="source is not current"):
        _discover_m23_extension(tmp_path, expected_source_root=expected_root)


def test_discover_m23_extension_accepts_exact_source_across_git_line_endings(
    tmp_path: Path,
) -> None:
    extension_root = _write_fake_installed_extension(tmp_path, state=None)
    expected_root = tmp_path / "expected-source"
    expected_root.mkdir()
    for name in (
        "manifest.json",
        "service_worker.js",
        "m23_reload.html",
        "m23_reload.js",
        "m23_wake.html",
        "m23_wake.js",
    ):
        raw = (extension_root / name).read_bytes()
        lf = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        (expected_root / name).write_bytes(lf.replace(b"\n", b"\r\n"))

    installed = _discover_m23_extension(
        tmp_path,
        expected_source_root=expected_root,
    )

    assert installed.root == extension_root.resolve()


def test_get_only_coordinator_rejects_non_resume_hh_target() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()

    with pytest.raises(BrowserSpikeInputError, match="accepted HH resume boundary"):
        coordinator.begin_capture("https://hh.ru/search/vacancy")


def test_get_only_coordinator_preserves_validated_hh_redirect_for_domain_check() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    request_id = coordinator.begin_capture("https://hh.ru/applicant/profile/me")
    coordinator.command()

    coordinator.submit_capture(
        request_id=request_id,
        status_code=200,
        final_url="https://hh.ru/search/vacancy",
        html="<html></html>",
    )

    capture = coordinator.wait_capture(request_id, 0.1)
    assert capture.final_url == "https://hh.ru/search/vacancy"


def test_get_only_timeout_identifies_extension_not_polling() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    request_id = coordinator.begin_capture("https://hh.ru/applicant/profile/me")

    with pytest.raises(BrowserSpikeTransportError, match="did not poll the loopback controller"):
        coordinator.wait_capture(request_id, 0.01)


def test_get_only_timeout_identifies_post_dispatch_capture_timeout() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    request_id = coordinator.begin_capture("https://hh.ru/applicant/profile/me")
    coordinator.command()

    with pytest.raises(BrowserSpikeTransportError, match="timed out after extension dispatch"):
        coordinator.wait_capture(request_id, 0.01)


def test_get_only_extension_failure_surfaces_stable_safe_code() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    request_id = coordinator.begin_capture("https://hh.ru/applicant/profile/me")
    coordinator.command()
    coordinator.submit_extension_failure(
        request_id=request_id,
        error_code="M23_EXTENSION_HH_FETCH_FAILED",
    )

    with pytest.raises(BrowserSpikeTransportError, match="M23_EXTENSION_HH_FETCH_FAILED"):
        coordinator.wait_capture(request_id, 0.1)


def test_get_only_extension_failure_rejects_unapproved_code() -> None:
    coordinator = ExtensionGetOnlyCaptureCoordinator()
    request_id = coordinator.begin_capture("https://hh.ru/applicant/profile/me")
    coordinator.command()

    with pytest.raises(BrowserSpikeInputError, match="failure code is invalid"):
        coordinator.submit_extension_failure(
            request_id=request_id,
            error_code="raw exception text",
        )


def test_extension_manifest_keeps_get_only_permissions_without_loopback_content_script() -> None:
    manifest = json.loads((_extension_root() / "manifest.json").read_text(encoding="utf-8"))

    scripts = [script for item in manifest["content_scripts"] for script in item["js"]]
    assert scripts == ["application_state_bridge.js", "content.js", "e2e_content.js", "application_content.js"]
    assert manifest["version"] == "0.2.4"
    assert "webRequest" in manifest["permissions"]
    assert "http://127.0.0.1/*" in manifest["host_permissions"]
    assert all(item.get("js") != ["m23_wake.js"] for item in manifest["content_scripts"])


def test_extension_wake_page_reports_ready_then_messages_service_worker() -> None:
    html = (_extension_root() / "m23_wake.html").read_text(encoding="utf-8")
    source = (_extension_root() / "m23_wake.js").read_text(encoding="utf-8")

    assert 'src="m23_wake.js"' in html
    assert 'EXPECTED_VERSION = "0.2.4"' in source
    assert 'fetch(`${LOOPBACK_BASE}/m23-page-ready`' in source
    assert "extension_id: chrome.runtime.id" in source
    assert "version: chrome.runtime.getManifest().version" in source
    assert 'chrome.runtime.sendMessage({' in source
    assert 'type: "m23-wake"' in source


def test_extension_reload_page_uses_runtime_reload_without_hh_navigation() -> None:
    html = (_extension_root() / "m23_reload.html").read_text(encoding="utf-8")
    source = (_extension_root() / "m23_reload.js").read_text(encoding="utf-8")

    assert 'src="m23_reload.js"' in html
    assert "chrome.runtime.reload();" in source
    assert "hh.ru" not in source


def test_extension_service_worker_uses_exact_extension_page_wake_and_bounded_session() -> None:
    source = (_extension_root() / "service_worker.js").read_text(encoding="utf-8")

    assert 'M23_RUNTIME_VERSION = "0.2.4"' in source
    assert 'M23_WAKE_PAGE = "m23_wake.html"' in source
    assert 'M23_WORKER_CONTRACT = "m23-get-only-worker-v1"' in source
    assert 'message.type === "m23-wake"' in source
    assert "chrome.runtime.getURL(M23_WAKE_PAGE)" in source
    assert "sender.id !== chrome.runtime.id" in source
    assert "sender.url !== expectedWakeUrl" in source
    assert "message.version !== M23_RUNTIME_VERSION" in source
    assert "runM23GetOnlySession()" in source
    assert "M23_MAX_COMMANDS_PER_WAKE = 16" in source
    assert 'loopbackFetch("/get-only-command")' in source
    assert 'loopbackFetch("/m23-worker-ready"' in source
    assert 'command.action === "wait"' in source
    assert 'command.action !== "fetch_get"' in source
    assert "setInterval(" not in source
    assert "chrome.webRequest.onBeforeRequest.addListener" not in source
    assert 'method: "GET"' in source
    assert 'credentials: "include"' in source
    assert 'target.hostname.toLowerCase() !== "hh.ru"' in source
    assert 'target.pathname === "/applicant/profile/me"' in source
    assert "GET_ONLY_RESUME_PATH.test(target.pathname)" in source
    assert "GET_ONLY_MAX_HTML_BYTES" in source
    assert "response.body.getReader()" in source
    assert 'new TextDecoder("utf-8", { fatal: true })' in source
    assert "response.text()" not in source
    assert 'loopbackFetch("/capture"' in source
    assert 'loopbackFetch("/m23-error"' in source
    assert "M23_EXTENSION_HH_FETCH_FAILED" in source
    assert "M23_EXTENSION_CAPTURE_DELIVERY_REJECTED" in source


def test_get_only_launcher_discovers_installed_extension_and_uses_extension_page() -> None:
    source = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "hh_retrieval"
        / "browser_extension_get_only.py"
    ).read_text(encoding="utf-8")

    assert '_M23_EXTENSION_WAKE_PAGE = "m23_wake.html"' in source
    assert '_M23_EXTENSION_RELOAD_PAGE = "m23_reload.html"' in source
    assert "_GET_ONLY_COMMAND_WAIT_SECONDS = 15.0" in source
    assert 'coordinator.command(wait_seconds=_GET_ONLY_COMMAND_WAIT_SECONDS)' in source
    assert "installed = _discover_m23_extension(profile_root)" in source
    assert 'wake_url = f"chrome-extension://{installed.extension_id}/{_M23_EXTENSION_WAKE_PAGE}"' in source
    assert 'reload_url = f"chrome-extension://{installed.extension_id}/{_M23_EXTENSION_RELOAD_PAGE}"' not in source
    assert '"--headless=new"' in source
    assert '"about:blank"' not in source
    assert "--load-extension=" not in source
    assert "--disable-extensions-except=" not in source


def test_dedicated_chrome_launcher_is_background_headless_only() -> None:
    import inspect

    from hh_retrieval import browser_extension_get_only as module

    helper = inspect.getsource(module._restart_dedicated_chrome_headless)
    launcher = inspect.getsource(module.launch_dedicated_chrome_get_only)

    assert '"--headless=new"' in helper
    assert "Stop-Process" in helper
    assert "CREATE_NO_WINDOW" in inspect.getsource(module._hidden_chrome_process_kwargs)
    assert "_M23_EXTENSION_RELOAD_PAGE" not in launcher
    assert "visible Chrome profile" not in launcher
