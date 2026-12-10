from __future__ import annotations

import json
import socket
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from hh_retrieval.phase2 import MAX_RAW_HTML_BYTES
from hh_retrieval.phase15_browser_spike import BrowserCapture, BrowserSpikeInputError
from hh_retrieval.phase15_extension_spike import (
    MAX_CAPTURE_JSON_BYTES,
    BrowserNativeExtensionNavigator,
    ExtensionCaptureCoordinator,
    _is_vacancy_access_denied_capture,
)


PROFILE_URL = "https://hh.ru/applicant/profile/me"
VACANCY_URL = "https://hh.ru/vacancy/123"
CHALLENGE_URL = "https://hh.ru/account/captcha"
CONTRACT_HEADERS = {"X-JobSearchOS-Phase15": "browser-native-v1"}


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_coordinator_captures_current_profile_without_navigation() -> None:
    coordinator = ExtensionCaptureCoordinator()
    request_id = coordinator.begin_capture(PROFILE_URL)

    command = coordinator.command(PROFILE_URL)
    assert command == {"action": "capture", "request_id": request_id}

    coordinator.submit_capture(
        request_id=request_id,
        status_code=200,
        final_url=PROFILE_URL,
        html="<html>profile</html>",
    )
    capture = coordinator.wait_capture(request_id, 1.0)
    assert capture.status_code == 200
    assert capture.final_url == PROFILE_URL


def test_coordinator_captures_redirect_or_challenge_after_one_navigation() -> None:
    coordinator = ExtensionCaptureCoordinator()
    request_id = coordinator.begin_capture(VACANCY_URL)

    first = coordinator.command(PROFILE_URL)
    assert first == {"action": "navigate", "request_id": request_id, "url": VACANCY_URL}

    second = coordinator.command(CHALLENGE_URL)
    assert second == {"action": "capture", "request_id": request_id}
    assert coordinator.safe_diagnostics() == {
        "command_polls": 2,
        "navigation_issued": 1,
        "capture_received": 0,
        "capture_accepted": 0,
        "capture_rejected": 0,
        "capture_submitted": 0,
    }


def test_coordinator_rejects_missing_document_status() -> None:
    coordinator = ExtensionCaptureCoordinator()
    request_id = coordinator.begin_capture(PROFILE_URL)
    coordinator.command(PROFILE_URL)

    with pytest.raises(BrowserSpikeInputError, match="status"):
        coordinator.submit_capture(
            request_id=request_id,
            status_code=None,  # type: ignore[arg-type]
            final_url=PROFILE_URL,
            html="<html>profile</html>",
        )
    counts = coordinator.safe_diagnostics()
    assert counts["capture_received"] == 1
    assert counts["capture_rejected"] == 1
    assert counts["capture_submitted"] == 0


def test_capture_json_boundary_covers_worst_case_parser_sized_html() -> None:
    assert MAX_CAPTURE_JSON_BYTES > 2 * MAX_RAW_HTML_BYTES


def test_loopback_bridge_is_header_gated_and_returns_in_memory_capture() -> None:
    port = _free_loopback_port()
    opener = build_opener(ProxyHandler({}))
    result: list[object] = []

    with BrowserNativeExtensionNavigator(port=port, timeout_seconds=3.0) as navigator:
        unauthorized = Request(
            f"http://127.0.0.1:{port}/command?current_url={quote(PROFILE_URL, safe='')}"
        )
        with pytest.raises(HTTPError) as rejected:
            opener.open(unauthorized, timeout=1.0)
        assert rejected.value.code == 403

        worker = threading.Thread(target=lambda: result.append(navigator.capture(PROFILE_URL)))
        worker.start()

        command_request = Request(
            f"http://127.0.0.1:{port}/command?current_url={quote(PROFILE_URL, safe='')}",
            headers=CONTRACT_HEADERS,
        )
        with opener.open(command_request, timeout=2.0) as response:
            command = json.loads(response.read().decode("utf-8"))
        assert command["action"] == "capture"

        payload = json.dumps(
            {
                "request_id": command["request_id"],
                "status_code": 200,
                "final_url": PROFILE_URL,
                "html": "<html>profile</html>",
            }
        ).encode("utf-8")
        capture_request = Request(
            f"http://127.0.0.1:{port}/capture",
            method="POST",
            headers={**CONTRACT_HEADERS, "Content-Type": "application/json"},
            data=payload,
        )
        with opener.open(capture_request, timeout=2.0) as response:
            accepted = json.loads(response.read().decode("utf-8"))
        assert accepted == {"action": "accepted"}

        worker.join(timeout=2.0)
        assert not worker.is_alive()

    capture = result[0]
    assert capture.status_code == 200
    assert capture.final_url == PROFILE_URL


def test_capture_diagnostics_counts_only_gate_accepted_posts_rejected_by_validation() -> None:
    port = _free_loopback_port()
    opener = build_opener(ProxyHandler({}))
    url = f"http://127.0.0.1:{port}/capture"

    with BrowserNativeExtensionNavigator(port=port, timeout_seconds=3.0) as navigator:
        for headers, body, status, count in (
            ({}, b"{}", 403, 0),
            (CONTRACT_HEADERS, b"not-json", 400, 1),
            (CONTRACT_HEADERS, b"[]", 400, 2),
            ({**CONTRACT_HEADERS, "Content-Length": str(MAX_CAPTURE_JSON_BYTES + 1)}, b"x", 413, 3),
            (CONTRACT_HEADERS, b"{}", 409, 4),
        ):
            request = Request(url, method="POST", headers=headers, data=body)
            with pytest.raises(HTTPError) as rejected:
                opener.open(request, timeout=1.0)
            with rejected.value as response:
                assert response.code == status
            counts = navigator.safe_diagnostics()["controller_counts"]
            assert counts["command_polls"] == 0
            assert counts["capture_received"] == counts["capture_rejected"] == count
            assert counts["capture_accepted"] == 0


def test_vacancy_access_denied_403_is_distinct_from_protection_challenge() -> None:
    denied = BrowserCapture(
        status_code=403,
        final_url=VACANCY_URL,
        html=(
            "<html><body>"
            "Вам недоступна эта вакансия. "
            "Войдите как пользователь, у которого есть доступ на просмотр, "
            "либо как работодатель, создавший эту вакансию."
            "</body></html>"
        ),
    )
    challenge = BrowserCapture(
        status_code=403,
        final_url=VACANCY_URL,
        html="<html><body>Подтвердите, что вы не робот</body></html>",
    )

    assert _is_vacancy_access_denied_capture(denied) is True
    assert _is_vacancy_access_denied_capture(challenge) is False


def test_vacancy_access_denied_uses_rendered_semantics_not_raw_status_or_markup() -> None:
    rendered_denied = BrowserCapture(
        status_code=200,
        final_url=VACANCY_URL,
        html=(
            "<html><body>"
            "<p>Вам недоступна <strong>эта вакансия</strong>.</p>"
            "<p>Войдите как пользователь, у которого есть доступ&nbsp;на <span>просмотр</span>, "
            "либо как работодатель, <em>создавший эту вакансию</em>.</p>"
            "</body></html>"
        ),
    )
    auth_failure = BrowserCapture(
        status_code=401,
        final_url=VACANCY_URL,
        html=rendered_denied.html,
    )
    challenged_denied = BrowserCapture(
        status_code=403,
        final_url=VACANCY_URL,
        html=rendered_denied.html + "<p>Подтвердите, что вы не робот</p>",
    )

    assert _is_vacancy_access_denied_capture(rendered_denied) is True
    assert _is_vacancy_access_denied_capture(auth_failure) is False
    assert _is_vacancy_access_denied_capture(challenged_denied) is False


def test_extension_surface_is_browser_native_and_narrow() -> None:
    tool_root = Path(__file__).resolve().parents[1]
    extension_root = tool_root / "browser_extension" / "phase15_native"
    manifest = json.loads((extension_root / "manifest.json").read_text(encoding="utf-8"))
    service_worker = (extension_root / "service_worker.js").read_text(encoding="utf-8")
    content = (extension_root / "content.js").read_text(encoding="utf-8")

    assert manifest["permissions"] == ["webRequest"]
    assert set(manifest["host_permissions"]) == {
        "https://hh.ru/*",
        "https://*.hh.ru/*",
        "http://127.0.0.1/*",
    }
    assert "debugger" not in manifest["permissions"]
    assert "proxy" not in manifest["permissions"]
    assert "nativeMessaging" not in manifest["permissions"]
    assert "webRequestBlocking" not in manifest["permissions"]
    assert "window.location.assign" in content
    assert "navigator.webdriver" not in content
    assert "chrome.debugger" not in service_worker
    assert "127.0.0.1:9233" in service_worker


def test_extension_launcher_uses_supported_branded_chrome_setup_without_cdp() -> None:
    tool_root = Path(__file__).resolve().parents[1]
    script = (tool_root / "scripts" / "phase15-extension-spike.ps1").read_text(encoding="utf-8")

    script.encode("ascii")
    assert "PHASE15_EXTENSION_SETUP_REQUIRED=1" in script
    assert "chrome://extensions/" in script
    assert "Load unpacked" in script
    assert "[switch]$ExtensionReady" in script
    assert "if (-not $ExtensionReady)" in script
    assert "PHASE15_CHROME_PREFERENCES" not in script
    assert "PHASE15_EXTENSION_NAME" not in script
    assert "Default\\Preferences" not in script
    assert "--user-data-dir=$ProfilePath" in script
    assert "--load-extension" not in script
    assert "--disable-extensions-except" not in script
    assert "--remote-debugging" not in script
    assert "--headless" not in script
    assert "--disable-blink-features" not in script
    assert "--proxy-server" not in script
    assert "websocket" not in script.lower()


def test_extension_launcher_never_counts_unwrapped_process_results() -> None:
    tool_root = Path(__file__).resolve().parents[1]
    script = (tool_root / "scripts" / "phase15-extension-spike.ps1").read_text(encoding="utf-8")

    assert "$Existing.Count" not in script
    assert "$Remaining.Count" not in script
    assert "(Get-DedicatedChromeProcesses -ExpectedProfilePath $ExpectedProfilePath).Count" not in script
