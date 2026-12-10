"""Trusted, source-bound VPS composition for Action 2 PREPARE_ONLY."""
from __future__ import annotations

import os
import subprocess
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse


from hh_retrieval import vps_extension_launcher as vps
from hh_retrieval.browser_exact_transport import BrowserNativeExactFetcher
from hh_retrieval.browser_extension_get_only import BrowserNativeExtensionGetOnlyFetcher, _discover_m23_extension
from hh_retrieval.phase10 import ExactVacancyRequest

from .hh_resume_fork_surface_probe import Buttons
from .hh_curl_inventory_probe import (
    INVENTORY_PATH, _extract_initial_state, _require_authenticated_page,
)
from .browser_native_resume_observation import _require_exact_capture
from html.parser import HTMLParser
from .hh_strict_resume import full_visible_resume_from_hh_applicant_resume

from .hh_application_surface import (
    APPLICATION_EXTENSION_VERSION,
    APPLICATION_LOOPBACK_PORT,

    APPLICATION_WAKE_PAGE,
    BrowserNativeApplicationSurface,
    HHApplicationSurfaceError,
    _application_source_digest,
    _extension_source_root,
)

from .semantic_native_host import RuntimeDependencies
if TYPE_CHECKING:
    from .semantic_p7_linux_consent import LinuxSendConsent


class VpsPrepareRuntimeRefused(RuntimeError):
    pass


class _VisibleCaptureText(HTMLParser):
    """Collect rendered-like text while ignoring script/style/template payloads."""
    _HIDDEN = {"script", "style", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden_depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag.casefold() in self._HIDDEN:
            self.hidden_depth += 1

    def handle_endtag(self, tag):
        if tag.casefold() in self._HIDDEN and self.hidden_depth:
            self.hidden_depth -= 1

    def handle_data(self, data):
        if not self.hidden_depth:
            self.parts.append(data)


def _validated_capture_html(capture, *, expected_path: str) -> str:
    html = _require_exact_capture(capture, expected_path=expected_path)
    if urlparse(capture.final_url).port not in (None, 443):
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_SOURCE_PORT_INVALID")
    visible = _VisibleCaptureText()
    visible.feed(html)
    visible.close()
    visible_text = " ".join(visible.parts).casefold()
    if any(marker in visible_text for marker in (
        "подтвердите, что вы не робот", "captcha", "войдите в аккаунт", "авторизуйтесь",
        "sign in", "log in", "вход в hh.ru",
    )):
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_SOURCE_AUTH_OR_CHALLENGE")
    inventory = expected_path == "/applicant/profile/me"
    _require_authenticated_page(
        capture.status_code, path=INVENTORY_PATH if inventory else expected_path,
        body=html, require_inventory_marker=inventory,
    )
    return html


def _scan_exact(scope: list[tuple[str, str]], maximum: int) -> dict:
    if not 1 <= maximum <= 13 or len(scope) > maximum:
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_SCAN_SCOPE_INVALID")
    env = os.environ
    vps._validate_vps_context(env)
    installed = _discover_m23_extension(vps.PROFILE, expected_source_root=vps.EXTENSION_ROOT)
    if (installed.extension_id != vps.EXTENSION_ID
            or _application_source_digest(installed.root) != _application_source_digest(_extension_source_root())):
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_EXTENSION_SOURCE_DRIFT")
    rows = []
    for opp, vacancy in scope:
        try:
            outcome = BrowserNativeExactFetcher().fetch(ExactVacancyRequest(vacancy, f"https://hh.ru/vacancy/{vacancy}"))
        except Exception:
            rows.append({"opportunity_id": opp, "vacancy_id": vacancy,
                         "failure": "EXACT_TRANSPORT_UNCERTAIN"})
            break
        terminal, evidence = getattr(outcome, "terminal_observation", None), getattr(outcome, "evidence", None)
        failure = getattr(getattr(outcome, "failure", None), "value", None)
        rows.append({"opportunity_id": opp, "vacancy_id": vacancy,
            "failure": failure,
            "terminal_status": getattr(getattr(terminal, "vacancy_status", None), "value", None),
            "terminal_reason": getattr(terminal, "reason_code", None),
            "title": getattr(evidence, "title", None), "company": getattr(evidence, "company_name", None),
            "description": getattr(evidence, "description", None), "area": getattr(evidence, "area", None),
            "work_format": getattr(evidence, "work_format", None),
            "evidence_digest": getattr(evidence, "evidence_digest", None),
            "observed_at": getattr(getattr(evidence, "retrieved_at", None), "isoformat", lambda: None)(),
            "evidence_status": getattr(getattr(evidence, "vacancy_status", None), "value", None)})
        if failure is not None or rows[-1]["evidence_status"] != "LIVE":
            break
    stopped = any(r.get("failure") or r.get("evidence_status") != "LIVE" for r in rows)
    return {"stop_reason": "SYSTEMIC_HH_SOURCE_UNCERTAIN" if stopped else None, "rows": rows}


def _read_full_visible_vps(fingerprint: str):
    if (not isinstance(fingerprint, str) or len(fingerprint) != 71
            or not fingerprint.startswith("sha256:")
            or any(ch not in "0123456789abcdef" for ch in fingerprint[7:])):
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_RESUME_FINGERPRINT_INVALID")
    vps._validate_vps_context(os.environ)
    installed = _discover_m23_extension(vps.PROFILE, expected_source_root=vps.EXTENSION_ROOT)
    if (installed.extension_id != vps.EXTENSION_ID or installed.version != APPLICATION_EXTENSION_VERSION
            or _application_source_digest(installed.root) != _application_source_digest(_extension_source_root())):
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_EXTENSION_SOURCE_DRIFT")
    with BrowserNativeExtensionGetOnlyFetcher(timeout_seconds=45) as fetcher:
        vps.launch_vps_extension_wake(authorized=True)
        fetcher.wait_extension_ready(extension_id=installed.extension_id, timeout_seconds=15)
        fetcher.wait_extension_worker_ready(extension_id=installed.extension_id, timeout_seconds=15)
        profile = fetcher.capture("https://hh.ru/applicant/profile/me")
        try:
            profile_html = _validated_capture_html(profile, expected_path="/applicant/profile/me")
        except Exception as exc:
            raise VpsPrepareRuntimeRefused("VPS_PREPARE_PROFILE_READ_UNCERTAIN") from exc
        buttons = Buttons()
        buttons.feed(profile_html)
        candidates = [rid for rid in buttons.card_ids if "sha256:" + hashlib.sha256(rid.encode()).hexdigest() == fingerprint]
        if len(candidates) != 1:
            raise VpsPrepareRuntimeRefused("VPS_PREPARE_RESUME_IDENTITY_UNCERTAIN")
        capture = fetcher.capture("https://hh.ru/resume/" + candidates[0])
    try:
        capture_html = _validated_capture_html(capture, expected_path="/resume/" + candidates[0])
    except Exception as exc:
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_RESUME_READ_UNCERTAIN") from exc

    initial = _extract_initial_state(capture_html)
    try:
        state = json.loads(initial) if initial else {}
        applicant_resume = state.get("applicantResume")
        if not isinstance(applicant_resume, dict):
            raise ValueError
        observed = full_visible_resume_from_hh_applicant_resume(applicant_resume, hh_state=state)
    except Exception as exc:
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_RESUME_PARSE_UNCERTAIN") from exc
    return observed, {}


class VpsApplicationLauncher:
    def __init__(self) -> None:
        self.source_root = _extension_source_root().resolve(strict=True)

    def __call__(self) -> str:
        env = os.environ
        vps._validate_vps_context(env)
        installed = _discover_m23_extension(vps.PROFILE, expected_source_root=vps.EXTENSION_ROOT)
        if (installed.extension_id != vps.EXTENSION_ID
                or installed.version != APPLICATION_EXTENSION_VERSION
                or _application_source_digest(installed.root) != _application_source_digest(self.source_root)):
            raise HHApplicationSurfaceError("APP_EXTENSION_SOURCE_NOT_CURRENT")
        command = [str(vps.CHROME), f"--user-data-dir={vps.PROFILE}", "--no-first-run",
                   "--no-default-browser-check",
                   f"chrome-extension://{installed.extension_id}/{APPLICATION_WAKE_PAGE}"]
        vps._validate_vps_context(env)
        subprocess.Popen(command, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True, env=vps._headed_child_environment())
        return installed.extension_id


@contextmanager
def _verified_context():
    # No Windows extension replacement is used by this trusted Linux composition.
    vps._validate_vps_context(os.environ)
    installed = _discover_m23_extension(vps.PROFILE, expected_source_root=vps.EXTENSION_ROOT)
    if _application_source_digest(installed.root) != _application_source_digest(_extension_source_root()):
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_EXTENSION_SOURCE_DRIFT")
    yield


def build_vps_prepare_runtime() -> RuntimeDependencies:
    """Construct opt-in source/profile-verified dependencies for native PREPARE."""
    vps._validate_vps_context(os.environ)
    if APPLICATION_LOOPBACK_PORT != 9234:
        raise VpsPrepareRuntimeRefused("VPS_PREPARE_LOOPBACK_PORT_INVALID")
    launcher = VpsApplicationLauncher()
    class PrepareSurface(BrowserNativeApplicationSurface):
        def __init__(self, **kwargs):
            super().__init__(**kwargs, allowed_actions=frozenset({"prepare_vacancy_popup"}),
                             runtime_launcher=launcher)
    def read_full_visible(fingerprint: str):
        return _read_full_visible_vps(fingerprint)
    return RuntimeDependencies(_scan_exact, PrepareSurface, read_full_visible, _verified_context)


def run_vps_authorized_submit(
    *, packet: dict[str, object], state_root: Path,
    consent: LinuxSendConsent, signing_key: bytes,
    replay_store_path: Path, invalidation_store_path: Path,
) -> dict[str, object]:
    """Trusted Linux host only; consume exact consent before connected I/O.

    P7 retains one-shot dispatch, HEADHUNTER log/v2 snapshot and U/V read-back.
    Failure consumes consent and never retries ambiguous dispatch.
    """
    from .semantic_authorized_submit import AuthorizedSubmitCoordinator, P7Stop
    from .semantic_p7_connected_backend import ConnectedP7Backend
    from .semantic_p7_linux_consent import linux_send_authority
    from .semantic_p7_native_hh import NativeP7HH
    from .semantic_p7_local_receipt_bound_port import P7LocalReceiptBoundPort
    from .vps_sheets_oauth_port import vps_sheets_oauth_port

    with linux_send_authority(
        consent, signing_key=signing_key, replay_store_path=replay_store_path,
        invalidation_store_path=invalidation_store_path,
    ) as (authority, decision):
        requested = tuple(t.opportunity_id for t in authority.targets)
        if not isinstance(packet.get("items"), dict) or set(packet["items"]) != set(requested):
            raise P7Stop("P7_PACKET_NOT_EXACT_APPROVED_ALLOWLIST")
        runtime = build_vps_prepare_runtime()
        launcher = VpsApplicationLauncher()

        def submit_surface(**kwargs):
            return BrowserNativeApplicationSurface(
                **kwargs, runtime_launcher=launcher,
                allowed_actions=frozenset({"bind_popup_target", "submit_popup_once"}),
            )

        # Reuse OAuth session with the existing native-receipt-bound P7 writer;
        # the intake-only port deliberately forbids ApplicationLog append.
        port = P7LocalReceiptBoundPort(vps_sheets_oauth_port().session)
        with NativeP7HH(
            vps.EXTENSION_ROOT, state_root, surface_factory=submit_surface,
            extension_context=_verified_context,
        ) as native:
            backend = ConnectedP7Backend(packet, port, native, state_root, runtime=runtime)
            return AuthorizedSubmitCoordinator(
                invalidation_store_path=invalidation_store_path,
            ).submit_authorized(
                requested, authority=authority, trusted_user_decision=decision, backend=backend,
            )
