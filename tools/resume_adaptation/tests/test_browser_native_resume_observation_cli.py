from __future__ import annotations

from hh_retrieval.browser_search_transport import BrowserSearchTransportError
from hh_retrieval.phase15_browser_spike import BrowserSpikeTransportError
from resume_adaptation.browser_native_resume_observation_cli import _safe_error_code


def test_m23_cli_maps_extension_not_polling_to_stable_safe_code() -> None:
    exc = BrowserSpikeTransportError(
        "Browser-native GET-only extension did not poll the loopback controller."
    )

    assert _safe_error_code(exc) == "M23_EXTENSION_NOT_POLLING"


def test_m23_cli_maps_post_dispatch_timeout_to_stable_safe_code() -> None:
    exc = BrowserSpikeTransportError(
        "Browser-native GET-only capture timed out after extension dispatch."
    )

    assert _safe_error_code(exc) == "M23_CAPTURE_TIMEOUT_AFTER_DISPATCH"


def test_m23_cli_maps_missing_installed_extension_to_stable_safe_code() -> None:
    exc = BrowserSpikeTransportError(
        "Dedicated Chrome profile does not contain an enabled Job Search OS extension."
    )

    assert _safe_error_code(exc) == "M23_EXTENSION_NOT_INSTALLED"


def test_m23_cli_maps_disabled_extension_to_stable_safe_code() -> None:
    exc = BrowserSpikeTransportError(
        "Dedicated Chrome profile Job Search OS extension is explicitly disabled."
    )

    assert _safe_error_code(exc) == "M23_EXTENSION_DISABLED"


def test_m23_cli_maps_extension_source_mismatch_to_stable_safe_code() -> None:
    exc = BrowserSpikeTransportError(
        "Dedicated Chrome profile Job Search OS extension source is not current."
    )

    assert _safe_error_code(exc) == "M23_EXTENSION_SOURCE_MISMATCH"


def test_m23_cli_preserves_allowlisted_extension_failure_code() -> None:
    exc = BrowserSpikeTransportError(
        "Browser-native GET-only extension reported M23_EXTENSION_HH_FETCH_FAILED."
    )

    assert _safe_error_code(exc) == "M23_EXTENSION_HH_FETCH_FAILED"


def test_m23_cli_maps_worker_not_ready_to_stable_safe_code() -> None:
    exc = BrowserSpikeTransportError("M23 extension service worker did not report ready.")

    assert _safe_error_code(exc) == "M23_EXTENSION_WORKER_NOT_READY"


def test_m23_cli_maps_stale_extension_runtime_to_stable_safe_code() -> None:
    exc = BrowserSpikeTransportError("M23 extension wake page runtime version is not current.")

    assert _safe_error_code(exc) == "M23_EXTENSION_RUNTIME_VERSION_MISMATCH"


def test_m23_cli_maps_missing_chrome_without_leaking_message() -> None:
    exc = BrowserSearchTransportError("Google Chrome executable was not found.")

    assert _safe_error_code(exc) == "M23_CHROME_NOT_FOUND"


def test_m23_cli_source_reports_extension_wake_and_loopback_transport_separately() -> None:
    from resume_adaptation import browser_native_resume_observation_cli as module

    source = module.__file__
    assert source is not None
    text = open(source, encoding="utf-8").read()
    assert 'safe_report["local_loopback_control_methods"] = ["GET"]' in text
    assert 'safe_report["local_loopback_wake_navigation_count"] = 0' in text
    assert 'safe_report["extension_wake_navigation_count"] = 1' in text
    assert 'safe_report["extension_reload_navigation_count"] = 1' in text
    assert 'safe_report["extension_ready_handshake_count"] = 1' in text
    assert 'safe_report["extension_worker_ready_handshake_count"] = 1' in text
    assert "fetcher.wait_extension_ready(" in text
    assert "fetcher.wait_extension_worker_ready(" in text
