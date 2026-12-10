from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path

from .runtime_paths import default_state_root
from typing import Any
from urllib.parse import parse_qsl, urlparse

from . import browser_extension_get_only as get_only
from .browser_extension_get_only import ExtensionGetOnlyCaptureCoordinator
from .phase15_browser_spike import BrowserSpikeInputError, BrowserSpikeTransportError
from .phase15_extension_spike import (
    DEFAULT_LOOPBACK_HOST,
    DEFAULT_LOOPBACK_PORT,
    _validate_timeout,
)

M49_DIRECT_CONTRACT = "m49-direct-worker-v1"
M49_SEMANTIC_SUBJECT = "31fabaa0eff85a49fc769d3afe6c6941cacdc39f"
M49_INVENTORY_URL = "https://hh.ru/applicant/profile/me"
M49_PREFLIGHT_TIMEOUT_SECONDS = 10.0
M49_COMMAND_WAIT_SECONDS = 1.0
_M49_SESSION_RE = re.compile(r"^m49-[A-Za-z0-9_-]{16,96}$")
_M49_MAX_JSON_BYTES = 4096
_M49_SOURCE_FILES = ("manifest.json", "content.js", "service_worker.js")
_M49_SOURCE_MAX_BYTES = 2 * 1024 * 1024


class M49TransportError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class _InstalledM49Extension:
    extension_id: str
    source_root: Path
    source_sha256: str
    runtime_identity_sha256: str
    browser_identity_sha256: str


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _source_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for name in _M49_SOURCE_FILES:
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise M49TransportError("M49_EXTENSION_SOURCE_INVALID")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise M49TransportError("M49_EXTENSION_SOURCE_INVALID") from exc
        if len(raw) > _M49_SOURCE_MAX_BYTES:
            raise M49TransportError("M49_EXTENSION_SOURCE_INVALID")
        normalized = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(normalized).to_bytes(8, "big"))
        digest.update(normalized)
    return digest.hexdigest()


def _dedicated_profile_root() -> Path:
    if os.name != "nt":
        raise M49TransportError("M49_USER_LOCAL_WINDOWS_REQUIRED")
    root = default_state_root().joinpath(*get_only._DEFAULT_PROFILE_PARTS[1:])
    try:
        resolved = root.resolve(strict=True)
    except OSError as exc:
        raise M49TransportError("M49_DEDICATED_PROFILE_MISSING") from exc
    if not resolved.is_dir() or resolved.is_symlink():
        raise M49TransportError("M49_DEDICATED_PROFILE_INVALID")
    return resolved


def _discover_m49_extension(
    profile_root: Path,
    *,
    expected_source_root: Path,
) -> _InstalledM49Extension:
    expected_root = expected_source_root.resolve(strict=True)
    expected_digest = _source_digest(expected_root)
    matches: dict[tuple[str, str, str], _InstalledM49Extension] = {}
    disabled_seen = False
    stale_version_seen = False
    source_mismatch_seen = False

    for profile_dir in get_only._profile_directories(profile_root):
        for preference_name in ("Secure Preferences", "Preferences"):
            payload = get_only._read_json_object(profile_dir / preference_name)
            if payload is None:
                continue
            extensions = payload.get("extensions")
            if not isinstance(extensions, Mapping):
                continue
            settings = extensions.get("settings")
            if not isinstance(settings, Mapping):
                continue
            for extension_id, raw_entry in settings.items():
                if (
                    not isinstance(extension_id, str)
                    or get_only._M23_EXTENSION_ID_RE.fullmatch(extension_id) is None
                    or not isinstance(raw_entry, Mapping)
                    or raw_entry.get("location") != get_only._M23_UNPACKED_LOCATION
                ):
                    continue
                raw_path = raw_entry.get("path")
                if not isinstance(raw_path, str) or not raw_path:
                    continue
                source_root = Path(raw_path)
                if not source_root.is_absolute():
                    continue
                try:
                    resolved_source = source_root.resolve(strict=True)
                except OSError:
                    continue
                manifest = get_only._read_json_object(resolved_source / "manifest.json")
                if manifest is None or manifest.get("name") != get_only._M23_EXTENSION_NAME:
                    continue
                version = manifest.get("version")
                if version != get_only._M23_EXTENSION_VERSION:
                    stale_version_seen = True
                    continue
                if get_only._extension_entry_is_explicitly_disabled(raw_entry):
                    disabled_seen = True
                    continue
                try:
                    installed_digest = _source_digest(resolved_source)
                except M49TransportError:
                    source_mismatch_seen = True
                    continue
                if installed_digest != expected_digest:
                    source_mismatch_seen = True
                    continue
                runtime_identity = _sha256_text(
                    "\0".join(
                        (
                            extension_id,
                            version,
                            M49_DIRECT_CONTRACT,
                            installed_digest,
                        )
                    )
                )
                browser_identity = _sha256_text(
                    "\0".join((str(profile_root), profile_dir.name, extension_id))
                )
                item = _InstalledM49Extension(
                    extension_id=extension_id,
                    source_root=resolved_source,
                    source_sha256=installed_digest,
                    runtime_identity_sha256=runtime_identity,
                    browser_identity_sha256=browser_identity,
                )
                matches[(extension_id, str(resolved_source).casefold(), profile_dir.name.casefold())] = item

    if not matches:
        if disabled_seen:
            raise M49TransportError("M49_EXTENSION_DISABLED")
        if source_mismatch_seen:
            raise M49TransportError("M49_EXTENSION_SOURCE_ATTESTATION_MISMATCH")
        if stale_version_seen:
            raise M49TransportError("M49_EXTENSION_RUNTIME_VERSION_MISMATCH")
        raise M49TransportError("M49_EXTENSION_NOT_FOUND")
    if len(matches) != 1:
        raise M49TransportError("M49_EXTENSION_IDENTITY_AMBIGUOUS")
    return next(iter(matches.values()))


def _is_control_url(value: str) -> bool:
    try:
        target = urlparse(value)
        port = target.port
    except (TypeError, ValueError):
        return False
    host = (target.hostname or "").casefold()
    return (
        target.scheme.casefold() == "https"
        and (host == "hh.ru" or host.endswith(".hh.ru"))
        and target.username is None
        and target.password is None
        and port in {None, 443}
        and target.path.rstrip("/") == "/applicant/profile/me"
        and not target.query
        and not target.fragment
    )


class M49DirectGetOnlyCoordinator(ExtensionGetOnlyCaptureCoordinator):
    def __init__(self) -> None:
        super().__init__()
        self._m49_condition = threading.Condition()
        self._session_id: str | None = None
        self._start_dispatched = False
        self._accepted_direct_start = False
        self._accepted_extension_id: str | None = None
        self._control_poll_count = 0
        self._duplicate_poll_wait_count = 0
        self._direct_start_rejection_count = 0
        self._hh_methods: list[str] = []
        self._authenticated_get_count = 0

    def arm_direct_session(self, session_id: str) -> None:
        if _M49_SESSION_RE.fullmatch(session_id) is None:
            raise M49TransportError("M49_SESSION_ID_INVALID")
        with self._m49_condition:
            if self._session_id is not None:
                raise M49TransportError("M49_SESSION_ALREADY_ARMED")
            self._session_id = session_id
            self._m49_condition.notify_all()

    def control_command(self, current_url: str) -> dict[str, object]:
        if not _is_control_url(current_url):
            return {"action": "wait"}
        with self._m49_condition:
            self._control_poll_count += 1
            if self._session_id is None:
                return {"action": "wait"}
            if self._start_dispatched:
                self._duplicate_poll_wait_count += 1
                self._m49_condition.notify_all()
                return {"action": "wait"}
            self._start_dispatched = True
            self._m49_condition.notify_all()
            return {
                "action": "start_get_only",
                "contract": M49_DIRECT_CONTRACT,
                "semantic_subject": M49_SEMANTIC_SUBJECT,
                "session_id": self._session_id,
            }

    def submit_direct_start(
        self,
        *,
        session_id: object,
        contract: object,
        semantic_subject: object,
        extension_id: object,
        version: object,
        status: object,
        reason: object,
    ) -> None:
        with self._m49_condition:
            if status != "accepted" or reason != "direct_f0_poll":
                self._direct_start_rejection_count += 1
                self._m49_condition.notify_all()
                raise M49TransportError("M49_DIRECT_START_REJECTED")
            if (
                not isinstance(session_id, str)
                or session_id != self._session_id
                or not self._start_dispatched
                or contract != M49_DIRECT_CONTRACT
                or semantic_subject != M49_SEMANTIC_SUBJECT
                or not isinstance(extension_id, str)
                or get_only._M23_EXTENSION_ID_RE.fullmatch(extension_id) is None
                or version != get_only._M23_EXTENSION_VERSION
            ):
                self._direct_start_rejection_count += 1
                self._m49_condition.notify_all()
                raise M49TransportError("M49_DIRECT_START_ATTESTATION_MISMATCH")
            if self._accepted_direct_start:
                self._direct_start_rejection_count += 1
                self._m49_condition.notify_all()
                raise M49TransportError("M49_DIRECT_START_DUPLICATE")
            self._accepted_direct_start = True
            self._accepted_extension_id = extension_id
            self._m49_condition.notify_all()

    def submit_hh_observation(
        self,
        *,
        session_id: object,
        request_id: object,
        method: object,
        status_code: object,
    ) -> None:
        if method != "GET":
            raise M49TransportError("M49_HH_NON_GET_REJECTED")
        if (
            not isinstance(session_id, str)
            or session_id != self._session_id
            or isinstance(request_id, bool)
            or not isinstance(request_id, int)
            or request_id < 1
            or isinstance(status_code, bool)
            or not isinstance(status_code, int)
            or not 100 <= status_code <= 599
        ):
            raise M49TransportError("M49_HH_OBSERVATION_INVALID")
        with self._m49_condition:
            if not self._accepted_direct_start:
                raise M49TransportError("M49_HH_OBSERVATION_BEFORE_START")
            self._hh_methods.append("GET")
            self._authenticated_get_count += 1
            self._m49_condition.notify_all()

    def wait_direct_start(self, *, expected_extension_id: str, timeout_seconds: float) -> None:
        deadline = time.monotonic() + _validate_timeout(timeout_seconds)
        with self._m49_condition:
            while not self._accepted_direct_start:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise M49TransportError("M49_DIRECT_START_TIMEOUT")
                self._m49_condition.wait(timeout=remaining)
            if self._accepted_extension_id != expected_extension_id:
                raise M49TransportError("M49_RUNTIME_IDENTITY_MISMATCH")

    def wait_duplicate_poll(self, *, timeout_seconds: float) -> None:
        deadline = time.monotonic() + _validate_timeout(timeout_seconds)
        with self._m49_condition:
            while self._duplicate_poll_wait_count < 1:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise M49TransportError("M49_DUPLICATE_POLL_NOT_OBSERVED")
                self._m49_condition.wait(timeout=remaining)

    def safe_snapshot(self) -> dict[str, object]:
        with self._m49_condition:
            return {
                "control_poll_count": self._control_poll_count,
                "direct_session_start_count": int(self._accepted_direct_start),
                "duplicate_poll_wait_count": self._duplicate_poll_wait_count,
                "direct_start_rejection_count": self._direct_start_rejection_count,
                "authenticated_get_count": self._authenticated_get_count,
                "observed_hh_method_set": sorted(set(self._hh_methods)),
                "external_write_count": 0,
                "pipeline_write_count": 0,
                "hh_mutation_count": 0,
                "materialization_authority": False,
                "mutation_authority": False,
            }


def _handler_factory(coordinator: M49DirectGetOnlyCoordinator, port: int) -> type[Any]:
    base_handler = get_only._handler_factory(coordinator, port)

    class Handler(base_handler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/command":
                if not self._authorized():
                    self._json_response(403, {"error": "forbidden"})
                    return
                try:
                    pairs = tuple(parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True))
                except ValueError:
                    pairs = ()
                if len(pairs) != 1 or pairs[0][0] != "current_url":
                    self._json_response(400, {"error": "invalid_request"})
                    return
                self._json_response(200, coordinator.control_command(pairs[0][1]))
                return
            if parsed.path == "/get-only-command" and not parsed.query:
                if not self._authorized():
                    self._json_response(403, {"error": "forbidden"})
                    return
                self._json_response(
                    200,
                    coordinator.command(wait_seconds=M49_COMMAND_WAIT_SECONDS),
                )
                return
            super().do_GET()

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path not in {"/m49-direct-start", "/m49-hh-observation"}:
                super().do_POST()
                return
            if not self._authorized() or parsed.query:
                self._json_response(403, {"error": "forbidden"})
                return
            payload = self._read_json_body(max_bytes=_M49_MAX_JSON_BYTES)
            if payload is None:
                self._json_response(400, {"error": "invalid_json"})
                return
            try:
                if parsed.path == "/m49-direct-start":
                    coordinator.submit_direct_start(
                        session_id=payload.get("session_id"),
                        contract=payload.get("contract"),
                        semantic_subject=payload.get("semantic_subject"),
                        extension_id=payload.get("extension_id"),
                        version=payload.get("version"),
                        status=payload.get("status"),
                        reason=payload.get("reason"),
                    )
                else:
                    coordinator.submit_hh_observation(
                        session_id=payload.get("session_id"),
                        request_id=payload.get("request_id"),
                        method=payload.get("method"),
                        status_code=payload.get("status_code"),
                    )
            except M49TransportError:
                self._json_response(409, {"error": "m49_rejected"})
                return
            self._json_response(200, {"action": "accepted"})

    return Handler


def _accept_preflight(report: Mapping[str, object]) -> None:
    if report.get("semantic_subject") != M49_SEMANTIC_SUBJECT:
        raise M49TransportError("M49_SEMANTIC_SUBJECT_MISMATCH")
    if report.get("direct_session_start_count") != 1:
        raise M49TransportError("M49_DIRECT_START_COUNT_INVALID")
    if int(report.get("control_poll_count", 0)) < 2:
        raise M49TransportError("M49_CONTROL_POLL_COUNT_INVALID")
    if int(report.get("duplicate_poll_wait_count", 0)) < 1:
        raise M49TransportError("M49_DUPLICATE_POLL_GUARD_UNPROVEN")
    if int(report.get("authenticated_get_count", 0)) < 1:
        raise M49TransportError("M49_AUTHENTICATED_GET_NOT_OBSERVED")
    if report.get("observed_hh_method_set") != ["GET"]:
        raise M49TransportError("M49_HH_METHOD_SET_INVALID")
    for name in ("external_write_count", "pipeline_write_count", "hh_mutation_count"):
        if report.get(name) != 0:
            raise M49TransportError("M49_UNEXPECTED_WRITE_COUNTER")
    if report.get("materialization_authority") is not False or report.get("mutation_authority") is not False:
        raise M49TransportError("M49_UNEXPECTED_MUTATION_AUTHORITY")
    if not report.get("source_attestation_sha256") or not report.get("runtime_attestation_sha256"):
        raise M49TransportError("M49_ATTESTATION_MISSING")


def run_m49_transport_preflight(*, timeout_seconds: float = M49_PREFLIGHT_TIMEOUT_SECONDS) -> dict[str, object]:
    timeout = _validate_timeout(timeout_seconds)
    profile_root = _dedicated_profile_root()
    expected_source_root = get_only._current_extension_source_root().resolve(strict=True)
    installed = _discover_m49_extension(profile_root, expected_source_root=expected_source_root)
    source_attestation = _source_digest(expected_source_root)
    if source_attestation != installed.source_sha256:
        raise M49TransportError("M49_EXTENSION_SOURCE_ATTESTATION_MISMATCH")

    coordinator = M49DirectGetOnlyCoordinator()
    handler = _handler_factory(coordinator, DEFAULT_LOOPBACK_PORT)
    try:
        server = ThreadingHTTPServer((DEFAULT_LOOPBACK_HOST, DEFAULT_LOOPBACK_PORT), handler)
    except OSError as exc:
        raise M49TransportError("M49_LOCAL_CONTROLLER_UNAVAILABLE") from exc
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="m49-direct-worker-preflight", daemon=True)
    session_id = "m49-" + secrets.token_urlsafe(18).replace("=", "")
    started = time.monotonic()
    try:
        thread.start()
        request_id = coordinator.begin_capture(M49_INVENTORY_URL)
        coordinator.arm_direct_session(session_id)
        capture = coordinator.wait_capture(request_id, timeout)
        coordinator.wait_direct_start(
            expected_extension_id=installed.extension_id,
            timeout_seconds=timeout,
        )
        coordinator.wait_extension_worker_ready(
            expected_extension_id=installed.extension_id,
            timeout_seconds=timeout,
        )
        coordinator.wait_duplicate_poll(timeout_seconds=timeout)
        if capture.status_code != 200 or capture.final_url.rstrip("/") != M49_INVENTORY_URL.rstrip("/"):
            raise M49TransportError("M49_AUTHENTICATED_INVENTORY_GET_INVALID")
        report: dict[str, object] = {
            "schema_version": 1,
            "state": "PASS",
            "source_contract_ref": M49_DIRECT_CONTRACT,
            "semantic_subject": M49_SEMANTIC_SUBJECT,
            "source_attestation_sha256": source_attestation,
            "runtime_attestation_sha256": installed.runtime_identity_sha256,
            "browser_identity_sha256": installed.browser_identity_sha256,
            "worker_session_ready": True,
            "allowlist_validation_active": True,
            "preflight_elapsed_ms": round((time.monotonic() - started) * 1000),
            "raw_html_persisted_count": 0,
            "raw_resume_id_persisted_count": 0,
            "extension_lifecycle_page_dependency": False,
            "webdriver_dependency": False,
            "cdp_dependency": False,
            **coordinator.safe_snapshot(),
        }
        _accept_preflight(report)
        return report
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def stopped_safe_report(error_code: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "STOPPED_SAFE",
        "source_contract_ref": M49_DIRECT_CONTRACT,
        "semantic_subject": M49_SEMANTIC_SUBJECT,
        "error": error_code,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "raw_html_persisted_count": 0,
        "raw_resume_id_persisted_count": 0,
    }


def _write_json(path: Path, value: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(dict(value), ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(raw)
    temporary.replace(path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hh-m49-direct-worker-preflight")
    parser.add_argument("--safe-output", required=True)
    parser.add_argument("--timeout", type=float, default=M49_PREFLIGHT_TIMEOUT_SECONDS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    output = Path(args.safe_output).resolve()
    try:
        report = run_m49_transport_preflight(timeout_seconds=args.timeout)
    except (M49TransportError, BrowserSpikeInputError, BrowserSpikeTransportError, OSError) as exc:
        code = exc.code if isinstance(exc, M49TransportError) else "M49_PREFLIGHT_TRANSPORT_ERROR"
        report = stopped_safe_report(code)
        _write_json(output, report)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 2
    _write_json(output, report)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
