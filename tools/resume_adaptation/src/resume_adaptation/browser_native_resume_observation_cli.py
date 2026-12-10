from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from hh_retrieval.browser_extension_get_only import (
    BrowserNativeExtensionGetOnlyFetcher,
    launch_dedicated_chrome_get_only,
)
from hh_retrieval.browser_search_transport import BrowserSearchTransportError
from hh_retrieval.phase15_browser_spike import (
    BrowserSpikeError,
    BrowserSpikeInputError,
    BrowserSpikeTransportError,
    require_browser_spike_local,
)
from hh_retrieval.runtime import LiveNetworkDenied

from .browser_native_resume_observation import (
    BrowserNativeResumeObservationError,
    run_browser_native_resume_observation,
    stopped_safe_report,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="resume-adaptation-hh-browser-native-observe",
        description="Collect bounded read-only HH resume structural evidence via browser extension.",
    )
    parser.add_argument("--m22-report", required=True)
    parser.add_argument("--safe-output", required=True)
    parser.add_argument("--private-output", required=True)
    parser.add_argument("--sample-limit", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=45.0)
    return parser


def _read_json_object(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BrowserNativeResumeObservationError("M23_INPUT_JSON_INVALID") from exc
    if not isinstance(value, dict):
        raise BrowserNativeResumeObservationError("M23_INPUT_JSON_NOT_OBJECT")
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(raw)
    temporary.replace(path)


def _safe_error_code(exc: BaseException) -> str:
    if isinstance(exc, BrowserNativeResumeObservationError):
        return exc.code
    if isinstance(exc, BrowserSpikeTransportError):
        message = str(exc)
        extension_failure = re.fullmatch(
            r"Browser-native GET-only extension reported (M23_EXTENSION_[A-Z_]+)\.",
            message,
        )
        if extension_failure is not None:
            return extension_failure.group(1)
        mapping = {
            "GET-only loopback port is unavailable.": "M23_LOOPBACK_PORT_UNAVAILABLE",
            "GET-only loopback controller is not running.": "M23_LOOPBACK_CONTROLLER_NOT_RUNNING",
            "Browser-native GET-only extension did not poll the loopback controller.": (
                "M23_EXTENSION_NOT_POLLING"
            ),
            "Browser-native GET-only capture timed out after extension dispatch.": (
                "M23_CAPTURE_TIMEOUT_AFTER_DISPATCH"
            ),
            "Browser-native GET-only capture result timed out.": "M23_CAPTURE_RESULT_TIMEOUT",
            "Could not start dedicated visible Chrome profile.": "M23_CHROME_LAUNCH_FAILED",
            "Browser-native HH GET-only capture requires Windows.": "M23_WINDOWS_REQUIRED",
            "LOCALAPPDATA is required for dedicated Chrome profile.": "M23_LOCALAPPDATA_MISSING",
            "Dedicated Chrome profile must not be symbolic link.": "M23_PROFILE_PATH_UNSAFE",
            "Dedicated Chrome profile does not contain an enabled Job Search OS extension.": (
                "M23_EXTENSION_NOT_INSTALLED"
            ),
            "Dedicated Chrome profile contains multiple enabled Job Search OS extensions.": (
                "M23_EXTENSION_INSTALL_AMBIGUOUS"
            ),
            "Dedicated Chrome profile Job Search OS extension version is not current.": (
                "M23_EXTENSION_VERSION_MISMATCH"
            ),
            "Dedicated Chrome profile Job Search OS extension is explicitly disabled.": (
                "M23_EXTENSION_DISABLED"
            ),
            "Dedicated Chrome profile Job Search OS extension source is not current.": (
                "M23_EXTENSION_SOURCE_MISMATCH"
            ),
            "M23 extension wake page did not report ready.": "M23_EXTENSION_WAKE_PAGE_NOT_READY",
            "M23 extension wake page identity does not match installed extension.": (
                "M23_EXTENSION_ID_MISMATCH"
            ),
            "M23 extension wake page runtime version is not current.": (
                "M23_EXTENSION_RUNTIME_VERSION_MISMATCH"
            ),
            "M23 extension service worker did not report ready.": (
                "M23_EXTENSION_WORKER_NOT_READY"
            ),
            "M23 extension service worker identity does not match installed extension.": (
                "M23_EXTENSION_WORKER_ID_MISMATCH"
            ),
            "M23 extension service worker runtime version is not current.": (
                "M23_EXTENSION_WORKER_VERSION_MISMATCH"
            ),
            "M23 extension service worker contract is not current.": (
                "M23_EXTENSION_WORKER_CONTRACT_MISMATCH"
            ),
        }
        return mapping.get(message, "M23_BROWSER_TRANSPORT_ERROR")
    if isinstance(exc, BrowserSearchTransportError):
        if str(exc) == "Google Chrome executable was not found.":
            return "M23_CHROME_NOT_FOUND"
        return "M23_CHROME_STARTUP_ERROR"
    if isinstance(exc, BrowserSpikeInputError):
        return "M23_BROWSER_INPUT_INVALID"
    if isinstance(exc, LiveNetworkDenied):
        return "M23_LIVE_NETWORK_DENIED"
    if isinstance(exc, BrowserSpikeError):
        return "M23_BROWSER_ERROR"
    if isinstance(exc, OSError):
        return "M23_OS_ERROR"
    return "M23_UNEXPECTED_ERROR"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    m22_path = Path(args.m22_report).resolve()
    safe_output = Path(args.safe_output).resolve()
    private_output = Path(args.private_output).resolve()
    extension_wake_launched = False
    extension_ready = False
    extension_worker_ready = False

    try:
        require_browser_spike_local()
        m22_report = _read_json_object(m22_path)
        source_sha = _sha256(m22_path)
        with BrowserNativeExtensionGetOnlyFetcher(timeout_seconds=args.timeout) as fetcher:
            extension_id = launch_dedicated_chrome_get_only()
            extension_wake_launched = True
            fetcher.wait_extension_ready(
                extension_id=extension_id,
                timeout_seconds=min(float(args.timeout), 15.0),
            )
            extension_ready = True
            fetcher.wait_extension_worker_ready(
                extension_id=extension_id,
                timeout_seconds=min(float(args.timeout), 15.0),
            )
            extension_worker_ready = True
            safe_report, private_packet = run_browser_native_resume_observation(
                m22_report,
                source_m22_report_sha256=source_sha,
                fetcher=fetcher,
                sample_limit=args.sample_limit,
            )
        safe_report["local_loopback_control_methods"] = ["GET"]
        safe_report["local_loopback_wake_navigation_count"] = 0
        safe_report["extension_wake_navigation_count"] = 1
        safe_report["extension_reload_navigation_count"] = 1
        safe_report["extension_ready_handshake_count"] = 1
        safe_report["extension_worker_ready_handshake_count"] = 1
        private_packet["local_loopback_control_methods"] = ["GET"]
        private_packet["local_loopback_wake_navigation_count"] = 0
        private_packet["extension_wake_navigation_count"] = 1
        private_packet["extension_reload_navigation_count"] = 1
        private_packet["extension_ready_handshake_count"] = 1
        private_packet["extension_worker_ready_handshake_count"] = 1
        _write_json(private_output, private_packet)
        safe_report["private_packet_sha256"] = _sha256(private_output)
        _write_json(safe_output, safe_report)
    except (
        BrowserNativeResumeObservationError,
        BrowserSearchTransportError,
        BrowserSpikeError,
        BrowserSpikeInputError,
        LiveNetworkDenied,
        OSError,
    ) as exc:
        report = stopped_safe_report(_safe_error_code(exc))
        report["local_loopback_control_methods"] = ["GET"]
        report["local_loopback_wake_navigation_count"] = 0
        report["extension_wake_navigation_count"] = 1 if extension_wake_launched else 0
        report["extension_reload_navigation_count"] = 1 if extension_wake_launched else 0
        report["extension_ready_handshake_count"] = 1 if extension_ready else 0
        report["extension_worker_ready_handshake_count"] = 1 if extension_worker_ready else 0
        _write_json(safe_output, report)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 2

    print(json.dumps(safe_report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
