from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from hh_retrieval.browser_extension_get_only import (
    _discover_m23_extension,
    _restart_dedicated_chrome_headless,
)
from hh_retrieval.browser_search_transport import _DEFAULT_PROFILE_PARTS, _find_chrome_executable
from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError, BrowserSpikeTransportError
from hh_retrieval.runtime_paths import extension_version

from .runtime_paths import default_state_root
from .hh_strict_resume import CANONICAL_BASE_TECHNICAL_TITLE
from hh_retrieval.phase15_extension_spike import (
    DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    DEFAULT_LOOPBACK_HOST,
    DEFAULT_LOOPBACK_PORT,
    _CONTRACT_HEADER,
    _CONTRACT_VALUE,
    _validate_timeout,
)

APPLICATION_SURFACE_CONTRACT = "hh-application-surface-v2"
APPLICATION_EXTENSION_VERSION = extension_version()
APPLICATION_WAKE_PAGE = "application_wake.html"
APPLICATION_LOOPBACK_PORT = DEFAULT_LOOPBACK_PORT + 1
RESUME_CREATE_URL = (
    "https://hh.ru/applicant/resumes/new"
    "?hhtmFrom=resume_profile_front&hhtmFromLabel=create_resume_header"
)
APPLICATION_SOURCE_FILES = (
    "manifest.json",
    "m23_reload.html",
    "m23_reload.js",
    "application_wake.html",
    "application_wake.js",
    "application_content.js",
    "issue130_content.js",
    "application_state_bridge.js",
)
MAX_JSON_BYTES = 256 * 1024
COMMAND_WAIT_SECONDS = 15.0
_RESUME_ID = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_VACANCY_ID = re.compile(r"^[1-9][0-9]{5,15}$")
_ERROR_CODE = re.compile(r"^(?:APP|ITEM)_[A-Z0-9_:.-]{1,120}$")
_FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")
_SUBMISSION_ID = re.compile(r"^SUB-\d{4,}$")
_PAGE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_SNAPSHOT_REFERENCE = re.compile(
    r"^resume-snapshot:v2:[A-Za-z0-9][A-Za-z0-9._-]*:"
    r"RSNAP2-[0-9a-f]{64}:sha256:[0-9a-f]{64}$"
)
LEGACY_SENT_NONCANONICAL_FINGERPRINT = (
    "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62"
)
FORBIDDEN_E2E_FINGERPRINT = (
    "sha256:c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34"
)


class HHApplicationSurfaceError(RuntimeError):
    """The bounded user-local HH application surface stopped safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _fingerprint(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _cover_fingerprint(value: str) -> str:
    return _fingerprint(value)


@dataclass(frozen=True, slots=True)
class ApplicationInspectResult:
    request_id: int
    state: str
    vacancy_id: str
    candidate_resume_ids: tuple[str, ...]
    selected_resume_ids: tuple[str, ...]
    candidate_resume_labels: tuple[str, ...]
    cover_control_count: int
    submit_control_count: int
    qa_tokens: tuple[str, ...]
    visibility_warning_text: str | None
    already_applied: bool | None
    response_impossible: bool | None
    response_allowed: bool | None
    response_letter_required: bool | None
    vacancy_title: str | None
    server_resume_ids: tuple[str, ...]
    hidden_server_resume_ids: tuple[str, ...]
    unfinished_resume_count: int
    resume_inconsistency_count: int | None
    chooser_observation_state: str = "UNVERIFIED_LEGACY"
    used_server_resume_ids: tuple[str, ...] = ()

    @property
    def pre_submit_blocker(self) -> str | None:
        if self.already_applied is True:
            return "APP_ALREADY_APPLIED"
        if self.already_applied is None:
            return "APP_ALREADY_APPLIED_UNPROVEN"
        if self.response_allowed is not True:
            return (
                "APP_RESPONSE_NOT_ALLOWED"
                if self.response_allowed is False
                else "APP_RESPONSE_ALLOWED_UNPROVEN"
            )
        if self.response_impossible is True:
            if self.server_resume_ids and set(self.hidden_server_resume_ids) == set(
                self.server_resume_ids
            ):
                return "APP_RESPONSE_IMPOSSIBLE_ALL_COMPLETE_RESUMES_HIDDEN"
            return "APP_RESPONSE_IMPOSSIBLE"
        if self.response_impossible is None:
            return "APP_RESPONSE_IMPOSSIBLE_UNPROVEN"
        if self.resume_inconsistency_count is None:
            return "APP_RESUME_INCONSISTENCIES_UNPROVEN"
        if self.resume_inconsistency_count != 0:
            return "APP_RESUME_INCONSISTENCIES_PRESENT"
        if not self.server_resume_ids:
            return "APP_COMPLETE_RESUME_MISSING"
        if len(self.selected_resume_ids) != 1:
            return "APP_FORM_SELECTION_UNPROVEN"
        return None

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "vacancy_id": self.vacancy_id,
            "candidate_resume_count": len(self.candidate_resume_ids),
            "chooser_observation_state": self.chooser_observation_state,
            "candidate_resume_refs": [_fingerprint(value) for value in self.candidate_resume_ids],
            "selected_resume_count": len(self.selected_resume_ids),
            "selected_resume_refs": [_fingerprint(value) for value in self.selected_resume_ids],
            "cover_control_count": self.cover_control_count,
            "submit_control_count": self.submit_control_count,
            "qa_tokens": list(self.qa_tokens),
            "visibility_warning_text": self.visibility_warning_text,
            "already_applied": self.already_applied,
            "response_impossible": self.response_impossible,
            "response_allowed": self.response_allowed,
            "response_letter_required": self.response_letter_required,
            "vacancy_title": self.vacancy_title,
            "server_resume_count": len(self.server_resume_ids),
            "server_resume_refs": [_fingerprint(value) for value in self.server_resume_ids],
            "hidden_server_resume_count": len(self.hidden_server_resume_ids),
            "hidden_server_resume_refs": [
                _fingerprint(value) for value in self.hidden_server_resume_ids
            ],
            "unfinished_resume_count": self.unfinished_resume_count,
            "resume_inconsistency_count": self.resume_inconsistency_count,
            "pre_submit_blocker": self.pre_submit_blocker,
        }


@dataclass(frozen=True, slots=True)
class PopupPreparationResult:
    vacancy_id: str
    target_fingerprint: str
    cover_sha256: str
    selected_state_ref: str
    resume_option_count: int
    selected_resume_id: str

    def safe_summary(self) -> dict[str, object]:
        return {"state": "POPUP_PREPARED_EXACT", "vacancy_id": self.vacancy_id,
                "target_fingerprint": self.target_fingerprint, "cover_sha256": self.cover_sha256,
                "selected_state_ref": self.selected_state_ref,
                "resume_option_count": self.resume_option_count,
                "exact_resume_id_verified": True, "cover_bound_exact": True,
                "application_submits": 0}


@dataclass(frozen=True, slots=True)
class PopupBindingResult:
    """Same-tab exact HH vacancy-popup binding, persisted until the one-shot dispatch."""

    request_id: int
    state: str
    vacancy_id: str
    target_fingerprint: str
    submission_id: str
    page_token: str
    bound_resume_id: str
    cover_state: str
    cover_sha256: str
    cover_required: bool
    submit_control_count: int
    selected_state_ref: str


@dataclass(frozen=True, slots=True)
class VacancyPopupInspectResult:
    """Observed ordinary vacancy-page modal, not exact HH resume binding."""

    request_id: int
    vacancy_id: str
    resume_option_count: int
    selected_radio_count: int
    resume_labels: tuple[str, ...]
    state: str = "VACANCY_POPUP_CHOOSER_OBSERVED"
    observation_scope: str = "POPUP_DIALOG"
    dom_diagnostic: dict[str, object] | None = None
    identity_probe: dict[str, int] | None = None
    inconsistency_shape: dict[str, object] | None = None
    cover_probe: dict[str, object] | None = None

    def safe_summary(self) -> dict[str, object]:
        summary = {
            "state": self.state, "vacancy_id": self.vacancy_id,
            "resume_option_count": self.resume_option_count,
            "selected_radio_count": self.selected_radio_count,
            "observation_scope": self.observation_scope,
            "resume_labels": list(self.resume_labels),
            "exact_resume_id_verified": False, "application_submits": 0,
        }
        if self.dom_diagnostic is not None:
            summary["dom_diagnostic"] = self.dom_diagnostic
        if self.identity_probe is not None:
            summary["identity_probe"] = self.identity_probe
        if self.inconsistency_shape is not None:
            summary["inconsistency_shape"] = self.inconsistency_shape
        if self.cover_probe is not None:
            summary["cover_probe"] = self.cover_probe
        return summary


@dataclass(frozen=True, slots=True)
class ResumeCreateInspectResult:
    request_id: int
    state: str
    route: str
    navigation_query_mode: str
    navigation_query_keys: tuple[str, ...]
    form_count: int
    forms: tuple[tuple[str, str], ...]
    control_names: tuple[str, ...]
    qa_tokens: tuple[str, ...]
    all_qa_tokens: tuple[str, ...]
    headings: tuple[str, ...]
    interactive_controls: tuple[dict[str, object], ...]
    validation_messages: tuple[str, ...] = ()

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "route": self.route,
            "navigation_query_mode": self.navigation_query_mode,
            "navigation_query_keys": list(self.navigation_query_keys),
            "form_count": self.form_count,
            "forms": [{"method": method, "action": action} for method, action in self.forms],
            "control_name_count": len(self.control_names),
            "control_names": list(self.control_names),
            "relevant_data_qa_count": len(self.qa_tokens),
            "relevant_data_qa_tokens": list(self.qa_tokens),
            "all_data_qa_count": len(self.all_qa_tokens),
            "all_data_qa_tokens": list(self.all_qa_tokens),
            "validation_messages": list(self.validation_messages),
            "heading_count": len(self.headings),
            "headings": list(self.headings),
            "interactive_control_count": len(self.interactive_controls),
            "interactive_controls": [dict(item) for item in self.interactive_controls],
        }


@dataclass(frozen=True, slots=True)
class ResumeCreateRoleChooserResult:
    request_id: int
    state: str
    route: str
    navigation_query_keys: tuple[str, ...]
    headings: tuple[str, ...]
    qa_tokens: tuple[str, ...]
    interactive_controls: tuple[dict[str, object], ...]
    non_get_requests: tuple[dict[str, object], ...]

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "route": self.route,
            "navigation_query_keys": list(self.navigation_query_keys),
            "heading_count": len(self.headings),
            "headings": list(self.headings),
            "all_data_qa_count": len(self.qa_tokens),
            "all_data_qa_tokens": list(self.qa_tokens),
            "interactive_control_count": len(self.interactive_controls),
            "interactive_controls": [dict(item) for item in self.interactive_controls],
            "non_get_request_count": len(self.non_get_requests),
            "non_get_requests": [dict(item) for item in self.non_get_requests],
        }


@dataclass(frozen=True, slots=True)
class ResumeCreateRoleSelectionMatchResult:
    request_id: int
    state: str
    route: str
    query: str
    exact_label_count: int
    exact_match_count: int
    all_qa_tokens: tuple[str, ...]
    interactive_controls: tuple[dict[str, object], ...]
    candidate_radio_data_qa: tuple[str, ...]
    network_observation_mode: str
    open_non_get_requests: tuple[dict[str, object], ...]
    query_non_get_requests: tuple[dict[str, object], ...]
    selection_non_get_requests: tuple[dict[str, object], ...]

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "route": self.route,
            "query": self.query,
            "exact_label_count": self.exact_label_count,
            "exact_match_count": self.exact_match_count,
            "all_data_qa_count": len(self.all_qa_tokens),
            "all_data_qa_tokens": list(self.all_qa_tokens),
            "interactive_control_count": len(self.interactive_controls),
            "interactive_controls": [dict(item) for item in self.interactive_controls],
            "candidate_radio_data_qa": list(self.candidate_radio_data_qa),
            "network_observation_mode": self.network_observation_mode,
            "open_non_get_requests": [dict(item) for item in self.open_non_get_requests],
            "query_non_get_requests": [dict(item) for item in self.query_non_get_requests],
            "selection_non_get_requests": [dict(item) for item in self.selection_non_get_requests],
        }


@dataclass(frozen=True, slots=True)
class ResumeCreateRoleSelectionPreviewResult:
    request_id: int
    state: str
    route: str
    query: str
    exact_label_count: int
    exact_match_count: int
    selected_text: str
    selected_radio_data_qa: str | None
    selected_radio_checked: bool
    next_screen_present: bool
    next_screen_disabled: bool
    next_control_tag: str | None
    next_control_type: str | None
    next_control_text: str | None
    next_control_form_present: bool
    next_control_form_method: str | None
    next_control_form_action_path: str | None
    next_control_form_data_qa: str | None
    open_non_get_requests: tuple[dict[str, object], ...]
    query_non_get_requests: tuple[dict[str, object], ...]
    selection_non_get_requests: tuple[dict[str, object], ...]
    network_observation_mode: str

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "route": self.route,
            "query": self.query,
            "exact_label_count": self.exact_label_count,
            "exact_match_count": self.exact_match_count,
            "selected_text": self.selected_text,
            "selected_radio_data_qa": self.selected_radio_data_qa,
            "selected_radio_checked": self.selected_radio_checked,
            "next_screen_present": self.next_screen_present,
            "next_screen_disabled": self.next_screen_disabled,
            "next_control_tag": self.next_control_tag,
            "next_control_type": self.next_control_type,
            "next_control_text": self.next_control_text,
            "next_control_form_present": self.next_control_form_present,
            "next_control_form_method": self.next_control_form_method,
            "next_control_form_action_path": self.next_control_form_action_path,
            "next_control_form_data_qa": self.next_control_form_data_qa,
            "open_non_get_requests": [dict(item) for item in self.open_non_get_requests],
            "query_non_get_requests": [dict(item) for item in self.query_non_get_requests],
            "selection_non_get_requests": [dict(item) for item in self.selection_non_get_requests],
            "network_observation_mode": self.network_observation_mode,
        }


@dataclass(frozen=True, slots=True)
class ResumeCreateRoleCommitResult:
    request_id: int
    state: str
    query: str
    selected_text: str
    selected_radio_data_qa: str | None
    previous_route: str
    next_route: str
    next_navigation_query_keys: tuple[str, ...]
    next_headings: tuple[str, ...]
    next_all_qa_tokens: tuple[str, ...]
    next_interactive_controls: tuple[dict[str, object], ...]
    open_non_get_requests: tuple[dict[str, object], ...]
    query_non_get_requests: tuple[dict[str, object], ...]
    selection_non_get_requests: tuple[dict[str, object], ...]
    commit_non_get_requests: tuple[dict[str, object], ...]

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "query": self.query,
            "selected_text": self.selected_text,
            "selected_radio_data_qa": self.selected_radio_data_qa,
            "previous_route": self.previous_route,
            "next_route": self.next_route,
            "next_navigation_query_keys": list(self.next_navigation_query_keys),
            "next_heading_count": len(self.next_headings),
            "next_headings": list(self.next_headings),
            "next_all_data_qa_count": len(self.next_all_qa_tokens),
            "next_all_data_qa_tokens": list(self.next_all_qa_tokens),
            "next_interactive_control_count": len(self.next_interactive_controls),
            "next_interactive_controls": [dict(item) for item in self.next_interactive_controls],
            "open_non_get_requests": [dict(item) for item in self.open_non_get_requests],
            "query_non_get_requests": [dict(item) for item in self.query_non_get_requests],
            "selection_non_get_requests": [dict(item) for item in self.selection_non_get_requests],
            "commit_non_get_requests": [dict(item) for item in self.commit_non_get_requests],
        }


@dataclass(frozen=True, slots=True)
class ResumeCreateRoleCommitNoAdvanceResult:
    request_id: int
    state: str
    query: str
    selected_text: str
    selected_radio_data_qa: str | None
    previous_route: str
    advance_error_code: str
    event_trace: tuple[dict[str, object], ...]
    trace_role_checked: bool | None
    trace_next_disabled: bool | None
    category_probe_state: str | None
    category_query_results: tuple[dict[str, object], ...]
    current_route: str | None
    current_all_qa_tokens: tuple[str, ...]
    current_interactive_controls: tuple[dict[str, object], ...]
    open_non_get_requests: tuple[dict[str, object], ...]
    query_non_get_requests: tuple[dict[str, object], ...]
    selection_non_get_requests: tuple[dict[str, object], ...]
    commit_non_get_requests: tuple[dict[str, object], ...]

    current_headings: tuple[str, ...] = ()
    current_network_diagnostic: tuple[str, ...] = ()

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "query": self.query,
            "selected_text": self.selected_text,
            "selected_radio_data_qa": self.selected_radio_data_qa,
            "previous_route": self.previous_route,
            "advance_error_code": self.advance_error_code,
            "event_trace": [dict(item) for item in self.event_trace],
            "trace_role_checked": self.trace_role_checked,
            "trace_next_disabled": self.trace_next_disabled,
            "category_probe_state": self.category_probe_state,
            "category_query_results": [dict(item) for item in self.category_query_results],
            "current_route": self.current_route,
            "current_headings": list(self.current_headings),
            "current_network_diagnostic": list(self.current_network_diagnostic),
            "current_all_data_qa_tokens": list(self.current_all_qa_tokens),
            "current_interactive_controls": [
                dict(item) for item in self.current_interactive_controls
            ],
            "open_non_get_requests": [dict(item) for item in self.open_non_get_requests],
            "query_non_get_requests": [dict(item) for item in self.query_non_get_requests],
            "selection_non_get_requests": [dict(item) for item in self.selection_non_get_requests],
            "commit_non_get_requests": [dict(item) for item in self.commit_non_get_requests],
        }


@dataclass(frozen=True, slots=True)
class Issue130CopyObservation:
    current_route: str
    new_fingerprint: str | None
    all_data_qa_tokens: tuple[str, ...]
    interactive_controls: tuple[dict[str, object], ...]

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": "COPY_ACTION_DISPATCHED",
            "current_route": self.current_route,
            "new_fingerprint": self.new_fingerprint,
            "all_data_qa_tokens": list(self.all_data_qa_tokens),
            "interactive_controls": list(self.interactive_controls),
        }


@dataclass(frozen=True, slots=True)
class ResumeCreateRoleQueriesResult:
    request_id: int
    state: str
    route: str
    query_results: tuple[dict[str, object], ...]
    non_get_requests: tuple[dict[str, object], ...]

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "route": self.route,
            "query_count": len(self.query_results),
            "query_results": [dict(item) for item in self.query_results],
            "non_get_request_count": len(self.non_get_requests),
            "non_get_requests": [dict(item) for item in self.non_get_requests],
        }


@dataclass(frozen=True, slots=True)
class ResumeCreateNavigationResult:
    request_id: int
    state: str
    route: str
    navigation_query_keys: tuple[str, ...]

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "route": self.route,
            "navigation_query_keys": list(self.navigation_query_keys),
        }


@dataclass(frozen=True, slots=True)
class TargetBindingResult:
    request_id: int
    state: str
    vacancy_id: str
    target_fingerprint: str
    submission_id: str
    page_token: str
    bound_resume_id: str
    binding_representation: str
    target_material: bytes
    source_revision_id: str | None
    cover_state: str
    cover_sha256: str | None
    cover_required: bool
    submit_control_count: int
    server_state_identity: str

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "vacancy_id": self.vacancy_id,
            "target_fingerprint": self.target_fingerprint,
            "submission_id": self.submission_id,
            "binding_representation": self.binding_representation,
            "target_material_sha256": "sha256:" + hashlib.sha256(self.target_material).hexdigest(),
            "source_revision_present": self.source_revision_id is not None,
            "cover_state": self.cover_state,
            "cover_sha256": self.cover_sha256,
            "cover_required": self.cover_required,
            "submit_control_count": self.submit_control_count,
            "server_state_identity": self.server_state_identity,
        }


@dataclass(frozen=True, slots=True)
class SubmissionReconciliationResult:
    request_id: int
    state: str
    vacancy_id: str
    target_fingerprint: str
    submission_id: str
    dispatch_attempted: bool
    already_applied: bool | None
    target_used: bool | None

    def safe_summary(self) -> dict[str, object]:
        return {
            "state": self.state,
            "vacancy_id": self.vacancy_id,
            "target_fingerprint": self.target_fingerprint,
            "submission_id": self.submission_id,
            "dispatch_attempted": self.dispatch_attempted,
            "already_applied": self.already_applied,
            "target_used": self.target_used,
        }


@dataclass(frozen=True, slots=True)
class _ActiveCommand:
    request_id: int
    action: str
    url: str
    vacancy_id: str | None
    target_fingerprint: str | None
    submission_id: str | None
    raw_resume_id: str | None
    page_token: str | None
    cover_text: str | None
    cover_required: bool
    snapshot_reference: str | None
    role_queries: tuple[str, ...] | None
    dispatched: bool


def _validate_application_target(url: str, *, vacancy_id: str) -> None:
    if _VACANCY_ID.fullmatch(vacancy_id) is None:
        raise HHApplicationSurfaceError("APP_VACANCY_ID_INVALID")
    parsed = urlparse(url)
    if (
        parsed.scheme.casefold() != "https"
        or (parsed.hostname or "").casefold() != "hh.ru"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 443}
        or parsed.fragment
        or parsed.path.rstrip("/") != "/applicant/vacancy_response"
    ):
        raise HHApplicationSurfaceError("APP_TARGET_OUTSIDE_BOUNDARY")
    values = parse_qs(parsed.query, keep_blank_values=True)
    if values.get("vacancyId", []) != [vacancy_id]:
        raise HHApplicationSurfaceError("APP_TARGET_VACANCY_MISMATCH")


def _validate_popup_target(url: str, *, vacancy_id: str) -> None:
    parsed = urlparse(url)
    if (
        not isinstance(vacancy_id, str)
        or not _VACANCY_ID.fullmatch(vacancy_id)
        or parsed.scheme != "https"
        or parsed.hostname != "hh.ru"
        or parsed.path != f"/vacancy/{vacancy_id}"
        or parsed.query or parsed.fragment
        or parsed.username is not None or parsed.password is not None
        or parsed.port not in {None, 443}
    ):
        raise HHApplicationSurfaceError("APP_POPUP_TARGET_OUTSIDE_BOUNDARY")


def _validate_resume_create_target(url: str, *, allow_canonical_draft: bool = False) -> None:
    parsed = urlparse(url)
    values = parse_qs(parsed.query, keep_blank_values=True)
    draft_ids = values.get("resume", [])
    if (
        allow_canonical_draft
        and parsed.scheme == "https"
        and parsed.hostname == "hh.ru"
        and parsed.path == "/profile/resume"
        and not parsed.fragment
        and parsed.username is None
        and parsed.password is None
        and parsed.port in {None, 443}
        and set(values) == {"resume"}
        and len(draft_ids) == 1
        and "sha256:" + hashlib.sha256(draft_ids[0].encode()).hexdigest()
        == "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b"
    ):
        return
    if (
        parsed.scheme.casefold() != "https"
        or (parsed.hostname or "").casefold() != "hh.ru"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 443}
        or parsed.fragment
        or parsed.path.rstrip("/") != "/applicant/resumes/new"
    ):
        raise HHApplicationSurfaceError("APP_RESUME_CREATE_TARGET_OUTSIDE_BOUNDARY")
    values = parse_qs(parsed.query, keep_blank_values=True)
    if values != {
        "hhtmFrom": ["resume_profile_front"],
        "hhtmFromLabel": ["create_resume_header"],
    }:
        raise HHApplicationSurfaceError("APP_RESUME_CREATE_TARGET_OUTSIDE_BOUNDARY")


def _validate_fingerprint(
    value: str,
    *,
    accepted_target_fingerprint: str | None = None,
) -> None:
    if not isinstance(value, str) or _FINGERPRINT.fullmatch(value) is None:
        raise HHApplicationSurfaceError("APP_TARGET_FINGERPRINT_INVALID")
    if value == FORBIDDEN_E2E_FINGERPRINT:
        raise HHApplicationSurfaceError("APP_FORBIDDEN_RESUME_TARGET")
    if value == LEGACY_SENT_NONCANONICAL_FINGERPRINT:
        raise HHApplicationSurfaceError("APP_LEGACY_SENT_RESUME_BLOCKED")
    accepted = accepted_target_fingerprint
    if accepted is None:
        raise HHApplicationSurfaceError("APP_VERIFIED_FORK_TARGET_REQUIRED")
    if (
        not isinstance(accepted, str)
        or _FINGERPRINT.fullmatch(accepted) is None
        or accepted
        in {
            FORBIDDEN_E2E_FINGERPRINT,
            LEGACY_SENT_NONCANONICAL_FINGERPRINT,
        }
    ):
        raise HHApplicationSurfaceError("APP_ACCEPTED_TARGET_FINGERPRINT_INVALID")
    if value != accepted:
        raise HHApplicationSurfaceError("APP_TARGET_NOT_ACCEPTED")


def _validate_submission_id(value: str) -> None:
    if not isinstance(value, str) or _SUBMISSION_ID.fullmatch(value) is None:
        raise HHApplicationSurfaceError("APP_SUBMISSION_ID_INVALID")


class ApplicationCoordinator:
    def __init__(self, *, accepted_target_fingerprint: str | None = None,
                 allowed_actions: frozenset[str] | None = None) -> None:
        if accepted_target_fingerprint is not None:
            _validate_fingerprint(
                accepted_target_fingerprint,
                accepted_target_fingerprint=accepted_target_fingerprint,
            )
        self._accepted_target_fingerprint = accepted_target_fingerprint
        self._allowed_actions = allowed_actions
        self._condition = threading.Condition()
        self._next_request_id = 1
        self._active: _ActiveCommand | None = None
        self._results: dict[
            int,
            ApplicationInspectResult
            | ResumeCreateInspectResult
            | ResumeCreateRoleChooserResult
            | ResumeCreateRoleQueriesResult
            | ResumeCreateRoleSelectionMatchResult
            | ResumeCreateRoleSelectionPreviewResult
            | ResumeCreateRoleCommitResult
            | ResumeCreateRoleCommitNoAdvanceResult
            | ResumeCreateNavigationResult
            | TargetBindingResult
            | SubmissionReconciliationResult,
        ] = {}
        self._failures: dict[int, str] = {}
        self._ready: tuple[str, str, str] | None = None
        self._bindings: dict[str, TargetBindingResult] = {}
        self._dispatched_submission_ids: set[str] = set()

    def _begin(
        self,
        *,
        action: str,
        url: str,
        vacancy_id: str | None,
        target_fingerprint: str | None = None,
        submission_id: str | None = None,
        raw_resume_id: str | None = None,
        page_token: str | None = None,
        cover_text: str | None = None,
        cover_required: bool = False,
        snapshot_reference: str | None = None,
        role_queries: tuple[str, ...] | None = None,
    ) -> int:
        if self._allowed_actions is not None and action not in self._allowed_actions:
            raise HHApplicationSurfaceError("APP_ACTION_NOT_ALLOWLISTED")
        if action == "write_issue130_canonical_title":
            parsed = urlparse(url)
            match = re.fullmatch(r"/resume/edit/([A-Za-z0-9_-]{8,128})/position", parsed.path)
            if (
                parsed.scheme != "https"
                or parsed.hostname != "hh.ru"
                or parsed.query
                or parsed.fragment
                or not match
                or "sha256:" + hashlib.sha256(match[1].encode()).hexdigest()
                != "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b"
                or role_queries != (CANONICAL_BASE_TECHNICAL_TITLE,)
                or vacancy_id is not None
            ):
                raise HHApplicationSurfaceError("APP_CANONICAL_TITLE_AUTHORITY_INVALID")
        elif action in {"write_issue130_opp0119_title", "write_batch_exact_title"}:
            parsed = urlparse(url)
            match = re.fullmatch(r"/resume/edit/([A-Za-z0-9_-]{8,128})/position", parsed.path)
            if (
                parsed.scheme != "https"
                or parsed.hostname != "hh.ru"
                or parsed.query
                or parsed.fragment
                or not match
                or not isinstance(target_fingerprint, str)
                or _FINGERPRINT.fullmatch(target_fingerprint) is None
                or target_fingerprint
                in {
                    "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b",
                    "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62",
                }
                or "sha256:" + hashlib.sha256(match[1].encode()).hexdigest() != target_fingerprint
                or (
                    (action == "write_issue130_opp0119_title"
                     and role_queries != ("Руководитель ит-проектов (реферальная программа)",))
                    or (action == "write_batch_exact_title"
                        and (not isinstance(role_queries, tuple)
                             or len(role_queries) != 1
                             or not isinstance(role_queries[0], str)
                             or not role_queries[0].strip()
                             or len(role_queries[0]) > 120
                             or role_queries[0] != role_queries[0].replace("\u00a0", " ").strip()))
                )
                or vacancy_id is not None
            ):
                raise HHApplicationSurfaceError("APP_OPP0119_TITLE_AUTHORITY_INVALID")
        elif action == "semantic_inspect_draft_delete":
            if (
                url != "https://hh.ru/applicant/profile/me"
                or vacancy_id is not None
                or not isinstance(target_fingerprint, str)
                or _FINGERPRINT.fullmatch(target_fingerprint) is None
                or role_queries is None or len(role_queries) != 2
                or role_queries[0] not in {"INSPECT", "OPEN_DIALOG", "CONFIRM_DELETE"}
                or not isinstance(role_queries[1], str) or not role_queries[1].strip()
            ):
                raise HHApplicationSurfaceError("APP_SEMANTIC_DRAFT_SCOPE_INVALID")
        elif action in {"inspect_issue130_source_copy_menu", "commit_issue130_canonical_copy"}:
            if url != "https://hh.ru/applicant/profile/me" or vacancy_id is not None:
                raise HHApplicationSurfaceError("APP_CLONE_SOURCE_ROUTE_INVALID")
        elif action == "advance_batch_verified_fork":
            parsed = urlparse(url)
            ids = parse_qs(parsed.query).get("resume", [])
            if (
                parsed.scheme != "https" or parsed.hostname != "hh.ru"
                or parsed.path != "/profile/resume" or parsed.fragment
                or parsed.username or parsed.password or parsed.port not in {None, 443}
                or len(ids) != 1 or set(parse_qs(parsed.query)) != {"resume"}
                or not isinstance(target_fingerprint, str)
                or _FINGERPRINT.fullmatch(target_fingerprint) is None
                or target_fingerprint in {
                    "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b",
                    "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62",
                }
                or "sha256:" + hashlib.sha256(ids[0].encode()).hexdigest() != target_fingerprint
                or not isinstance(role_queries, tuple) or len(role_queries) != 2
                or role_queries[0] not in {"BATCH_INSPECT_FORK", "BATCH_ADVANCE_FORK"}
                or not isinstance(role_queries[1], str) or not role_queries[1].strip()
                or role_queries[1] != role_queries[1].replace(" ", " ").strip()
            ):
                raise HHApplicationSurfaceError("APP_BATCH_DRAFT_AUTHORITY_INVALID")
        elif action == "advance_issue130_verified_draft":
            parsed = urlparse(url)
            ids = parse_qs(parsed.query).get("resume", [])
            if (
                parsed.scheme != "https"
                or parsed.hostname != "hh.ru"
                or parsed.path != "/profile/resume"
                or parsed.fragment
                or parsed.username
                or parsed.password
                or parsed.port not in {None, 443}
                or len(ids) != 1
                or set(parse_qs(parsed.query)) != {"resume"}
                or role_queries
                not in {("INSPECT",), ("ADVANCE",), ("INSPECT_FORK",), ("ADVANCE_FORK",)}
                or "sha256:" + hashlib.sha256(ids[0].encode()).hexdigest()
                != (
                    "sha256:ba55b1566d73e2aef4d192c2fba707464021ee72af5d7d64c67d60464567c442"
                    if role_queries and role_queries[0].endswith("_FORK")
                    else "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b"
                )
            ):
                raise HHApplicationSurfaceError("APP_CANONICAL_DRAFT_AUTHORITY_INVALID")
        elif action == "commit_issue130_opp0119_fork_copy":
            if (
                url != "https://hh.ru/applicant/profile/me"
                or vacancy_id is not None
                or target_fingerprint is not None
            ):
                raise HHApplicationSurfaceError("APP_OPP0119_FORK_SOURCE_ROUTE_INVALID")
        elif action in {"inspect_vacancy_popup", "inspect_popup_cover_structure", "prepare_vacancy_popup", "bind_popup_target", "submit_popup_once"}:
            if action == "inspect_popup_cover_structure":
                _validate_fingerprint(target_fingerprint,
                                      accepted_target_fingerprint=self._accepted_target_fingerprint)
                if (not isinstance(role_queries, tuple) or len(role_queries) != 1
                    or not isinstance(role_queries[0], str)
                    or not role_queries[0].strip()
                    or len(role_queries[0]) > 120 or cover_text is not None
                    or submission_id is not None):
                    raise HHApplicationSurfaceError("APP_COVER_STRUCTURE_SCOPE_INVALID")
            if action in {"prepare_vacancy_popup", "bind_popup_target"}:
                _validate_fingerprint(target_fingerprint,
                                      accepted_target_fingerprint=self._accepted_target_fingerprint)
                if (not isinstance(cover_text, str) or not cover_text.strip()
                    or len(cover_text) > 10000 or cover_required is not True
                    or not isinstance(role_queries, tuple) or len(role_queries) != 1):
                    raise HHApplicationSurfaceError("APP_POPUP_PREPARE_AUTHORITY_INVALID")
                if action == "bind_popup_target":
                    _validate_submission_id(submission_id)
            if not isinstance(vacancy_id, str):
                raise HHApplicationSurfaceError("APP_VACANCY_ID_INVALID")
            _validate_popup_target(url, vacancy_id=vacancy_id)
        elif action in {
            "inspect_resume_create",
            "inspect_resume_create_role_chooser",
            "inspect_resume_create_role_queries",
            "inspect_resume_create_role_selection_preview",
            "commit_resume_create_role",
        }:
            if vacancy_id is not None:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_VACANCY_UNEXPECTED")
            _validate_resume_create_target(
                url,
                allow_canonical_draft=action
                in {"inspect_resume_create", "inspect_resume_create_role_chooser"},
            )
        else:
            if not isinstance(vacancy_id, str):
                raise HHApplicationSurfaceError("APP_VACANCY_ID_INVALID")
            _validate_application_target(url, vacancy_id=vacancy_id)
        if action in {
            "inspect_resume_create_role_queries",
            "inspect_resume_create_role_selection_preview",
            "commit_resume_create_role",
            "write_issue130_canonical_title",
            "write_issue130_opp0119_title",
            "write_batch_exact_title",
            "advance_batch_verified_fork",
            "advance_issue130_verified_draft",
            "semantic_inspect_draft_delete",
            "prepare_vacancy_popup",
            "bind_popup_target",
            "inspect_popup_cover_structure",
        }:
            if (
                not isinstance(role_queries, tuple)
                or not 1 <= len(role_queries) <= 3
                or len(set(role_queries)) != len(role_queries)
                or any(
                    not isinstance(value, str) or not value.strip() or len(value) > 120
                    for value in role_queries
                )
            ):
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERIES_INVALID")
        elif role_queries is not None:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERIES_UNEXPECTED")
        with self._condition:
            if self._active is not None:
                raise HHApplicationSurfaceError("APP_REQUEST_ALREADY_ACTIVE")
            request_id = self._next_request_id
            self._next_request_id += 1
            self._active = _ActiveCommand(
                request_id=request_id,
                action=action,
                url=url,
                vacancy_id=vacancy_id,
                target_fingerprint=target_fingerprint,
                submission_id=submission_id,
                raw_resume_id=raw_resume_id,
                page_token=page_token,
                cover_text=cover_text,
                cover_required=cover_required,
                snapshot_reference=snapshot_reference,
                role_queries=role_queries,
                dispatched=False,
            )
            self._condition.notify_all()
            return request_id

    def begin_inspect(self, *, url: str, vacancy_id: str) -> int:
        return self._begin(action="inspect_form", url=url, vacancy_id=vacancy_id)

    def begin_popup_inspect(self, *, vacancy_id: str) -> int:
        return self._begin(
            action="inspect_vacancy_popup",
            url=f"https://hh.ru/vacancy/{vacancy_id}",
            vacancy_id=vacancy_id,
        )

    def begin_popup_cover_inspect(
        self, *, vacancy_id: str, target_fingerprint: str, expected_title: str,
    ) -> int:
        return self._begin(
            action="inspect_popup_cover_structure",
            url=f"https://hh.ru/vacancy/{vacancy_id}",
            vacancy_id=vacancy_id,
            target_fingerprint=target_fingerprint,
            role_queries=(expected_title,),
        )

    def begin_resume_create_inspect(self, *, url: str = RESUME_CREATE_URL) -> int:
        return self._begin(action="inspect_resume_create", url=url, vacancy_id=None)

    def begin_resume_create_role_chooser(self, *, url: str = RESUME_CREATE_URL) -> int:
        return self._begin(
            action="inspect_resume_create_role_chooser",
            url=url,
            vacancy_id=None,
        )

    def begin_resume_create_role_queries(
        self,
        *,
        queries: tuple[str, ...],
        url: str = RESUME_CREATE_URL,
    ) -> int:
        return self._begin(
            action="inspect_resume_create_role_queries",
            url=url,
            vacancy_id=None,
            role_queries=queries,
        )

    def begin_resume_create_role_selection_preview(
        self,
        *,
        query: str,
        url: str = RESUME_CREATE_URL,
    ) -> int:
        return self._begin(
            action="inspect_resume_create_role_selection_preview",
            url=url,
            vacancy_id=None,
            role_queries=(query,),
        )

    def begin_resume_create_role_commit(
        self,
        *,
        query: str,
        url: str = RESUME_CREATE_URL,
    ) -> int:
        return self._begin(
            action="commit_resume_create_role",
            url=url,
            vacancy_id=None,
            role_queries=(query,),
        )

    def begin_bind(
        self,
        *,
        url: str,
        vacancy_id: str,
        target_fingerprint: str,
        submission_id: str,
        cover_text: str | None = None,
        cover_required: bool = False,
    ) -> int:
        _validate_fingerprint(
            target_fingerprint,
            accepted_target_fingerprint=self._accepted_target_fingerprint,
        )
        _validate_submission_id(submission_id)
        if type(cover_required) is not bool:
            raise HHApplicationSurfaceError("APP_COVER_REQUIRED_INVALID")
        if cover_text is not None and (not isinstance(cover_text, str) or not cover_text.strip()):
            raise HHApplicationSurfaceError("APP_COVER_PAYLOAD_INVALID")
        if cover_required and cover_text is None:
            raise HHApplicationSurfaceError("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE")
        with self._condition:
            if submission_id in self._bindings or submission_id in self._dispatched_submission_ids:
                raise HHApplicationSurfaceError("APP_SUBMISSION_ID_REUSED")
        return self._begin(
            action="bind_target",
            url=url,
            vacancy_id=vacancy_id,
            target_fingerprint=target_fingerprint,
            submission_id=submission_id,
            cover_text=cover_text,
            cover_required=cover_required or cover_text is not None,
        )

    def begin_bind_popup(
        self, *, url: str, vacancy_id: str, target_fingerprint: str,
        submission_id: str, expected_title: str, cover_text: str,
    ) -> int:
        _validate_fingerprint(
            target_fingerprint,
            accepted_target_fingerprint=self._accepted_target_fingerprint,
        )
        _validate_submission_id(submission_id)
        if (not expected_title.strip() or len(expected_title) > 120
            or not cover_text.strip() or len(cover_text) > 10000):
            raise HHApplicationSurfaceError("APP_POPUP_BIND_ARGUMENT_INVALID")
        with self._condition:
            if (submission_id in self._bindings
                or submission_id in self._dispatched_submission_ids):
                raise HHApplicationSurfaceError("APP_SUBMISSION_ID_REUSED")
        return self._begin(
            action="bind_popup_target", url=url, vacancy_id=vacancy_id,
            target_fingerprint=target_fingerprint,
            submission_id=submission_id, cover_text=cover_text,
            cover_required=True, role_queries=(expected_title,),
        )

    def begin_submit(
        self,
        *,
        url: str,
        vacancy_id: str,
        target_fingerprint: str,
        submission_id: str,
        snapshot_reference: str,
        cover_text: str | None = None,
    ) -> int:
        _validate_fingerprint(
            target_fingerprint,
            accepted_target_fingerprint=self._accepted_target_fingerprint,
        )
        _validate_submission_id(submission_id)
        if (
            not isinstance(snapshot_reference, str)
            or _SNAPSHOT_REFERENCE.fullmatch(snapshot_reference) is None
        ):
            raise HHApplicationSurfaceError("APP_SNAPSHOT_REFERENCE_INVALID")
        with self._condition:
            binding = self._bindings.get(submission_id)
            if binding is None:
                raise HHApplicationSurfaceError("APP_SUBMIT_WITHOUT_BINDING_PROOF")
            if submission_id in self._dispatched_submission_ids:
                raise HHApplicationSurfaceError("APP_SUBMISSION_ALREADY_DISPATCHED")
            if binding.vacancy_id != vacancy_id:
                raise HHApplicationSurfaceError("APP_SUBMIT_VACANCY_DRIFT")
            if binding.target_fingerprint != target_fingerprint:
                raise HHApplicationSurfaceError("APP_SUBMIT_TARGET_DRIFT")
            expected_cover = binding.cover_sha256
            actual_cover = _cover_fingerprint(cover_text) if cover_text is not None else None
            if binding.cover_required and cover_text is None:
                raise HHApplicationSurfaceError("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE")
            if expected_cover != actual_cover:
                raise HHApplicationSurfaceError("APP_SUBMIT_COVER_DRIFT")
            raw_resume_id = binding.bound_resume_id
            page_token = binding.page_token
            cover_required = binding.cover_required
        if isinstance(binding, PopupBindingResult):
            if url != f"https://hh.ru/vacancy/{vacancy_id}":
                raise HHApplicationSurfaceError("APP_POPUP_SUBMIT_ROUTE_DRIFT")
            action = "submit_popup_once"
        else:
            action = "submit_once"
        return self._begin(
            action=action,
            url=url,
            vacancy_id=vacancy_id,
            target_fingerprint=target_fingerprint,
            submission_id=submission_id,
            raw_resume_id=raw_resume_id,
            page_token=page_token,
            cover_text=cover_text,
            cover_required=cover_required,
            snapshot_reference=snapshot_reference,
        )

    def command(self, *, wait_seconds: float = 0.0) -> dict[str, object]:
        if isinstance(wait_seconds, bool) or not isinstance(wait_seconds, (int, float)):
            raise HHApplicationSurfaceError("APP_COMMAND_WAIT_INVALID")
        wait_seconds = float(wait_seconds)
        if not 0.0 <= wait_seconds <= 30.0:
            raise HHApplicationSurfaceError("APP_COMMAND_WAIT_INVALID")
        deadline = time.monotonic() + wait_seconds
        with self._condition:
            while True:
                active = self._active
                if active is not None and not active.dispatched:
                    if active.action in {"submit_once", "submit_popup_once"}:
                        assert active.submission_id is not None
                        if active.submission_id in self._dispatched_submission_ids:
                            raise HHApplicationSurfaceError("APP_SUBMISSION_ALREADY_DISPATCHED")
                        self._dispatched_submission_ids.add(active.submission_id)
                    self._active = _ActiveCommand(
                        **{
                            field: getattr(active, field)
                            for field in (
                                "request_id",
                                "action",
                                "url",
                                "vacancy_id",
                                "target_fingerprint",
                                "submission_id",
                                "raw_resume_id",
                                "page_token",
                                "cover_text",
                                "cover_required",
                                "snapshot_reference",
                                "role_queries",
                            )
                        },
                        dispatched=True,
                    )
                    payload: dict[str, object] = {
                        "action": active.action,
                        "request_id": active.request_id,
                        "url": active.url,
                    }
                    if active.vacancy_id is not None:
                        payload["vacancy_id"] = active.vacancy_id
                    if active.target_fingerprint is not None:
                        payload["target_fingerprint"] = active.target_fingerprint
                    if active.submission_id is not None:
                        payload["submission_id"] = active.submission_id
                    if active.raw_resume_id is not None:
                        payload["raw_resume_id"] = active.raw_resume_id
                    if active.page_token is not None:
                        payload["page_token"] = active.page_token
                    if active.cover_text is not None:
                        payload["cover_text"] = active.cover_text
                    if active.action in {"bind_target", "submit_once", "prepare_vacancy_popup", "bind_popup_target", "submit_popup_once"}:
                        payload["cover_required"] = active.cover_required
                    if active.snapshot_reference is not None:
                        payload["snapshot_reference"] = active.snapshot_reference
                    if active.role_queries is not None:
                        payload["role_queries"] = list(active.role_queries)
                    return payload
                if wait_seconds <= 0:
                    return {"action": "wait"}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"action": "wait"}
                self._condition.wait(timeout=remaining)

    def reset_ready(self) -> None:
        with self._condition:
            self._ready = None

    def submit_ready(self, *, extension_id: object, version: object, contract: object) -> None:
        if not isinstance(extension_id, str) or not extension_id:
            raise HHApplicationSurfaceError("APP_EXTENSION_ID_INVALID")
        if version != APPLICATION_EXTENSION_VERSION or contract != APPLICATION_SURFACE_CONTRACT:
            raise HHApplicationSurfaceError("APP_EXTENSION_CONTRACT_INVALID")
        with self._condition:
            self._ready = (extension_id, str(version), str(contract))
            self._condition.notify_all()

    def wait_ready(self, *, extension_id: str, timeout_seconds: float = 15.0) -> None:
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            while self._ready is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HHApplicationSurfaceError("APP_EXTENSION_READY_TIMEOUT")
                self._condition.wait(timeout=remaining)
            ready = self._ready
        if ready[0] != extension_id:
            raise HHApplicationSurfaceError("APP_EXTENSION_IDENTITY_MISMATCH")

    def submit_result(self, payload: dict[str, object]) -> None:
        request_id = payload.get("request_id")
        if type(request_id) is not int or request_id < 1:
            raise HHApplicationSurfaceError("APP_RESULT_REQUEST_ID_INVALID")
        with self._condition:
            active = self._active
            if active is None or active.request_id != request_id or not active.dispatched:
                raise HHApplicationSurfaceError("APP_RESULT_NOT_ACTIVE")
            if payload.get("action") == "failed" or payload.get("state") == "FAILED":
                code = payload.get("error_code")
                if not isinstance(code, str) or _ERROR_CODE.fullmatch(code) is None:
                    code = "APP_EXTENSION_FAILED"
                self._failures[request_id] = code
                self._active = None
                self._condition.notify_all()
                return
            if active.action == "inspect_form":
                result = self._parse_inspect(payload, active)
            elif active.action in {"inspect_vacancy_popup", "inspect_popup_cover_structure"}:
                result = self._parse_popup_inspect(payload, active)
            elif active.action in {"prepare_vacancy_popup", "bind_popup_target"}:
                if (payload.get("action") != "vacancy_popup_prepared"
                    or payload.get("state") != "POPUP_PREPARED_EXACT"
                    or payload.get("vacancy_id") != active.vacancy_id
                    or payload.get("target_fingerprint") != active.target_fingerprint
                    or not isinstance(payload.get("selected_resume_id"), str)
                    or _RESUME_ID.fullmatch(payload["selected_resume_id"]) is None
                    or "sha256:" + hashlib.sha256(payload["selected_resume_id"].encode()).hexdigest()
                    != active.target_fingerprint
                    or payload.get("cover_sha256") != _cover_fingerprint(active.cover_text)
                    or payload.get("exact_resume_id_verified") is not True
                    or payload.get("cover_bound_exact") is not True
                    or type(payload.get("application_submits")) is not int
                    or payload["application_submits"] != 0
                    or type(payload.get("submit_control_count")) is not int
                    or payload.get("submit_control_count") != 1
                    or not isinstance(payload.get("selected_state_ref"), str)
                    or _FINGERPRINT.fullmatch(payload["selected_state_ref"]) is None):
                    raise HHApplicationSurfaceError("APP_POPUP_PREPARATION_UNPROVEN")
                count = self._bounded_count(payload.get("resume_option_count"))
                if not 1 <= count <= 20:
                    raise HHApplicationSurfaceError("APP_POPUP_PREPARATION_UNPROVEN")
                if active.action == "bind_popup_target":
                    if (payload.get("submission_id") != active.submission_id
                        or not isinstance(payload.get("page_token"), str)
                        or _PAGE_TOKEN.fullmatch(payload["page_token"]) is None):
                        raise HHApplicationSurfaceError("APP_POPUP_BINDING_IDENTITY_INVALID")
                    assert active.submission_id is not None
                    result = PopupBindingResult(
                        request_id=active.request_id,
                        state="TARGET_BOUND_EXACT",
                        vacancy_id=str(active.vacancy_id),
                        target_fingerprint=str(active.target_fingerprint),
                        submission_id=active.submission_id,
                        page_token=payload["page_token"],
                        bound_resume_id=payload["selected_resume_id"],
                        cover_state="BOUND_EXACT",
                        cover_sha256=payload["cover_sha256"],
                        cover_required=True,
                        submit_control_count=1,
                        selected_state_ref=payload["selected_state_ref"],
                    )
                    self._bindings[active.submission_id] = result
                else:
                    result = PopupPreparationResult(
                        active.vacancy_id, active.target_fingerprint,
                        payload["cover_sha256"], payload["selected_state_ref"], count,
                        payload["selected_resume_id"],
                    )
            elif active.action in {
                "commit_issue130_canonical_copy",
                "commit_issue130_opp0119_fork_copy",
            }:
                expected_action = (
                    "issue130_copy_observed"
                    if active.action == "commit_issue130_canonical_copy"
                    else "issue130_opp0119_fork_copy_observed"
                )
                error_code = (
                    "APP_CLONE_RESULT_INVALID"
                    if active.action == "commit_issue130_canonical_copy"
                    else "APP_OPP0119_FORK_COPY_RESULT_INVALID"
                )
                if (
                    payload.get("action") != expected_action
                    or payload.get("state") != "COPY_ACTION_DISPATCHED"
                ):
                    raise HHApplicationSurfaceError(error_code)
                route = payload.get("current_route")
                fingerprint = payload.get("new_fingerprint")
                if not isinstance(route, str) or not route.startswith("/") or len(route) > 500:
                    raise HHApplicationSurfaceError(error_code)
                if fingerprint is not None and (
                    not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint)
                ):
                    raise HHApplicationSurfaceError(error_code)
                result = Issue130CopyObservation(
                    route,
                    fingerprint,
                    self._safe_tokens(payload.get("all_data_qa_tokens"), error_code),
                    self._interactive_controls(payload.get("interactive_controls")),
                )
            elif active.action in {
                "inspect_resume_create",
                "inspect_issue130_source_copy_menu",
                "write_issue130_canonical_title",
                "write_issue130_opp0119_title",
                "write_batch_exact_title",
                "advance_batch_verified_fork",
                "advance_issue130_verified_draft",
                "semantic_inspect_draft_delete",
            }:
                if (
                    payload.get("action") == "resume_create_navigation_observed"
                    and payload.get("state") == "RESUME_CREATE_NAVIGATION_OBSERVED"
                ):
                    result = self._parse_resume_create_navigation(payload, active)
                else:
                    result = self._parse_resume_create_inspect(payload, active)
            elif active.action == "inspect_resume_create_role_chooser":
                if (
                    payload.get("action") == "resume_create_navigation_observed"
                    and payload.get("state") == "RESUME_CREATE_NAVIGATION_OBSERVED"
                ):
                    result = self._parse_resume_create_navigation(payload, active)
                else:
                    result = self._parse_resume_create_role_chooser(payload, active)
            elif active.action == "inspect_resume_create_role_queries":
                if (
                    payload.get("action") == "resume_create_navigation_observed"
                    and payload.get("state") == "RESUME_CREATE_NAVIGATION_OBSERVED"
                ):
                    result = self._parse_resume_create_navigation(payload, active)
                else:
                    result = self._parse_resume_create_role_queries(payload, active)
            elif active.action == "inspect_resume_create_role_selection_preview":
                if (
                    payload.get("action") == "resume_create_navigation_observed"
                    and payload.get("state") == "RESUME_CREATE_NAVIGATION_OBSERVED"
                ):
                    result = self._parse_resume_create_navigation(payload, active)
                elif (
                    payload.get("action") == "resume_create_role_selection_match_unproven"
                    and payload.get("state") == "RESUME_CREATE_ROLE_SELECTION_MATCH_UNPROVEN"
                ):
                    result = self._parse_resume_create_role_selection_match(payload, active)
                else:
                    result = self._parse_resume_create_role_selection_preview(payload, active)
            elif active.action == "commit_resume_create_role":
                if (
                    payload.get("action") == "resume_create_navigation_observed"
                    and payload.get("state") == "RESUME_CREATE_NAVIGATION_OBSERVED"
                ):
                    result = self._parse_resume_create_navigation(payload, active)
                elif (
                    payload.get("action") == "resume_create_role_commit_no_advance"
                    and payload.get("state") == "RESUME_CREATE_ROLE_COMMIT_NO_ADVANCE"
                ):
                    result = self._parse_resume_create_role_commit_no_advance(payload, active)
                else:
                    result = self._parse_resume_create_role_commit(payload, active)
            elif active.action == "bind_target":
                result = self._parse_binding(payload, active)
                assert active.submission_id is not None
                self._bindings[active.submission_id] = result
            elif active.action in {"submit_once", "submit_popup_once"}:
                result = self._parse_reconciliation(payload, active)
            else:
                raise HHApplicationSurfaceError("APP_RESULT_STATE_INVALID")
            self._results[request_id] = result
            self._active = None
            self._condition.notify_all()

    def _server_state(
        self, payload: dict[str, object]
    ) -> tuple[
        bool | None,
        bool | None,
        bool | None,
        bool | None,
        tuple[str, ...],
        tuple[str, ...],
        int,
        int | None,
    ]:
        server_state = payload.get("server_state")
        if not isinstance(server_state, dict):
            raise HHApplicationSurfaceError("APP_SERVER_STATE_INVALID")
        already_applied = self._optional_bool(
            server_state.get("already_applied"), "APP_ALREADY_APPLIED_INVALID"
        )
        response_impossible = self._optional_bool(
            server_state.get("response_impossible"), "APP_RESPONSE_IMPOSSIBLE_INVALID"
        )
        response_allowed = self._optional_bool(
            server_state.get("response_allowed"), "APP_RESPONSE_ALLOWED_INVALID"
        )
        response_letter_required = self._optional_bool(
            server_state.get("response_letter_required"),
            "APP_RESPONSE_LETTER_REQUIRED_INVALID",
        )
        server_resumes = self._resume_ids(
            server_state.get("complete_resume_ids"), "APP_SERVER_RESUMES_INVALID"
        )
        hidden_server_resumes = self._resume_ids(
            server_state.get("hidden_complete_resume_ids"),
            "APP_HIDDEN_SERVER_RESUMES_INVALID",
        )
        if not set(hidden_server_resumes).issubset(set(server_resumes)):
            raise HHApplicationSurfaceError("APP_HIDDEN_RESUME_NOT_COMPLETE")
        unfinished_resume_count = self._bounded_count(server_state.get("unfinished_resume_count"))
        resume_inconsistency_count = self._optional_count(
            server_state.get("resume_inconsistency_count")
        )
        return (
            already_applied,
            response_impossible,
            response_allowed,
            response_letter_required,
            server_resumes,
            hidden_server_resumes,
            unfinished_resume_count,
            resume_inconsistency_count,
        )

    @staticmethod
    def _assert_healthy_server_state(
        state: tuple[
            bool | None,
            bool | None,
            bool | None,
            bool | None,
            tuple[str, ...],
            tuple[str, ...],
            int,
            int | None,
        ],
        *,
        target_fingerprint: str,
    ) -> str:
        (
            already_applied,
            response_impossible,
            response_allowed,
            _response_letter_required,
            server_resumes,
            hidden_server_resumes,
            _unfinished_resume_count,
            resume_inconsistency_count,
        ) = state
        if already_applied is not False:
            raise HHApplicationSurfaceError(
                "APP_ALREADY_APPLIED" if already_applied else "APP_ALREADY_APPLIED_UNPROVEN"
            )
        if response_allowed is not True:
            raise HHApplicationSurfaceError("APP_RESPONSE_NOT_ALLOWED")
        if response_impossible is not False:
            raise HHApplicationSurfaceError("APP_RESPONSE_IMPOSSIBLE")
        if resume_inconsistency_count != 0:
            raise HHApplicationSurfaceError("APP_RESUME_INCONSISTENCIES_PRESENT")
        matches = [value for value in server_resumes if _fingerprint(value) == target_fingerprint]
        if len(matches) != 1:
            raise HHApplicationSurfaceError("APP_TARGET_MATCH_COUNT_INVALID")
        target = matches[0]
        if target in hidden_server_resumes:
            raise HHApplicationSurfaceError("APP_TARGET_HIDDEN")
        return target

    def _parse_popup_inspect(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> VacancyPopupInspectResult:
        cover_structure = payload.get("cover_probe")
        if active.action == "inspect_popup_cover_structure":
            count_keys = {
                "schema_version", "exact_cover_control_count",
                "exact_letter_toggle_total", "exact_letter_toggle_visible",
                "exact_letter_toggle_enabled", "visible_textarea_count",
                "visible_text_input_count", "visible_dialog_count",
            }
            if (not isinstance(cover_structure, dict)
                or set(cover_structure) != count_keys | {"controls"}
                or cover_structure.get("schema_version") != 1
                or any(
                    type(cover_structure.get(k)) is not int or not 0 <= cover_structure[k] <= 200
                    for k in count_keys
                )
                or not isinstance(cover_structure.get("controls"), list)
                or len(cover_structure["controls"]) > 32
                or cover_structure["exact_letter_toggle_enabled"] >
                    cover_structure["exact_letter_toggle_visible"]
                or cover_structure["exact_letter_toggle_visible"] >
                    cover_structure["exact_letter_toggle_total"]
                or len(json.dumps(cover_structure)) > 4500):
                raise HHApplicationSurfaceError("APP_COVER_STRUCTURE_INVALID")
            for item in cover_structure["controls"]:
                qa = item.get("qa") if isinstance(item, dict) else None
                if (not isinstance(item, dict) or
                    set(item) != {"tag", "qa", "in_dialog", "disabled"}
                    or item["tag"] not in {
                        "BUTTON", "TEXTAREA", "INPUT", "DIV", "SPAN", "A", "LABEL", "OTHER"
                    }
                    or (qa is not None and (
                        not isinstance(qa, str)
                        or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,55}", qa) is None
                        or re.search(r"[0-9]{6,}|[0-9a-f]{12,}", qa, re.I)
                        or qa.startswith("resume-card-link-")))
                    or type(item["in_dialog"]) is not bool
                    or type(item["disabled"]) is not bool):
                    raise HHApplicationSurfaceError("APP_COVER_STRUCTURE_INVALID")
        elif cover_structure is not None:
            raise HHApplicationSurfaceError("APP_COVER_STRUCTURE_UNEXPECTED")
        shape = payload.get("inconsistency_shape")
        integer_keys = {
            "schema_version", "map_key_count", "numeric_root_key_count",
            "numeric_root_keys_matching_resume_count", "non_numeric_root_key_count",
            "resume_array_length", "nested_items_with_identity_field_count",
            "nested_items_with_inconsistencies_field_count", "known_resume_count",
        }
        expected_keys = integer_keys | {"map_kind", "resume_key_kind"}
        if shape is not None and (not isinstance(shape, dict) or set(shape) != expected_keys
            or shape.get("schema_version") != 1
            or shape.get("map_kind") not in {"NULL", "OBJECT", "ARRAY", "SCALAR"}
            or shape.get("resume_key_kind") not in {"NULL", "OBJECT", "ARRAY", "SCALAR"}
            or any(
                not isinstance(shape.get(k), int) or isinstance(shape[k], bool)
                or not 0 <= shape[k] <= 2000
                for k in integer_keys
            )
            or shape["numeric_root_keys_matching_resume_count"] >
                shape["numeric_root_key_count"]
            or shape["numeric_root_key_count"] +
                shape["non_numeric_root_key_count"] != shape["map_key_count"]
            or shape["nested_items_with_identity_field_count"] >
                shape["resume_array_length"]
            or shape["nested_items_with_inconsistencies_field_count"] >
                shape["resume_array_length"]
            or (shape["map_kind"] != "OBJECT" and shape["map_key_count"] != 0)
            or (shape["resume_key_kind"] != "ARRAY"
                and shape["resume_array_length"] != 0)):
            raise HHApplicationSurfaceError("APP_INCONSISTENCY_SHAPE_INVALID")
        if (
            payload.get("action") != "vacancy_popup_observed"
            or payload.get("state") not in {
                "VACANCY_POPUP_CHOOSER_OBSERVED", "VACANCY_POPUP_DOM_UNVERIFIED"
            }
            or payload.get("vacancy_id") != active.vacancy_id
            or payload.get("exact_resume_id_verified") is not False
            or payload.get("application_submits") != 0
        ):
            raise HHApplicationSurfaceError("APP_POPUP_RESULT_INVALID")
        if payload.get("state") == "VACANCY_POPUP_DOM_UNVERIFIED":
            diagnostic = payload.get("dom_diagnostic")
            if (
                not isinstance(diagnostic, dict)
                or set(diagnostic) - {"card_probe", "page_probe"} != {
                    "schema_version", "dialog_node_count", "dialog_visible_node_count",
                    "tag_counts", "role_counts", "qa_counts", "structural_samples",
                }
                or ("card_probe" in diagnostic and (
                    not isinstance(diagnostic["card_probe"], list)
                    or len(diagnostic["card_probe"]) > 20
                    or any(not isinstance(row, dict) or set(row) != {
                        "visible", "container_count", "input_count", "outer_input_count",
                        "title_count", "icon_count", "label_length"
                    } or any(not isinstance(v, int) or isinstance(v, bool) or
                             not 0 <= v <= 160 for v in row.values())
                           for row in diagnostic["card_probe"])
                ))
                or ("page_probe" in diagnostic and (
                    not isinstance(diagnostic["page_probe"], dict)
                    or set(diagnostic["page_probe"]) != {
                        "main_qa_count", "visible_main_qa_count",
                        "archived_text_present", "not_found_text_present",
                    }
                    or any(not isinstance(v, int) or isinstance(v, bool) or
                           not 0 <= v <= 2000 for v in diagnostic["page_probe"].values())
                    or any(diagnostic["page_probe"][k] not in {0, 1} for k in
                           ("archived_text_present", "not_found_text_present"))
                ))
                or diagnostic["schema_version"] != 1
                or any(
                    not isinstance(diagnostic[k], int)
                    or isinstance(diagnostic[k], bool)
                    or not 0 <= diagnostic[k] <= 2000
                    for k in ("dialog_node_count", "dialog_visible_node_count")
                )
                or any(
                    not isinstance(diagnostic[k], dict) or len(diagnostic[k]) > limit
                    or any(
                        not isinstance(name, str)
                        or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,55}", name) is None
                        or not isinstance(value, int)
                        or isinstance(value, bool)
                        or not 0 <= value <= 2000
                        for name, value in diagnostic[k].items()
                    )
                    for k, limit in (("tag_counts", 14), ("role_counts", 14),
                                     ("qa_counts", 28))
                )
                or not isinstance(diagnostic["structural_samples"], list)
                or len(diagnostic["structural_samples"]) > 36
                or len(json.dumps(diagnostic)) > 12000
                or payload.get("resume_option_count") != 0
                or payload.get("selected_radio_count") != 0
                or payload.get("resume_labels") != []
                or payload.get("observation_scope") != "DOM_UNVERIFIED"
            ):
                raise HHApplicationSurfaceError("APP_POPUP_DOM_DIAGNOSTIC_INVALID")
            for sample in diagnostic["structural_samples"]:
                if (
                    not isinstance(sample, dict)
                    or set(sample) not in (
                        {"tag", "qa", "role", "tabindex",
                         "aria_checked", "class_tokens", "children"},
                        {"tag", "qa", "role", "tabindex",
                         "aria_checked", "class_tokens", "children",
                         "parent_tag", "direct_child_tags"},
                        {"tag", "qa", "role", "tabindex",
                         "aria_checked", "class_tokens", "children",
                         "parent_tag", "parent_qa", "ancestor_tags", "direct_child_tags"},
                    )
                    or ("ancestor_tags" in sample and (
                        sample["parent_qa"] is not None and (
                            not isinstance(sample["parent_qa"], str) or
                            re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,55}", sample["parent_qa"]) is None
                        ) or not isinstance(sample["ancestor_tags"], list)
                        or len(sample["ancestor_tags"]) > 6
                        or any(not isinstance(tag, str) or
                               re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,55}", tag) is None
                               for tag in sample["ancestor_tags"])
                    ))
                    or ("parent_tag" in sample and (
                        not isinstance(sample["parent_tag"], str)
                        or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,55}", sample["parent_tag"]) is None
                        or not isinstance(sample["direct_child_tags"], list)
                        or len(sample["direct_child_tags"]) > 8
                        or any(not isinstance(tag, str) or
                               re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,55}", tag) is None
                               for tag in sample["direct_child_tags"])
                    ))
                    or any(
                        value is not None and (
                            not isinstance(value, str)
                            or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,55}", value) is None
                        )
                        for value in (sample["tag"], sample["qa"], sample["role"])
                    )
                    or sample["tabindex"] not in {"PRESENT", "NONE"}
                    or sample["aria_checked"] not in {"TRUE", "FALSE", "NONE"}
                    or not isinstance(sample["class_tokens"], list)
                    or len(sample["class_tokens"]) > 3
                    or any(
                        not isinstance(token, str)
                        or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,55}", token) is None
                        for token in sample["class_tokens"]
                    )
                    or not isinstance(sample["children"], int)
                    or isinstance(sample["children"], bool)
                    or not 0 <= sample["children"] <= 100
                ):
                    raise HHApplicationSurfaceError("APP_POPUP_DOM_DIAGNOSTIC_INVALID")
            return VacancyPopupInspectResult(
                active.request_id, active.vacancy_id, 0, 0, (),
                state="VACANCY_POPUP_DOM_UNVERIFIED",
                observation_scope="DOM_UNVERIFIED",
                dom_diagnostic=diagnostic, inconsistency_shape=shape,
            )
        if payload.get("dom_diagnostic") is not None:
            raise HHApplicationSurfaceError("APP_POPUP_RESULT_INVALID")
        count = self._bounded_count(payload.get("resume_option_count"))
        selected = self._bounded_count(payload.get("selected_radio_count"))
        if not 1 <= count <= 20 or selected != 1:
            raise HHApplicationSurfaceError("APP_POPUP_RADIOS_INVALID")
        labels = self._labels(payload.get("resume_labels"), count)
        scope = payload.get("observation_scope")
        if scope not in {"POPUP_DIALOG", "RESUME_SCOPED_PORTAL", "HH_MAGRITTE_RESUME_CARDS"}:
            raise HHApplicationSurfaceError("APP_POPUP_OBSERVATION_SCOPE_INVALID")
        probe = payload.get("identity_probe")
        base_probe_keys = {
            "inner_hash_count", "outer_hash_count", "inner_numeric_count", "outer_numeric_count",
            "initial_state_verified", "initial_complete_count",
        }
        bridge_probe_keys = {
            "state_bridge_observed", "state_bridge_target_control_count",
            "state_bridge_selected_count", "state_bridge_failure",
        }
        card_probe_keys = {
            "bridge_card_count", "bridge_props_single_count", "bridge_fiber_direct_single_count",
            "bridge_fiber_ancestor_single_count", "bridge_fiber_unique_depth_max",
            "bridge_actionable_single_count",
        }
        if probe is not None and (
            scope != "HH_MAGRITTE_RESUME_CARDS"
            or not isinstance(probe, dict)
            or set(probe) not in (base_probe_keys, base_probe_keys | bridge_probe_keys,
                                  base_probe_keys | bridge_probe_keys | card_probe_keys)
            or any(not isinstance(v, int) or isinstance(v, bool)
                   or not 0 <= v <= (4 if k == "state_bridge_failure" else count)
                   for k, v in probe.items())
            or probe["initial_state_verified"] not in {0, 1}
            or (probe["initial_state_verified"] == 0 and probe["initial_complete_count"] != 0)
            or probe.get("state_bridge_observed", 0) not in {0, 1}
            or (probe.get("state_bridge_observed", 0) == 1
                and probe.get("state_bridge_failure", 0) != 0)
            or (probe.get("state_bridge_observed", 0) == 0 and
                (probe.get("state_bridge_target_control_count", 0) != 0 or
                 probe.get("state_bridge_selected_count", 0) != 0))
        ):
            raise HHApplicationSurfaceError("APP_POPUP_IDENTITY_PROBE_INVALID")
        return VacancyPopupInspectResult(
            active.request_id, active.vacancy_id, count, selected, labels,
            observation_scope=scope, identity_probe=probe,
            inconsistency_shape=shape,
            cover_probe=cover_structure,
        )

    def _parse_inspect(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ApplicationInspectResult:
        if payload.get("action") != "inspected" or payload.get("state") != "FORM_INSPECTED":
            raise HHApplicationSurfaceError("APP_RESULT_STATE_INVALID")
        if payload.get("vacancy_id") != active.vacancy_id:
            raise HHApplicationSurfaceError("APP_RESULT_VACANCY_MISMATCH")
        candidates = self._resume_ids(payload.get("candidate_resume_ids"), "APP_CANDIDATES_INVALID")
        selected = self._resume_ids(payload.get("selected_resume_ids"), "APP_SELECTED_INVALID")
        if not set(selected).issubset(set(candidates)):
            raise HHApplicationSurfaceError("APP_SELECTED_NOT_CANDIDATE")
        labels = self._labels(payload.get("candidate_resume_labels"), len(candidates))
        state = self._server_state(payload)
        server_state = payload.get("server_state")
        assert isinstance(server_state, dict)
        vacancy_title = self._optional_text(
            server_state.get("vacancy_title"), "APP_VACANCY_TITLE_INVALID"
        )
        used_server_resumes = self._resume_ids(
            server_state.get("used_complete_resume_ids", []),
            "APP_USED_SERVER_RESUMES_INVALID",
        )
        if not set(used_server_resumes).issubset(set(state[4])):
            raise HHApplicationSurfaceError("APP_USED_RESUME_NOT_COMPLETE")
        return ApplicationInspectResult(
            request_id=active.request_id,
            state="FORM_INSPECTED",
            vacancy_id=active.vacancy_id,
            candidate_resume_ids=candidates,
            selected_resume_ids=selected,
            candidate_resume_labels=labels,
            cover_control_count=self._bounded_count(payload.get("cover_control_count")),
            submit_control_count=self._bounded_count(payload.get("submit_control_count")),
            qa_tokens=self._qa_tokens(payload.get("qa_tokens")),
            visibility_warning_text=self._optional_text(
                payload.get("visibility_warning_text"), "APP_VISIBILITY_WARNING_INVALID"
            ),
            already_applied=state[0],
            response_impossible=state[1],
            response_allowed=state[2],
            response_letter_required=state[3],
            vacancy_title=vacancy_title,
            server_resume_ids=state[4],
            hidden_server_resume_ids=state[5],
            unfinished_resume_count=state[6],
            resume_inconsistency_count=state[7],
            chooser_observation_state=(
                payload["chooser_observation_state"]
                if payload.get("chooser_observation_state") in {
                    "NOT_FOUND", "ALREADY_RENDERED", "EXPANDED_READ_ONLY"
                }
                else "UNVERIFIED_LEGACY"
            ),
            used_server_resume_ids=used_server_resumes,
        )

    def _parse_resume_create_role_chooser(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ResumeCreateRoleChooserResult:
        if (
            payload.get("action") != "resume_create_role_chooser_inspected"
            or payload.get("state") != "RESUME_CREATE_ROLE_CHOOSER_INSPECTED"
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_CHOOSER_RESULT_STATE_INVALID")
        route = payload.get("route")
        if not isinstance(route, str) or not route.startswith("/") or len(route) > 500:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_CHOOSER_ROUTE_INVALID")
        navigation_query_keys = self._safe_tokens(
            payload.get("navigation_query_keys"),
            "APP_RESUME_CREATE_QUERY_KEYS_INVALID",
        )
        headings = self._safe_text_list(
            payload.get("headings"),
            "APP_RESUME_CREATE_HEADINGS_INVALID",
            max_items=20,
        )
        qa_tokens = self._safe_tokens(
            payload.get("all_data_qa_tokens"),
            "APP_RESUME_CREATE_ALL_QA_TOKENS_INVALID",
        )
        interactive_controls = self._interactive_controls(payload.get("interactive_controls"))
        raw_requests = payload.get("non_get_requests")
        if not isinstance(raw_requests, list) or len(raw_requests) > 50:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
        requests: list[dict[str, object]] = []
        for item in raw_requests:
            if not isinstance(item, dict) or set(item) != {
                "method",
                "path",
                "query_keys",
            }:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
            method = item.get("method")
            path = item.get("path")
            if (
                not isinstance(method, str)
                or method not in {"POST", "PUT", "PATCH", "DELETE"}
                or not isinstance(path, str)
                or not path.startswith("/")
                or len(path) > 500
            ):
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
            query_keys = list(
                self._safe_tokens(
                    item.get("query_keys"),
                    "APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID",
                )
            )
            requests.append(
                {
                    "method": method,
                    "path": path,
                    "query_keys": query_keys,
                }
            )
        if not interactive_controls and not qa_tokens and not headings:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_CHOOSER_EVIDENCE_EMPTY")
        return ResumeCreateRoleChooserResult(
            request_id=active.request_id,
            state="RESUME_CREATE_ROLE_CHOOSER_INSPECTED",
            route=route,
            navigation_query_keys=navigation_query_keys,
            headings=headings,
            qa_tokens=qa_tokens,
            interactive_controls=interactive_controls,
            non_get_requests=tuple(requests),
        )

    def _parse_resume_create_role_selection_match(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ResumeCreateRoleSelectionMatchResult:
        expected = active.role_queries
        if expected is None or len(expected) != 1:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_EXPECTATION_MISSING")
        query = payload.get("query")
        if query != expected[0]:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_TEXT_DRIFT")
        route = payload.get("route")
        if route != "/profile/resume/professional_role":
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_ROUTE_INVALID")
        exact_label_count = self._bounded_count(payload.get("exact_label_count"))
        exact_match_count = self._bounded_count(payload.get("exact_match_count"))
        all_qa_tokens = self._safe_tokens(
            payload.get("all_data_qa_tokens", []),
            "APP_RESUME_CREATE_ALL_QA_TOKENS_INVALID",
        )
        interactive_controls = self._interactive_controls(payload.get("interactive_controls", []))
        candidate_radio_data_qa = self._safe_tokens(
            payload.get("candidate_radio_data_qa", []),
            "APP_RESUME_CREATE_ROLE_RADIO_QA_INVALID",
        )
        network_observation_mode = payload.get("network_observation_mode")
        if network_observation_mode not in {"COMBINED_PREVIEW", "PHASED_PREVIEW"}:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_NETWORK_OBSERVATION_MODE_INVALID")

        def parse_requests(value: object) -> tuple[dict[str, object], ...]:
            if not isinstance(value, list) or len(value) > 200:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
            output: list[dict[str, object]] = []
            for item in value:
                if not isinstance(item, dict) or set(item) != {
                    "method",
                    "path",
                    "query_keys",
                }:
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
                method = item.get("method")
                path = item.get("path")
                if (
                    not isinstance(method, str)
                    or method not in {"POST", "PUT", "PATCH", "DELETE"}
                    or not isinstance(path, str)
                    or not path.startswith("/")
                    or len(path) > 500
                ):
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
                output.append(
                    {
                        "method": method,
                        "path": path,
                        "query_keys": list(
                            self._safe_tokens(
                                item.get("query_keys"),
                                "APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID",
                            )
                        ),
                    }
                )
            return tuple(output)

        return ResumeCreateRoleSelectionMatchResult(
            request_id=active.request_id,
            state="RESUME_CREATE_ROLE_SELECTION_MATCH_UNPROVEN",
            route=route,
            query=str(query),
            exact_label_count=exact_label_count,
            exact_match_count=exact_match_count,
            all_qa_tokens=all_qa_tokens,
            interactive_controls=interactive_controls,
            candidate_radio_data_qa=candidate_radio_data_qa,
            network_observation_mode=str(network_observation_mode),
            open_non_get_requests=parse_requests(payload.get("open_non_get_requests")),
            query_non_get_requests=parse_requests(payload.get("query_non_get_requests")),
            selection_non_get_requests=parse_requests(payload.get("selection_non_get_requests")),
        )

    def _parse_resume_create_role_selection_preview(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ResumeCreateRoleSelectionPreviewResult:
        if (
            payload.get("action") != "resume_create_role_selection_previewed"
            or payload.get("state") != "RESUME_CREATE_ROLE_SELECTION_PREVIEWED"
        ):
            raise HHApplicationSurfaceError(
                "APP_RESUME_CREATE_ROLE_SELECTION_PREVIEW_RESULT_INVALID"
            )
        expected = active.role_queries
        if expected is None or len(expected) != 1:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_EXPECTATION_MISSING")
        query = payload.get("query")
        selected_text = payload.get("selected_text")
        if query != expected[0] or selected_text != expected[0]:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_TEXT_DRIFT")
        route = payload.get("route")
        if route != "/profile/resume/professional_role":
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_ROUTE_INVALID")
        exact_label_count = self._bounded_count(payload.get("exact_label_count"))
        exact_match_count = self._bounded_count(payload.get("exact_match_count"))
        if exact_match_count != 1:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERY_EXACT_MATCH_UNPROVEN")
        selected_radio_data_qa = self._optional_text(
            payload.get("selected_radio_data_qa"),
            "APP_RESUME_CREATE_ROLE_RADIO_QA_INVALID",
        )
        network_observation_mode = payload.get("network_observation_mode")
        if network_observation_mode not in {"COMBINED_PREVIEW", "PHASED_PREVIEW"}:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_NETWORK_OBSERVATION_MODE_INVALID")
        selected_radio_checked = payload.get("selected_radio_checked")
        next_screen_present = payload.get("next_screen_present")
        next_screen_disabled = payload.get("next_screen_disabled")
        next_control_tag = self._optional_text(
            payload.get("next_control_tag"),
            "APP_RESUME_CREATE_NEXT_CONTROL_TAG_INVALID",
        )
        next_control_type = self._optional_text(
            payload.get("next_control_type"),
            "APP_RESUME_CREATE_NEXT_CONTROL_TYPE_INVALID",
        )
        next_control_text = self._optional_text(
            payload.get("next_control_text"),
            "APP_RESUME_CREATE_NEXT_CONTROL_TEXT_INVALID",
        )
        next_control_form_present = payload.get("next_control_form_present")
        if type(next_control_form_present) is not bool:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_NEXT_CONTROL_FORM_PRESENT_INVALID")
        next_control_form_method = self._optional_text(
            payload.get("next_control_form_method"),
            "APP_RESUME_CREATE_NEXT_CONTROL_FORM_METHOD_INVALID",
        )
        next_control_form_action_path = self._optional_text(
            payload.get("next_control_form_action_path"),
            "APP_RESUME_CREATE_NEXT_CONTROL_FORM_ACTION_INVALID",
        )
        next_control_form_data_qa = self._optional_text(
            payload.get("next_control_form_data_qa"),
            "APP_RESUME_CREATE_NEXT_CONTROL_FORM_QA_INVALID",
        )
        if (
            selected_radio_checked is not True
            or next_screen_present is not True
            or type(next_screen_disabled) is not bool
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_UNPROVEN")

        def parse_requests(value: object) -> tuple[dict[str, object], ...]:
            if not isinstance(value, list) or len(value) > 200:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
            output: list[dict[str, object]] = []
            for item in value:
                if not isinstance(item, dict) or set(item) != {
                    "method",
                    "path",
                    "query_keys",
                }:
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
                method = item.get("method")
                path = item.get("path")
                if (
                    not isinstance(method, str)
                    or method not in {"POST", "PUT", "PATCH", "DELETE"}
                    or not isinstance(path, str)
                    or not path.startswith("/")
                    or len(path) > 500
                ):
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
                output.append(
                    {
                        "method": method,
                        "path": path,
                        "query_keys": list(
                            self._safe_tokens(
                                item.get("query_keys"),
                                "APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID",
                            )
                        ),
                    }
                )
            return tuple(output)

        return ResumeCreateRoleSelectionPreviewResult(
            request_id=active.request_id,
            state="RESUME_CREATE_ROLE_SELECTION_PREVIEWED",
            route=route,
            query=str(query),
            exact_label_count=exact_label_count,
            exact_match_count=exact_match_count,
            selected_text=str(selected_text),
            selected_radio_data_qa=selected_radio_data_qa,
            selected_radio_checked=True,
            next_screen_present=True,
            next_screen_disabled=bool(next_screen_disabled),
            next_control_tag=next_control_tag,
            next_control_type=next_control_type,
            next_control_text=next_control_text,
            next_control_form_present=next_control_form_present,
            next_control_form_method=next_control_form_method,
            next_control_form_action_path=next_control_form_action_path,
            next_control_form_data_qa=next_control_form_data_qa,
            open_non_get_requests=parse_requests(payload.get("open_non_get_requests")),
            query_non_get_requests=parse_requests(payload.get("query_non_get_requests")),
            selection_non_get_requests=parse_requests(payload.get("selection_non_get_requests")),
            network_observation_mode=str(network_observation_mode),
        )

    def _parse_category_query_results(self, value: object) -> tuple[dict[str, object], ...]:
        if not isinstance(value, list) or len(value) > 4:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_CATEGORY_PROBE_INVALID")
        output: list[dict[str, object]] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, dict) or set(item) - {"diagnostics"} != {
                "query",
                "all_data_qa_tokens",
                "interactive_controls",
            }:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_CATEGORY_PROBE_INVALID")
            query = item.get("query")
            if not isinstance(query, str) or len(query) > 120 or query in seen:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_CATEGORY_PROBE_INVALID")
            diagnostics = item.get("diagnostics", [])
            if (
                not isinstance(diagnostics, list)
                or len(diagnostics) > 40
                or any(
                    not isinstance(value, str)
                    or len(value) > 240
                    or re.fullmatch(r"[A-Za-z0-9_:. -]+", value) is None
                    for value in diagnostics
                )
            ):
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_CATEGORY_PROBE_INVALID")
            seen.add(query)
            output.append(
                {
                    "query": query,
                    "diagnostics": list(diagnostics),
                    "all_data_qa_tokens": list(
                        self._safe_tokens(
                            item.get("all_data_qa_tokens"),
                            "APP_RESUME_CREATE_ROLE_CATEGORY_PROBE_INVALID",
                        )
                    ),
                    "interactive_controls": [
                        dict(control)
                        for control in self._interactive_controls(item.get("interactive_controls"))
                    ],
                }
            )
        return tuple(output)

    def _parse_resume_create_role_commit_no_advance(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ResumeCreateRoleCommitNoAdvanceResult:
        expected = active.role_queries
        if expected is None or len(expected) != 1:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_EXPECTATION_MISSING")
        query = payload.get("query")
        selected_text = payload.get("selected_text")
        if query != expected[0] or selected_text != expected[0]:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_TEXT_DRIFT")
        if payload.get("previous_route") != "/profile/resume/professional_role":
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_ROUTE_INVALID")
        advance_error_code = payload.get("advance_error_code")
        if (
            not isinstance(advance_error_code, str)
            or _ERROR_CODE.fullmatch(advance_error_code) is None
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_DIAGNOSTIC_INVALID")

        raw_trace = payload.get("event_trace")
        if not isinstance(raw_trace, list) or len(raw_trace) > 100:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_TRACE_INVALID")
        trace: list[dict[str, object]] = []
        allowed_trace_keys = {
            "kind",
            "type",
            "is_trusted",
            "target_tag",
            "target_type",
            "target_data_qa",
            "target_checked",
            "key",
            "code",
            "active_data_qa",
        }
        for item in raw_trace:
            if not isinstance(item, dict) or set(item) != allowed_trace_keys:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_TRACE_INVALID")
            if item.get("kind") not in {"ROLE_CONTROL", "NEXT_BUTTON"}:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_TRACE_INVALID")
            if item.get("type") not in {
                "focusin",
                "keydown",
                "keyup",
                "pointerdown",
                "pointerup",
                "mousedown",
                "mouseup",
                "click",
                "input",
                "change",
            }:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_TRACE_INVALID")
            if type(item.get("is_trusted")) is not bool:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_TRACE_INVALID")
            clean = dict(item)
            for key in (
                "target_tag",
                "target_type",
                "target_data_qa",
                "key",
                "code",
                "active_data_qa",
            ):
                value = clean.get(key)
                if value is not None and (
                    not isinstance(value, str) or not value or len(value) > 200
                ):
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_TRACE_INVALID")
            checked = clean.get("target_checked")
            if checked is not None and type(checked) is not bool:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_TRACE_INVALID")
            trace.append(clean)

        def parse_requests(value: object) -> tuple[dict[str, object], ...]:
            if not isinstance(value, list) or len(value) > 200:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
            output: list[dict[str, object]] = []
            for item in value:
                if not isinstance(item, dict) or set(item) != {"method", "path", "query_keys"}:
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
                method = item.get("method")
                path = item.get("path")
                if (
                    not isinstance(method, str)
                    or method not in {"POST", "PUT", "PATCH", "DELETE"}
                    or not isinstance(path, str)
                    or not path.startswith("/")
                    or len(path) > 500
                ):
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
                output.append(
                    {
                        "method": method,
                        "path": path,
                        "query_keys": list(
                            self._safe_tokens(
                                item.get("query_keys"),
                                "APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID",
                            )
                        ),
                    }
                )
            return tuple(output)

        current_route = payload.get("current_route")
        if current_route is not None and (
            not isinstance(current_route, str)
            or not current_route.startswith("/profile/resume/")
            or len(current_route) > 500
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_DIAGNOSTIC_INVALID")

        return ResumeCreateRoleCommitNoAdvanceResult(
            request_id=active.request_id,
            state="RESUME_CREATE_ROLE_COMMIT_NO_ADVANCE",
            query=str(query),
            selected_text=str(selected_text),
            selected_radio_data_qa=self._optional_text(
                payload.get("selected_radio_data_qa"),
                "APP_RESUME_CREATE_ROLE_RADIO_QA_INVALID",
            ),
            previous_route="/profile/resume/professional_role",
            advance_error_code=advance_error_code,
            event_trace=tuple(trace),
            trace_role_checked=self._optional_bool(
                payload.get("trace_role_checked"),
                "APP_RESUME_CREATE_ROLE_COMMIT_DIAGNOSTIC_INVALID",
            ),
            trace_next_disabled=self._optional_bool(
                payload.get("trace_next_disabled"),
                "APP_RESUME_CREATE_ROLE_COMMIT_DIAGNOSTIC_INVALID",
            ),
            category_probe_state=self._optional_text(
                payload.get("category_probe_state"),
                "APP_RESUME_CREATE_ROLE_CATEGORY_PROBE_INVALID",
            ),
            category_query_results=self._parse_category_query_results(
                payload.get("category_query_results")
            ),
            current_route=current_route,
            current_network_diagnostic=self._safe_tokens(
                payload.get("current_network_diagnostic", []),
                "APP_RESUME_CREATE_DIAGNOSTIC_INVALID",
            ),
            current_headings=self._safe_text_list(
                payload.get("current_headings", []),
                "APP_RESUME_CREATE_HEADINGS_INVALID",
                max_items=20,
                max_length=2000,
            ),
            current_all_qa_tokens=self._safe_tokens(
                payload.get("current_all_data_qa_tokens"),
                "APP_RESUME_CREATE_ALL_QA_TOKENS_INVALID",
            ),
            current_interactive_controls=self._interactive_controls(
                payload.get("current_interactive_controls")
            ),
            open_non_get_requests=parse_requests(payload.get("open_non_get_requests")),
            query_non_get_requests=parse_requests(payload.get("query_non_get_requests")),
            selection_non_get_requests=parse_requests(payload.get("selection_non_get_requests")),
            commit_non_get_requests=parse_requests(payload.get("commit_non_get_requests")),
        )

    def _parse_resume_create_role_commit(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ResumeCreateRoleCommitResult:
        if (
            payload.get("action") != "resume_create_role_committed"
            or payload.get("state") != "RESUME_CREATE_ROLE_COMMITTED"
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_RESULT_INVALID")
        expected = active.role_queries
        if expected is None or len(expected) != 1:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_EXPECTATION_MISSING")
        query = payload.get("query")
        selected_text = payload.get("selected_text")
        if query != expected[0] or selected_text != expected[0]:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_SELECTION_TEXT_DRIFT")
        previous_route = payload.get("previous_route")
        next_route = payload.get("next_route")
        if (
            previous_route != "/profile/resume/professional_role"
            or not isinstance(next_route, str)
            or not next_route.startswith("/profile/resume/")
            or next_route == previous_route
            or len(next_route) > 500
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_ROUTE_INVALID")
        selected_radio_data_qa = self._optional_text(
            payload.get("selected_radio_data_qa"),
            "APP_RESUME_CREATE_ROLE_RADIO_QA_INVALID",
        )
        next_navigation_query_keys = self._safe_tokens(
            payload.get("next_navigation_query_keys"),
            "APP_RESUME_CREATE_QUERY_KEYS_INVALID",
        )
        next_headings = self._safe_text_list(
            payload.get("next_headings"),
            "APP_RESUME_CREATE_HEADINGS_INVALID",
            max_items=20,
        )
        next_all_qa_tokens = self._safe_tokens(
            payload.get("next_all_data_qa_tokens"),
            "APP_RESUME_CREATE_ALL_QA_TOKENS_INVALID",
        )
        next_interactive_controls = self._interactive_controls(
            payload.get("next_interactive_controls")
        )

        def parse_requests(value: object) -> tuple[dict[str, object], ...]:
            if not isinstance(value, list) or len(value) > 200:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
            output: list[dict[str, object]] = []
            for item in value:
                if not isinstance(item, dict) or set(item) != {
                    "method",
                    "path",
                    "query_keys",
                }:
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
                method = item.get("method")
                path = item.get("path")
                if (
                    not isinstance(method, str)
                    or method not in {"POST", "PUT", "PATCH", "DELETE"}
                    or not isinstance(path, str)
                    or not path.startswith("/")
                    or len(path) > 500
                ):
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
                output.append(
                    {
                        "method": method,
                        "path": path,
                        "query_keys": list(
                            self._safe_tokens(
                                item.get("query_keys"),
                                "APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID",
                            )
                        ),
                    }
                )
            return tuple(output)

        return ResumeCreateRoleCommitResult(
            request_id=active.request_id,
            state="RESUME_CREATE_ROLE_COMMITTED",
            query=str(query),
            selected_text=str(selected_text),
            selected_radio_data_qa=selected_radio_data_qa,
            previous_route=str(previous_route),
            next_route=next_route,
            next_navigation_query_keys=next_navigation_query_keys,
            next_headings=next_headings,
            next_all_qa_tokens=next_all_qa_tokens,
            next_interactive_controls=next_interactive_controls,
            open_non_get_requests=parse_requests(payload.get("open_non_get_requests")),
            query_non_get_requests=parse_requests(payload.get("query_non_get_requests")),
            selection_non_get_requests=parse_requests(payload.get("selection_non_get_requests")),
            commit_non_get_requests=parse_requests(payload.get("commit_non_get_requests")),
        )

    def _parse_resume_create_role_queries(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ResumeCreateRoleQueriesResult:
        if (
            payload.get("action") != "resume_create_role_queries_inspected"
            or payload.get("state") != "RESUME_CREATE_ROLE_QUERIES_INSPECTED"
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERIES_RESULT_STATE_INVALID")
        route = payload.get("route")
        if route != "/profile/resume/professional_role":
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERIES_ROUTE_INVALID")
        expected = active.role_queries
        if expected is None:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERIES_EXPECTATION_MISSING")
        raw_results = payload.get("query_results")
        if not isinstance(raw_results, list) or len(raw_results) != len(expected):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERY_RESULTS_INVALID")
        results: list[dict[str, object]] = []
        for index, item in enumerate(raw_results):
            if not isinstance(item, dict) or set(item) != {
                "query",
                "all_data_qa_tokens",
                "interactive_controls",
            }:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERY_RESULTS_INVALID")
            query = item.get("query")
            if query != expected[index]:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERY_ORDER_DRIFT")
            qa_tokens = list(
                self._safe_tokens(
                    item.get("all_data_qa_tokens"),
                    "APP_RESUME_CREATE_ALL_QA_TOKENS_INVALID",
                )
            )
            controls = [
                dict(value)
                for value in self._interactive_controls(item.get("interactive_controls"))
            ]
            results.append(
                {
                    "query": query,
                    "all_data_qa_tokens": qa_tokens,
                    "interactive_controls": controls,
                }
            )
        raw_requests = payload.get("non_get_requests")
        if not isinstance(raw_requests, list) or len(raw_requests) > 80:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
        requests: list[dict[str, object]] = []
        for item in raw_requests:
            if not isinstance(item, dict) or set(item) != {
                "method",
                "path",
                "query_keys",
            }:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
            method = item.get("method")
            path = item.get("path")
            if (
                not isinstance(method, str)
                or method not in {"POST", "PUT", "PATCH", "DELETE"}
                or not isinstance(path, str)
                or not path.startswith("/")
                or len(path) > 500
            ):
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID")
            requests.append(
                {
                    "method": method,
                    "path": path,
                    "query_keys": list(
                        self._safe_tokens(
                            item.get("query_keys"),
                            "APP_RESUME_CREATE_NON_GET_REQUESTS_INVALID",
                        )
                    ),
                }
            )
        return ResumeCreateRoleQueriesResult(
            request_id=active.request_id,
            state="RESUME_CREATE_ROLE_QUERIES_INSPECTED",
            route=route,
            query_results=tuple(results),
            non_get_requests=tuple(requests),
        )

    def _parse_resume_create_navigation(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ResumeCreateNavigationResult:
        route = payload.get("route")
        if not isinstance(route, str) or not route.startswith("/") or len(route) > 500:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_NAVIGATION_INVALID")
        navigation_query_keys = self._safe_tokens(
            payload.get("navigation_query_keys"),
            "APP_RESUME_CREATE_QUERY_KEYS_INVALID",
        )
        return ResumeCreateNavigationResult(
            request_id=active.request_id,
            state="RESUME_CREATE_NAVIGATION_OBSERVED",
            route=route,
            navigation_query_keys=navigation_query_keys,
        )

    def _parse_resume_create_inspect(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> ResumeCreateInspectResult:
        if (
            payload.get("action") != "resume_create_inspected"
            or payload.get("state") != "RESUME_CREATE_INSPECTED"
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_RESULT_STATE_INVALID")
        route = payload.get("route")
        if not (
            (
                route == "/applicant/profile/me"
                and active.action in {"inspect_issue130_source_copy_menu", "semantic_inspect_draft_delete"}
            )
            or (
                active.action == "write_issue130_canonical_title"
                and route
                in {"/resume/edit/{canonical_resume}/position", "/resume/{canonical_resume}"}
            )
            or (
                active.action == "write_issue130_opp0119_title"
                and route in {"/resume/edit/{opp0119_fork}/position", "/resume/{opp0119_fork}"}
            )
            or (
                active.action == "write_batch_exact_title"
                and route in {"/resume/edit/{batch_fork}/position", "/resume/{batch_fork}"}
            )
        ):
            if (
                active.action in {"advance_issue130_verified_draft", "advance_batch_verified_fork"}
                and isinstance(route, str)
                and route.startswith("/profile/resume/")
            ):
                pass
            elif route not in {
                "/applicant/resumes/new",
                "/profile/resume/professional_role",
            }:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROUTE_MISMATCH")
        navigation_query_mode = payload.get("navigation_query_mode")
        if navigation_query_mode not in {
            "EXACT_TRACKING_QUERY",
            "CANONICAL_NO_QUERY",
            "CANONICAL_QUERY_VARIANT",
        }:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_QUERY_MODE_INVALID")
        navigation_query_keys = self._safe_tokens(
            payload.get("navigation_query_keys"),
            "APP_RESUME_CREATE_QUERY_KEYS_INVALID",
        )
        form_count = self._bounded_count(payload.get("form_count"))
        raw_forms = payload.get("forms")
        if not isinstance(raw_forms, list) or len(raw_forms) > 20:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_FORMS_INVALID")
        forms: list[tuple[str, str]] = []
        for item in raw_forms:
            if not isinstance(item, dict):
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_FORMS_INVALID")
            method = item.get("method")
            action = item.get("action")
            if method not in {"GET", "POST"} or not isinstance(action, str) or len(action) > 500:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_FORMS_INVALID")
            forms.append((method, action))
        if form_count != len(forms):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_FORM_COUNT_DRIFT")
        control_names = self._safe_tokens(
            payload.get("control_names"), "APP_RESUME_CREATE_CONTROL_NAMES_INVALID"
        )
        qa_tokens = self._safe_tokens(
            payload.get("relevant_data_qa_tokens"), "APP_RESUME_CREATE_QA_TOKENS_INVALID"
        )
        all_qa_tokens = self._safe_tokens(
            payload.get("all_data_qa_tokens"), "APP_RESUME_CREATE_ALL_QA_TOKENS_INVALID"
        )
        headings = self._safe_text_list(
            payload.get("headings"), "APP_RESUME_CREATE_HEADINGS_INVALID", max_items=20
        )
        interactive_controls = self._interactive_controls(payload.get("interactive_controls"))
        if (
            form_count
            + len(control_names)
            + len(qa_tokens)
            + len(all_qa_tokens)
            + len(headings)
            + len(interactive_controls)
            == 0
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_EVIDENCE_EMPTY")
        return ResumeCreateInspectResult(
            request_id=active.request_id,
            state="RESUME_CREATE_INSPECTED",
            route=route,
            navigation_query_mode=str(navigation_query_mode),
            navigation_query_keys=navigation_query_keys,
            form_count=form_count,
            forms=tuple(forms),
            control_names=control_names,
            qa_tokens=qa_tokens,
            all_qa_tokens=all_qa_tokens,
            headings=headings,
            interactive_controls=interactive_controls,
            validation_messages=self._safe_text_list(
                payload.get("validation_messages", []),
                "APP_CANONICAL_VALIDATION_INVALID",
                max_items=12,
            ),
        )

    def _parse_binding(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> TargetBindingResult:
        if payload.get("action") != "bound" or payload.get("state") != "TARGET_BOUND_EXACT":
            raise HHApplicationSurfaceError("APP_TARGET_BINDING_UNPROVEN")
        if payload.get("vacancy_id") != active.vacancy_id:
            raise HHApplicationSurfaceError("APP_RESULT_VACANCY_MISMATCH")
        if payload.get("target_fingerprint") != active.target_fingerprint:
            raise HHApplicationSurfaceError("APP_RESULT_TARGET_MISMATCH")
        assert active.target_fingerprint is not None
        assert active.submission_id is not None
        state = self._server_state(payload)
        target = self._assert_healthy_server_state(
            state, target_fingerprint=active.target_fingerprint
        )
        server_state = payload.get("server_state")
        assert isinstance(server_state, dict)
        used_server_resumes = self._resume_ids(
            server_state.get("used_complete_resume_ids", []),
            "APP_USED_SERVER_RESUMES_INVALID",
        )
        if not set(used_server_resumes).issubset(set(state[4])):
            raise HHApplicationSurfaceError("APP_USED_RESUME_NOT_COMPLETE")
        if target in used_server_resumes:
            raise HHApplicationSurfaceError("APP_TARGET_ALREADY_USED")
        bound = payload.get("bound_resume_id")
        if not isinstance(bound, str) or _RESUME_ID.fullmatch(bound) is None:
            raise HHApplicationSurfaceError("APP_BOUND_RESUME_INVALID")
        if bound != target or _fingerprint(bound) != active.target_fingerprint:
            raise HHApplicationSurfaceError("APP_BOUND_RESUME_TARGET_MISMATCH")
        outbound = self._resume_ids(
            payload.get("outbound_resume_ids"), "APP_OUTBOUND_RESUMES_INVALID"
        )
        if outbound != (bound,):
            raise HHApplicationSurfaceError("APP_OUTBOUND_BINDING_NOT_EXACT")
        binding_representation = payload.get("binding_representation")
        if binding_representation not in {
            "DIRECT_EXACT_CONTROL",
            "EXACT_ID_STATEFUL_COMPONENT_CONTROL",
        }:
            raise HHApplicationSurfaceError("APP_BINDING_REPRESENTATION_INVALID")
        pre_identity = payload.get("pre_server_state_identity")
        proof_identity = payload.get("proof_server_state_identity")
        if (
            not isinstance(pre_identity, str)
            or not _FINGERPRINT.fullmatch(pre_identity)
            or proof_identity != pre_identity
        ):
            raise HHApplicationSurfaceError("APP_BINDING_STATE_DRIFT")
        page_token = payload.get("page_token")
        if not isinstance(page_token, str) or _PAGE_TOKEN.fullmatch(page_token) is None:
            raise HHApplicationSurfaceError("APP_PAGE_TOKEN_INVALID")
        material = payload.get("target_resume_material")
        if not isinstance(material, dict) or not material:
            raise HHApplicationSurfaceError("APP_TARGET_MATERIAL_INVALID")
        target_material = json.dumps(
            material, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        if len(target_material) > MAX_JSON_BYTES:
            raise HHApplicationSurfaceError("APP_TARGET_MATERIAL_TOO_LARGE")
        source_revision_id = self._optional_text(
            payload.get("source_revision_id"), "APP_SOURCE_REVISION_INVALID"
        )
        cover_state = payload.get("cover_state")
        cover_sha256 = payload.get("cover_sha256")
        if payload.get("cover_required") is not active.cover_required:
            raise HHApplicationSurfaceError("APP_COVER_REQUIRED_BINDING_DRIFT")
        if active.cover_required:
            if active.cover_text is None:
                raise HHApplicationSurfaceError("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE")
            if cover_state != "BOUND_EXACT" or cover_sha256 != _cover_fingerprint(
                active.cover_text
            ):
                raise HHApplicationSurfaceError("APP_COVER_BINDING_INVALID")
        elif cover_state != "N/A" or cover_sha256 is not None:
            raise HHApplicationSurfaceError("APP_COVER_BINDING_INVALID")
        submit_control_count = self._bounded_count(payload.get("submit_control_count"))
        if submit_control_count != 1:
            raise HHApplicationSurfaceError("APP_SUBMIT_CONTROL_AMBIGUOUS")
        return TargetBindingResult(
            request_id=active.request_id,
            state="TARGET_BOUND_EXACT",
            vacancy_id=active.vacancy_id,
            target_fingerprint=active.target_fingerprint,
            submission_id=active.submission_id,
            page_token=page_token,
            bound_resume_id=bound,
            binding_representation=str(binding_representation),
            target_material=target_material,
            source_revision_id=source_revision_id,
            cover_state=str(cover_state),
            cover_sha256=cover_sha256 if isinstance(cover_sha256, str) else None,
            cover_required=active.cover_required,
            submit_control_count=submit_control_count,
            server_state_identity=pre_identity,
        )

    def _parse_reconciliation(
        self, payload: dict[str, object], active: _ActiveCommand
    ) -> SubmissionReconciliationResult:
        allowed = {
            "SUBMITTED_CONFIRMED",
            "NOT_SUBMITTED_CONFIRMED",
            "SUBMISSION_STATE_AMBIGUOUS",
        }
        state = payload.get("state")
        if payload.get("action") != "reconciled" or state not in allowed:
            raise HHApplicationSurfaceError("APP_RECONCILIATION_STATE_INVALID")
        if payload.get("vacancy_id") != active.vacancy_id:
            raise HHApplicationSurfaceError("APP_RESULT_VACANCY_MISMATCH")
        if payload.get("target_fingerprint") != active.target_fingerprint:
            raise HHApplicationSurfaceError("APP_RESULT_TARGET_MISMATCH")
        if payload.get("submission_id") != active.submission_id:
            raise HHApplicationSurfaceError("APP_RESULT_SUBMISSION_MISMATCH")
        if payload.get("page_token") != active.page_token:
            raise HHApplicationSurfaceError("APP_RESULT_PAGE_MISMATCH")
        dispatch_attempted = payload.get("dispatch_attempted")
        if dispatch_attempted is not True:
            raise HHApplicationSurfaceError("APP_DISPATCH_PROOF_INVALID")
        already_applied = self._optional_bool(
            payload.get("already_applied"), "APP_ALREADY_APPLIED_INVALID"
        )
        target_used = self._optional_bool(payload.get("target_used"), "APP_TARGET_USED_INVALID")
        if (
            state == "SUBMITTED_CONFIRMED"
            and already_applied is not True
            and target_used is not True
        ):
            raise HHApplicationSurfaceError("APP_SUBMISSION_CONFIRMATION_UNPROVEN")
        return SubmissionReconciliationResult(
            request_id=active.request_id,
            state=str(state),
            vacancy_id=active.vacancy_id,
            target_fingerprint=str(active.target_fingerprint),
            submission_id=str(active.submission_id),
            dispatch_attempted=True,
            already_applied=already_applied,
            target_used=target_used,
        )

    @staticmethod
    def _resume_ids(value: object, code: str) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) > 20:
            raise HHApplicationSurfaceError(code)
        output: list[str] = []
        for item in value:
            if not isinstance(item, str) or _RESUME_ID.fullmatch(item) is None:
                raise HHApplicationSurfaceError(code)
            output.append(item)
        if len(output) != len(set(output)):
            raise HHApplicationSurfaceError(code)
        return tuple(output)

    @staticmethod
    def _labels(value: object, expected_count: int) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) != expected_count:
            raise HHApplicationSurfaceError("APP_CANDIDATE_LABELS_INVALID")
        output: list[str] = []
        for item in value:
            if not isinstance(item, str) or len(item) > 300:
                raise HHApplicationSurfaceError("APP_CANDIDATE_LABELS_INVALID")
            output.append(item)
        return tuple(output)

    @staticmethod
    def _bounded_count(value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
            raise HHApplicationSurfaceError("APP_CONTROL_COUNT_INVALID")
        return value

    @staticmethod
    def _optional_text(value: object, code: str) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise HHApplicationSurfaceError(code)
        normalized = " ".join(value.split())
        if not normalized or len(normalized) > 2000:
            raise HHApplicationSurfaceError(code)
        return normalized

    @staticmethod
    def _optional_count(value: object) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
            raise HHApplicationSurfaceError("APP_OPTIONAL_COUNT_INVALID")
        return value

    @staticmethod
    def _optional_bool(value: object, code: str) -> bool | None:
        if value is None:
            return None
        if not isinstance(value, bool):
            raise HHApplicationSurfaceError(code)
        return value

    @staticmethod
    def _safe_text_list(
        value: object,
        code: str,
        *,
        max_items: int = 200,
        max_length: int = 500,
    ) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) > max_items:
            raise HHApplicationSurfaceError(code)
        output: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item or len(item) > max_length:
                raise HHApplicationSurfaceError(code)
            output.append(item)
        return tuple(output)

    @classmethod
    def _interactive_controls(cls, value: object) -> tuple[dict[str, object], ...]:
        if not isinstance(value, list) or len(value) > 80:
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_INTERACTIVES_INVALID")
        output: list[dict[str, object]] = []
        allowed_keys = {
            "tag",
            "role",
            "type",
            "data_qa",
            "name",
            "id",
            "aria_label",
            "placeholder",
            "text",
            "href_path",
            "href_query_keys",
        }
        for item in value:
            if not isinstance(item, dict) or set(item) != allowed_keys:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_INTERACTIVES_INVALID")
            clean: dict[str, object] = {}
            for key in (
                "tag",
                "role",
                "type",
                "data_qa",
                "name",
                "id",
                "aria_label",
                "placeholder",
                "text",
                "href_path",
            ):
                raw = item.get(key)
                if raw is not None and (not isinstance(raw, str) or not raw or len(raw) > 500):
                    raise HHApplicationSurfaceError("APP_RESUME_CREATE_INTERACTIVES_INVALID")
                clean[key] = raw
            tag = clean["tag"]
            if not isinstance(tag, str) or len(tag) > 40:
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_INTERACTIVES_INVALID")
            href_path = clean["href_path"]
            if href_path is not None and (
                not isinstance(href_path, str) or not href_path.startswith("/")
            ):
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_INTERACTIVES_INVALID")
            clean["href_query_keys"] = list(
                cls._safe_tokens(
                    item.get("href_query_keys"),
                    "APP_RESUME_CREATE_INTERACTIVES_INVALID",
                )
            )
            output.append(clean)
        return tuple(output)

    @staticmethod
    def _safe_tokens(value: object, code: str) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) > 200:
            raise HHApplicationSurfaceError(code)
        output: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item or len(item) > 200:
                raise HHApplicationSurfaceError(code)
            output.append(item)
        if len(output) != len(set(output)):
            raise HHApplicationSurfaceError(code)
        return tuple(output)

    @staticmethod
    def _qa_tokens(value: object) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) > 200:
            raise HHApplicationSurfaceError("APP_QA_TOKENS_INVALID")
        output: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item or len(item) > 200:
                raise HHApplicationSurfaceError("APP_QA_TOKENS_INVALID")
            output.append(item)
        return tuple(output)

    def fail_active(self, code: str) -> None:
        if _ERROR_CODE.fullmatch(code) is None:
            code = "APP_RESULT_REJECTED"
        with self._condition:
            active = self._active
            if active is not None:
                self._failures[active.request_id] = code
                self._active = None
                self._condition.notify_all()

    def wait_result(
        self, request_id: int, *, timeout_seconds: float
    ) -> (
        ApplicationInspectResult
        | ResumeCreateInspectResult
        | ResumeCreateRoleChooserResult
        | ResumeCreateRoleQueriesResult
        | ResumeCreateRoleSelectionMatchResult
        | ResumeCreateRoleSelectionPreviewResult
        | ResumeCreateRoleCommitResult
        | ResumeCreateNavigationResult
        | TargetBindingResult
        | SubmissionReconciliationResult
    ):
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            while request_id not in self._results and request_id not in self._failures:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if self._active is not None and self._active.request_id == request_id:
                        self._active = None
                    raise HHApplicationSurfaceError("APP_RESULT_TIMEOUT")
                self._condition.wait(timeout=remaining)
            if request_id in self._failures:
                raise HHApplicationSurfaceError(self._failures.pop(request_id))
            return self._results.pop(request_id)


def _handler_factory(
    coordinator: ApplicationCoordinator, port: int
) -> type[BaseHTTPRequestHandler]:
    expected_host = f"127.0.0.1:{port}"

    class Handler(BaseHTTPRequestHandler):
        server_version = "JobSearchOSApplication/1"
        sys_version = ""

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _authorized(self) -> bool:
            return (
                self.headers.get("Host") == expected_host
                and self.headers.get(_CONTRACT_HEADER) == _CONTRACT_VALUE
            )

        def _json_response(self, status: int, payload: dict[str, object]) -> None:
            raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _payload(self) -> dict[str, object]:
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length) if raw_length is not None else -1
            except ValueError as exc:
                raise HHApplicationSurfaceError("APP_LOOPBACK_LENGTH_INVALID") from exc
            if length < 0 or length > MAX_JSON_BYTES:
                raise HHApplicationSurfaceError("APP_LOOPBACK_BODY_TOO_LARGE")
            try:
                payload: Any = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise HHApplicationSurfaceError("APP_LOOPBACK_JSON_INVALID") from exc
            if not isinstance(payload, dict):
                raise HHApplicationSurfaceError("APP_LOOPBACK_JSON_INVALID")
            return payload

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json_response(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/application-command" or parsed.query:
                self._json_response(404, {"error": "not_found"})
                return
            try:
                command = coordinator.command(wait_seconds=COMMAND_WAIT_SECONDS)
            except HHApplicationSurfaceError:
                self._json_response(409, {"error": "rejected"})
                return
            self._json_response(200, command)

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json_response(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.query:
                self._json_response(404, {"error": "not_found"})
                return
            try:
                payload = self._payload()
                if parsed.path == "/application-page-ready":
                    coordinator.submit_ready(
                        extension_id=payload.get("extension_id"),
                        version=payload.get("version"),
                        contract=payload.get("contract"),
                    )
                elif parsed.path == "/application-result":
                    coordinator.submit_result(payload)
                else:
                    self._json_response(404, {"error": "not_found"})
                    return
            except HHApplicationSurfaceError as exc:
                if parsed.path == "/application-result":
                    coordinator.fail_active(exc.code)
                    self._json_response(200, {"action": "accepted"})
                    return
                self._json_response(409, {"error": "rejected"})
                return
            self._json_response(200, {"action": "accepted"})

    return Handler


class BrowserNativeApplicationSurface:
    def __init__(
        self,
        *,
        host: str = DEFAULT_LOOPBACK_HOST,
        port: int = APPLICATION_LOOPBACK_PORT,
        timeout_seconds: float = DEFAULT_CAPTURE_TIMEOUT_SECONDS,
        accepted_target_fingerprint: str | None = None,
        allowed_actions: frozenset[str] | None = None,
        runtime_launcher: Callable[[], str] | None = None,
    ) -> None:
        if host != DEFAULT_LOOPBACK_HOST:
            raise BrowserSpikeInputError("Application loopback host must be 127.0.0.1.")
        if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
            raise BrowserSpikeInputError("Application loopback port is outside allowed range.")
        self._timeout = _validate_timeout(timeout_seconds)
        self._port = port
        self._coordinator = ApplicationCoordinator(
            accepted_target_fingerprint=accepted_target_fingerprint,
            allowed_actions=allowed_actions,
        )
        self._runtime_launcher = runtime_launcher
        try:
            self._server = ThreadingHTTPServer(
                (host, port), _handler_factory(self._coordinator, port)
            )
        except OSError as exc:
            raise HHApplicationSurfaceError("APP_LOOPBACK_PORT_UNAVAILABLE") from exc
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="hh-application-surface-loopback",
            daemon=True,
        )
        self._started = False
        self._extension_id: str | None = None

    def __enter__(self) -> BrowserNativeApplicationSurface:
        self._thread.start()
        self._started = True
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        if self._started:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5.0)
            self._started = False

    def _launch_runtime(self) -> None:
        self._coordinator.reset_ready()
        extension_id = (self._runtime_launcher() if self._runtime_launcher
                        else launch_dedicated_chrome_application(port=self._port))
        self._coordinator.wait_ready(extension_id=extension_id)
        self._extension_id = extension_id

    def _ensure_runtime(self) -> None:
        if self._extension_id is None:
            self._launch_runtime()

    def commit_resume_create_role(
        self,
        *,
        query: str,
        url: str = RESUME_CREATE_URL,
    ) -> (
        ResumeCreateRoleCommitResult
        | ResumeCreateRoleCommitNoAdvanceResult
        | ResumeCreateNavigationResult
    ):
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_resume_create_role_commit(
            query=query,
            url=url,
        )
        self._ensure_runtime()
        try:
            result = self._coordinator.wait_result(
                request_id,
                timeout_seconds=self._timeout,
            )
        except HHApplicationSurfaceError as exc:
            if exc.code == "APP_RESULT_TIMEOUT":
                raise HHApplicationSurfaceError(
                    "APP_RESUME_CREATE_ROLE_COMMIT_RESULT_TIMEOUT"
                ) from exc
            raise
        if not isinstance(
            result,
            (
                ResumeCreateRoleCommitResult,
                ResumeCreateRoleCommitNoAdvanceResult,
                ResumeCreateNavigationResult,
            ),
        ):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_COMMIT_RESULT_INVALID")
        return result

    def inspect_resume_create_role_selection_preview(
        self,
        *,
        query: str,
        url: str = RESUME_CREATE_URL,
    ) -> (
        ResumeCreateRoleSelectionMatchResult
        | ResumeCreateRoleSelectionPreviewResult
        | ResumeCreateNavigationResult
    ):
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_resume_create_role_selection_preview(
            query=query,
            url=url,
        )
        self._ensure_runtime()
        try:
            result = self._coordinator.wait_result(
                request_id,
                timeout_seconds=self._timeout,
            )
        except HHApplicationSurfaceError as exc:
            if exc.code == "APP_RESULT_TIMEOUT":
                raise HHApplicationSurfaceError(
                    "APP_RESUME_CREATE_ROLE_SELECTION_RESULT_TIMEOUT"
                ) from exc
            raise
        if not isinstance(
            result,
            (
                ResumeCreateRoleSelectionMatchResult,
                ResumeCreateRoleSelectionPreviewResult,
                ResumeCreateNavigationResult,
            ),
        ):
            raise HHApplicationSurfaceError(
                "APP_RESUME_CREATE_ROLE_SELECTION_PREVIEW_RESULT_INVALID"
            )
        return result

    def inspect_resume_create_role_queries(
        self,
        *,
        queries: tuple[str, ...],
        url: str = RESUME_CREATE_URL,
    ) -> ResumeCreateRoleQueriesResult | ResumeCreateNavigationResult:
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_resume_create_role_queries(
            queries=queries,
            url=url,
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(
            request_id,
            timeout_seconds=self._timeout,
        )
        if not isinstance(result, (ResumeCreateRoleQueriesResult, ResumeCreateNavigationResult)):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_QUERIES_RESULT_STATE_INVALID")
        return result

    def inspect_resume_create_role_chooser(
        self, *, url: str = RESUME_CREATE_URL
    ) -> ResumeCreateRoleChooserResult | ResumeCreateNavigationResult:
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_resume_create_role_chooser(url=url)
        self._ensure_runtime()
        result = self._coordinator.wait_result(
            request_id,
            timeout_seconds=self._timeout,
        )
        if not isinstance(result, (ResumeCreateRoleChooserResult, ResumeCreateNavigationResult)):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_ROLE_CHOOSER_RESULT_STATE_INVALID")
        return result

    def write_issue130_canonical_title(self, *, url: str, title: str) -> ResumeCreateInspectResult:
        request_id = self._coordinator._begin(
            action="write_issue130_canonical_title", url=url, vacancy_id=None, role_queries=(title,)
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, ResumeCreateInspectResult):
            raise HHApplicationSurfaceError("APP_CANONICAL_TITLE_RESULT_INVALID")
        return result

    def commit_issue130_canonical_copy(self) -> Issue130CopyObservation:
        request_id = self._coordinator._begin(
            action="commit_issue130_canonical_copy",
            url="https://hh.ru/applicant/profile/me",
            vacancy_id=None,
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, Issue130CopyObservation):
            raise HHApplicationSurfaceError("APP_CLONE_RESULT_INVALID")
        return result

    def commit_issue130_opp0119_fork_copy(self) -> Issue130CopyObservation:
        request_id = self._coordinator._begin(
            action="commit_issue130_opp0119_fork_copy",
            url="https://hh.ru/applicant/profile/me",
            vacancy_id=None,
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, Issue130CopyObservation):
            raise HHApplicationSurfaceError("APP_OPP0119_FORK_COPY_RESULT_INVALID")
        return result

    def write_issue130_opp0119_title(
        self, *, url: str, title: str, target_fingerprint: str
    ) -> ResumeCreateInspectResult:
        request_id = self._coordinator._begin(
            action="write_issue130_opp0119_title",
            url=url,
            vacancy_id=None,
            target_fingerprint=target_fingerprint,
            role_queries=(title,),
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, ResumeCreateInspectResult):
            raise HHApplicationSurfaceError("APP_OPP0119_TITLE_RESULT_INVALID")
        return result

    def write_batch_exact_title(
        self, *, url: str, title: str, target_fingerprint: str
    ) -> ResumeCreateInspectResult:
        """Write ONLY the exact already-verified vacancy title to an owned fork."""
        request_id = self._coordinator._begin(
            action="write_batch_exact_title",
            url=url, vacancy_id=None,
            target_fingerprint=target_fingerprint,
            role_queries=(title,),
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, ResumeCreateInspectResult):
            raise HHApplicationSurfaceError("APP_BATCH_TITLE_RESULT_INVALID")
        return result

    def commit_verified_canonical_fork_copy(self) -> Issue130CopyObservation:
        """Generic strict copy: underlying verified #130 operation copies ONLY canonical base."""
        return self.commit_issue130_opp0119_fork_copy()

    def advance_batch_verified_fork(
        self, *, url: str, title: str, target_fingerprint: str, inspect_only: bool = True
    ) -> ResumeCreateInspectResult:
        request_id = self._coordinator._begin(
            action="advance_batch_verified_fork", url=url, vacancy_id=None,
            target_fingerprint=target_fingerprint,
            role_queries=("BATCH_INSPECT_FORK" if inspect_only else "BATCH_ADVANCE_FORK", title),
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, ResumeCreateInspectResult):
            raise HHApplicationSurfaceError("APP_BATCH_DRAFT_RESULT_INVALID")
        return result

    def inspect_semantic_unused_draft_delete(
        self, *, target_fingerprint: str, expected_title: str,
        open_dialog: bool = False,
        confirm_delete: bool = False,
    ) -> ResumeCreateInspectResult:
        """Inspect or, on exact user authorization, one-shot delete a draft.

        confirm_delete is destructive and requires independent HH readback.
        """
        request_id = self._coordinator._begin(
            action="semantic_inspect_draft_delete",
            url="https://hh.ru/applicant/profile/me",
            vacancy_id=None,
            target_fingerprint=target_fingerprint,
            role_queries=(
                "CONFIRM_DELETE" if confirm_delete else
                "OPEN_DIALOG" if open_dialog else "INSPECT",
                expected_title,
            ),
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, ResumeCreateInspectResult):
            raise HHApplicationSurfaceError("APP_SEMANTIC_DRAFT_RESULT_INVALID")
        return result

    def inspect_issue130_source_copy_menu(self) -> ResumeCreateInspectResult:
        request_id = self._coordinator._begin(
            action="inspect_issue130_source_copy_menu",
            url="https://hh.ru/applicant/profile/me",
            vacancy_id=None,
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, ResumeCreateInspectResult):
            raise HHApplicationSurfaceError("APP_CLONE_SOURCE_RESULT_INVALID")
        return result

    def advance_issue130_verified_draft(
        self, *, url: str, inspect_only: bool = True, is_fork: bool = False
    ) -> ResumeCreateInspectResult:
        request_id = self._coordinator._begin(
            action="advance_issue130_verified_draft",
            url=url,
            vacancy_id=None,
            role_queries=(
                ("INSPECT" if inspect_only else "ADVANCE") + ("_FORK" if is_fork else ""),
            ),
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, ResumeCreateInspectResult):
            raise HHApplicationSurfaceError("APP_CANONICAL_DRAFT_RESULT_INVALID")
        return result

    def inspect_resume_create(
        self, *, url: str = RESUME_CREATE_URL
    ) -> ResumeCreateInspectResult | ResumeCreateNavigationResult:
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_resume_create_inspect(url=url)
        self._ensure_runtime()
        try:
            result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        except HHApplicationSurfaceError as exc:
            if exc.code == "APP_RESULT_TIMEOUT":
                raise HHApplicationSurfaceError("APP_RESUME_CREATE_RESULT_TIMEOUT") from exc
            raise
        if not isinstance(result, (ResumeCreateInspectResult, ResumeCreateNavigationResult)):
            raise HHApplicationSurfaceError("APP_RESUME_CREATE_RESULT_STATE_INVALID")
        return result

    def prepare_vacancy_popup(self, *, vacancy_id: str, target_fingerprint: str,
                              expected_title: str, cover_text: str) -> PopupPreparationResult:
        """Select and prove an exact popup target/cover; never create a submit binding."""
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator._begin(
            action="prepare_vacancy_popup", url=f"https://hh.ru/vacancy/{vacancy_id}",
            vacancy_id=vacancy_id, target_fingerprint=target_fingerprint,
            cover_text=cover_text, cover_required=True, role_queries=(expected_title,))
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, PopupPreparationResult):
            raise HHApplicationSurfaceError("APP_POPUP_PREPARATION_UNPROVEN")
        return result

    def inspect_popup_cover_structure(
        self, *, vacancy_id: str, target_fingerprint: str, expected_title: str,
    ) -> VacancyPopupInspectResult:
        """Only opens popup and selects one exact resume; never binds letter or sends."""
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_popup_cover_inspect(
            vacancy_id=vacancy_id,
            target_fingerprint=target_fingerprint,
            expected_title=expected_title,
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, VacancyPopupInspectResult) or result.cover_probe is None:
            raise HHApplicationSurfaceError("APP_COVER_STRUCTURE_UNPROVEN")
        return result

    def inspect_vacancy_popup(self, *, vacancy_id: str) -> VacancyPopupInspectResult:
        """Read-only popup observation on a normal HH vacancy page; NO binding."""
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_popup_inspect(vacancy_id=vacancy_id)
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, VacancyPopupInspectResult):
            raise HHApplicationSurfaceError("APP_POPUP_RESULT_INVALID")
        return result

    def inspect_form(self, *, url: str, vacancy_id: str) -> ApplicationInspectResult:
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_inspect(url=url, vacancy_id=vacancy_id)
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, ApplicationInspectResult):
            raise HHApplicationSurfaceError("APP_RESULT_STATE_INVALID")
        return result

    def bind_target(
        self,
        *,
        url: str,
        vacancy_id: str,
        target_fingerprint: str,
        submission_id: str,
        cover_text: str | None = None,
        cover_required: bool = False,
    ) -> TargetBindingResult:
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_bind(
            url=url,
            vacancy_id=vacancy_id,
            target_fingerprint=target_fingerprint,
            submission_id=submission_id,
            cover_text=cover_text,
            cover_required=cover_required,
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, TargetBindingResult):
            raise HHApplicationSurfaceError("APP_TARGET_BINDING_UNPROVEN")
        return result

    def bind_popup_target(
        self, *, vacancy_id: str, target_fingerprint: str,
        submission_id: str, expected_title: str, cover_text: str,
    ) -> PopupBindingResult:
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_bind_popup(
            url=f"https://hh.ru/vacancy/{vacancy_id}",
            vacancy_id=vacancy_id,
            target_fingerprint=target_fingerprint,
            submission_id=submission_id,
            expected_title=expected_title,
            cover_text=cover_text,
        )
        self._ensure_runtime()
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, PopupBindingResult):
            raise HHApplicationSurfaceError("APP_POPUP_BINDING_UNPROVEN")
        return result

    def submit_once(
        self,
        *,
        url: str,
        vacancy_id: str,
        target_fingerprint: str,
        submission_id: str,
        snapshot_reference: str,
        cover_text: str | None = None,
    ) -> SubmissionReconciliationResult:
        if not self._started:
            raise HHApplicationSurfaceError("APP_CONTROLLER_NOT_RUNNING")
        if self._extension_id is None:
            raise HHApplicationSurfaceError("APP_SUBMIT_WITHOUT_BINDING_PROOF")
        request_id = self._coordinator.begin_submit(
            url=url,
            vacancy_id=vacancy_id,
            target_fingerprint=target_fingerprint,
            submission_id=submission_id,
            snapshot_reference=snapshot_reference,
            cover_text=cover_text,
        )
        result = self._coordinator.wait_result(request_id, timeout_seconds=self._timeout)
        if not isinstance(result, SubmissionReconciliationResult):
            raise HHApplicationSurfaceError("APP_RECONCILIATION_STATE_INVALID")
        return result


def _extension_source_root() -> Path:
    return (
        Path(__file__).resolve().parents[4]
        / "tools"
        / "hh_retrieval"
        / "browser_extension"
        / "phase15_native"
    )


def _application_source_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for name in APPLICATION_SOURCE_FILES:
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise HHApplicationSurfaceError("APP_EXTENSION_SOURCE_MISSING")
        raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    return digest.hexdigest()


def launch_dedicated_chrome_application(*, port: int = APPLICATION_LOOPBACK_PORT) -> str:
    if os.name != "nt":
        raise HHApplicationSurfaceError("APP_WINDOWS_REQUIRED")
    state_root = default_state_root()
    chrome = _find_chrome_executable(str(state_root.parent))
    profile = state_root.joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    profile.mkdir(parents=True, exist_ok=True)
    if profile.is_symlink():
        raise HHApplicationSurfaceError("APP_PROFILE_SYMLINK_REJECTED")
    profile_root = profile.resolve(strict=True)
    expected_root = _extension_source_root().resolve(strict=True)
    try:
        installed = _discover_m23_extension(profile_root, expected_source_root=expected_root)
    except BrowserSpikeTransportError as exc:
        raise HHApplicationSurfaceError("APP_EXTENSION_RUNTIME_UNAVAILABLE") from exc
    if _application_source_digest(installed.root) != _application_source_digest(expected_root):
        raise HHApplicationSurfaceError("APP_EXTENSION_SOURCE_NOT_CURRENT")

    wake_url = f"chrome-extension://{installed.extension_id}/{APPLICATION_WAKE_PAGE}"
    try:
        _restart_dedicated_chrome_headless(chrome, profile_root, wake_url)
    except (OSError, BrowserSpikeTransportError) as exc:
        raise HHApplicationSurfaceError("APP_CHROME_LAUNCH_FAILED") from exc
    return installed.extension_id


__all__ = [
    "ApplicationInspectResult",
    "VacancyPopupInspectResult",
    "ResumeCreateInspectResult",
    "ResumeCreateRoleChooserResult",
    "ResumeCreateRoleQueriesResult",
    "ResumeCreateRoleSelectionMatchResult",
    "ResumeCreateRoleSelectionPreviewResult",
    "ResumeCreateRoleCommitResult",
    "ResumeCreateRoleCommitNoAdvanceResult",
    "ResumeCreateNavigationResult",
    "ApplicationCoordinator",
    "BrowserNativeApplicationSurface",
    "HHApplicationSurfaceError",
    "SubmissionReconciliationResult",
    "TargetBindingResult",
    "launch_dedicated_chrome_application",
    "RESUME_CREATE_URL",
]
