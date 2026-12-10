from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urlparse

from hh_retrieval.phase15_browser_spike import BrowserCapture

from .hashing import stable_hash
from .hh_curl_inventory_probe import (
    INVENTORY_PATH as LEGACY_INVENTORY_PATH,
    MAX_SAMPLE_RESUMES,
    _discover_resume_ids,
    _extract_initial_state,
    _opaque_resume_ref,
    _require_authenticated_page,
)

M23_BROWSER_NATIVE_OBSERVATION_CONTRACT_REF = "hh-browser-native-resume-observation-v1"
M23_AUTHORIZATION_REF = (
    "research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_READ_ONLY_"
    "AUTHORIZATION_2026-09-15.md"
)
_M22_CONTRACT_REF = "current-hh-native-serialization-foundation-v1"
_EXPECTED_M22_REPORT_SHA256 = "938bdfbae748b824eb23667f3c2e7eb896c9135fc3608eeb433c921b1ac83cd7"
_INVENTORY_PATH = "/applicant/profile/me"
_INVENTORY_URL = "https://hh.ru" + _INVENTORY_PATH
_MAX_AUTHENTICATED_GETS = 8
_REPEATED_READ_DELAY_SECONDS = 1.0
_MAX_STRUCTURAL_VALUES = 10_000
_MAX_STRUCTURAL_DEPTH = 16
_SAFE_STRUCTURAL_VALUE = re.compile(r"^[A-Za-z0-9_.:/@{}\[\]-]{1,160}$")
_CAPTURE_VALUE_ATTRIBUTES = frozenset({"data-qa", "name", "role", "type", "itemprop"})


class BrowserNativeResumeObservationError(RuntimeError):
    """The authorized read-only HH resume observation stopped safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class BrowserGetOnlyCapture(Protocol):
    def capture(self, url: str) -> BrowserCapture: ...


class _StructureParser(HTMLParser):
    def __init__(self, *, resume_ids: Sequence[str]) -> None:
        super().__init__(convert_charrefs=True)
        self._resume_ids = tuple(resume_ids)
        self.tag_attribute_shapes: set[str] = set()
        self.structural_values: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        normalized_tag = tag.casefold()
        names = sorted(name.casefold() for name, _value in attrs)
        self.tag_attribute_shapes.add(normalized_tag + "|" + ",".join(names))
        for name, value in attrs:
            normalized_name = name.casefold()
            if normalized_name not in _CAPTURE_VALUE_ATTRIBUTES or not value:
                continue
            sanitized = _sanitize_structural_value(value, resume_ids=self._resume_ids)
            self.structural_values.add(normalized_name + "=" + sanitized)


def _sanitize_structural_value(value: str, *, resume_ids: Sequence[str]) -> str:
    sanitized = value.strip()
    for resume_id in resume_ids:
        sanitized = sanitized.replace(resume_id, "{resume_id}")
    if _SAFE_STRUCTURAL_VALUE.fullmatch(sanitized):
        return sanitized
    return "sha256:" + hashlib.sha256(sanitized.encode("utf-8")).hexdigest()


def _json_key_paths(value: object, *, resume_ids: Sequence[str]) -> tuple[str, ...]:
    found: set[str] = set()
    stack: list[tuple[str, object, int]] = [("$", value, 0)]
    while stack:
        prefix, current, depth = stack.pop()
        if depth > _MAX_STRUCTURAL_DEPTH:
            raise BrowserNativeResumeObservationError("STRUCTURAL_DEPTH_BUDGET_EXCEEDED")
        if isinstance(current, Mapping):
            for key, child in current.items():
                if not isinstance(key, str):
                    continue
                safe_key = _sanitize_structural_value(key, resume_ids=resume_ids)
                path = prefix + "." + safe_key
                found.add(path)
                if len(found) > _MAX_STRUCTURAL_VALUES:
                    raise BrowserNativeResumeObservationError("STRUCTURAL_KEY_BUDGET_EXCEEDED")
                stack.append((path, child, depth + 1))
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            path = prefix + "[]"
            found.add(path)
            if len(found) > _MAX_STRUCTURAL_VALUES:
                raise BrowserNativeResumeObservationError("STRUCTURAL_KEY_BUDGET_EXCEEDED")
            for child in current:
                stack.append((path, child, depth + 1))
    return tuple(sorted(found))


def _structural_observation(html: str, *, resume_ids: Sequence[str]) -> dict[str, object]:
    parser = _StructureParser(resume_ids=resume_ids)
    try:
        parser.feed(html)
        parser.close()
    except Exception as exc:
        raise BrowserNativeResumeObservationError("HTML_STRUCTURE_PARSE_FAILED") from exc
    if len(parser.tag_attribute_shapes) > _MAX_STRUCTURAL_VALUES:
        raise BrowserNativeResumeObservationError("STRUCTURAL_TAG_BUDGET_EXCEEDED")
    if len(parser.structural_values) > _MAX_STRUCTURAL_VALUES:
        raise BrowserNativeResumeObservationError("STRUCTURAL_VALUE_BUDGET_EXCEEDED")

    initial_state_text = _extract_initial_state(html)
    key_paths: tuple[str, ...] = ()
    initial_state_sha256: str | None = None
    if initial_state_text is not None:
        initial_state_sha256 = "sha256:" + hashlib.sha256(
            initial_state_text.encode("utf-8")
        ).hexdigest()
        try:
            initial_state = json.loads(initial_state_text)
        except json.JSONDecodeError as exc:
            raise BrowserNativeResumeObservationError("INITIAL_STATE_JSON_INVALID") from exc
        key_paths = _json_key_paths(initial_state, resume_ids=resume_ids)

    structure = {
        "tag_attribute_shapes": sorted(parser.tag_attribute_shapes),
        "structural_values": sorted(parser.structural_values),
        "initial_state_key_paths": list(key_paths),
    }
    return {
        "body_sha256": "sha256:" + hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "initial_state_present": initial_state_text is not None,
        "initial_state_sha256": initial_state_sha256,
        "structure_sha256": "sha256:" + stable_hash(structure),
        "structure": structure,
    }


def _validate_m22_report(report: Mapping[str, object], *, source_sha256: str) -> str:
    if source_sha256.casefold() != _EXPECTED_M22_REPORT_SHA256:
        raise BrowserNativeResumeObservationError("M23_SOURCE_M22_SHA256_INVALID")
    expected = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": _M22_CONTRACT_REF,
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "candidate_count": 39,
        "current_planning_ready_count": 38,
        "current_not_plannable_count": 1,
        "current_native_binding_ready_count": 38,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "ready_for_explicit_authorization_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }
    for name, value in expected.items():
        if report.get(name) != value:
            raise BrowserNativeResumeObservationError("M23_M22_" + name.upper() + "_INVALID")

    raw_items = report.get("items")
    if not isinstance(raw_items, list) or len(raw_items) != 39:
        raise BrowserNativeResumeObservationError("M23_M22_ITEMS_INVALID")
    bindings: list[tuple[str, str]] = []
    seen_opportunities: set[str] = set()
    seen_bindings: set[str] = set()
    not_plannable = 0
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            raise BrowserNativeResumeObservationError("M23_M22_ITEM_INVALID")
        opportunity_id = raw.get("opportunity_id")
        if not isinstance(opportunity_id, str) or not opportunity_id:
            raise BrowserNativeResumeObservationError("M23_M22_ITEM_ID_INVALID")
        if opportunity_id in seen_opportunities:
            raise BrowserNativeResumeObservationError(
                "M23_M22_DUPLICATE_OPPORTUNITY:" + opportunity_id
            )
        seen_opportunities.add(opportunity_id)
        binding = raw.get("current_native_evidence_binding_key")
        if binding is None:
            if (
                opportunity_id != "OPP-0037"
                or raw.get("current_native_binding_state")
                != "NOT_APPLICABLE_CURRENT_NOT_PLANNABLE"
                or raw.get("expected_content_hash") is not None
                or raw.get("native_content_identity_state") != "NOT_APPLICABLE_NO_CURRENT_PLAN"
            ):
                raise BrowserNativeResumeObservationError(
                    "M23_M22_NOT_PLANNABLE_STATE_INVALID:" + opportunity_id
                )
            not_plannable += 1
            continue
        if (
            not isinstance(binding, str)
            or re.fullmatch(r"[0-9a-f]{64}", binding) is None
            or raw.get("current_native_binding_state")
            != "BINDING_READY_NATIVE_IDENTITY_UNPROVEN"
            or raw.get("expected_content_hash") is not None
            or raw.get("native_content_identity_state") != "UNPROVEN"
        ):
            raise BrowserNativeResumeObservationError("M23_M22_BINDING_INVALID:" + opportunity_id)
        if binding in seen_bindings:
            raise BrowserNativeResumeObservationError("M23_M22_DUPLICATE_BINDING:" + opportunity_id)
        seen_bindings.add(binding)
        bindings.append((opportunity_id, binding))
    if len(bindings) != 38 or len(seen_opportunities) != 39 or not_plannable != 1:
        raise BrowserNativeResumeObservationError("M23_M22_BINDING_ACCOUNTING_INVALID")
    return "sha256:" + stable_hash(sorted(bindings))


def _require_exact_capture(capture: BrowserCapture, *, expected_path: str) -> str:
    if capture.status_code != 200:
        if capture.status_code == 401:
            raise BrowserNativeResumeObservationError("SESSION_INVALID")
        if capture.status_code == 403:
            raise BrowserNativeResumeObservationError("HTTP_403_CHALLENGE")
        if capture.status_code == 429:
            raise BrowserNativeResumeObservationError("RATE_LIMITED")
        raise BrowserNativeResumeObservationError("HTTP_STATUS_" + str(capture.status_code))
    parsed = urlparse(capture.final_url)
    if parsed.scheme.casefold() != "https" or (parsed.hostname or "").casefold() != "hh.ru":
        raise BrowserNativeResumeObservationError("RESPONSE_LEFT_HH_HOST")
    if parsed.query or parsed.fragment or parsed.username is not None or parsed.password is not None:
        raise BrowserNativeResumeObservationError("RESPONSE_URL_INVALID")
    final_path = parsed.path.rstrip("/") or "/"
    normalized_expected = expected_path.rstrip("/") or "/"
    if final_path != normalized_expected:
        if final_path.startswith("/account/login") or final_path.startswith("/account/captcha"):
            raise BrowserNativeResumeObservationError("SESSION_NOT_READY")
        raise BrowserNativeResumeObservationError("RESPONSE_PATH_MISMATCH")
    return capture.html


def _capture_authenticated(
    fetcher: BrowserGetOnlyCapture,
    *,
    url: str,
    path: str,
    require_inventory_marker: bool,
) -> str:
    capture = fetcher.capture(url)
    html = _require_exact_capture(capture, expected_path=path)
    authentication_validation_path = (
        LEGACY_INVENTORY_PATH if path == _INVENTORY_PATH else path
    )
    try:
        _require_authenticated_page(
            capture.status_code,
            path=authentication_validation_path,
            body=html,
            require_inventory_marker=require_inventory_marker,
        )
    except Exception as exc:
        code = getattr(exc, "code", type(exc).__name__)
        raise BrowserNativeResumeObservationError("AUTH_PAGE_INVALID:" + str(code)) from exc
    return html


def run_browser_native_resume_observation(
    m22_report: Mapping[str, object],
    *,
    source_m22_report_sha256: str,
    fetcher: BrowserGetOnlyCapture,
    sample_limit: int = MAX_SAMPLE_RESUMES,
    sleeper: Callable[[float], None] = time.sleep,
    run_key: bytes | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Collect bounded structural evidence from the user's own HH resumes with GET only.

    Raw HTML and raw resume identifiers stay in memory. The returned private packet contains
    hashes, opaque per-run resume references, and structural schema names only. It intentionally
    does not derive ``expected_content_hash`` or grant materialization/mutation authority.
    """

    if type(sample_limit) is not int or sample_limit < 1 or sample_limit > MAX_SAMPLE_RESUMES:
        raise BrowserNativeResumeObservationError("SAMPLE_LIMIT_INVALID")
    if run_key is not None and (not isinstance(run_key, bytes) or len(run_key) < 16):
        raise BrowserNativeResumeObservationError("RUN_KEY_INVALID")

    binding_set_sha256 = _validate_m22_report(
        m22_report,
        source_sha256=source_m22_report_sha256,
    )
    key = run_key if run_key is not None else secrets.token_bytes(32)

    inventory_reads: list[dict[str, object]] = []
    inventory_sets: list[tuple[str, ...]] = []
    request_count = 0
    for read_index in range(2):
        if read_index:
            sleeper(_REPEATED_READ_DELAY_SECONDS)
        html = _capture_authenticated(
            fetcher,
            url=_INVENTORY_URL,
            path=_INVENTORY_PATH,
            require_inventory_marker=True,
        )
        request_count += 1
        _assert_request_budget(request_count)
        resume_ids = _discover_resume_ids(html, expected_host="hh.ru")
        if not resume_ids:
            raise BrowserNativeResumeObservationError("INVENTORY_RESUME_ID_NOT_FOUND")
        inventory_sets.append(resume_ids)
        inventory_reads.append(_structural_observation(html, resume_ids=resume_ids))

    if inventory_sets[0] != inventory_sets[1]:
        raise BrowserNativeResumeObservationError("INVENTORY_IDENTITY_DRIFT")
    discovered_ids = inventory_sets[0]

    samples: list[dict[str, object]] = []
    stable_structure_count = 0
    for resume_id in discovered_ids[:sample_limit]:
        path = "/resume/" + resume_id
        url = "https://hh.ru" + path
        reads: list[dict[str, object]] = []
        for read_index in range(2):
            if read_index:
                sleeper(_REPEATED_READ_DELAY_SECONDS)
            html = _capture_authenticated(
                fetcher,
                url=url,
                path=path,
                require_inventory_marker=False,
            )
            request_count += 1
            _assert_request_budget(request_count)
            reads.append(_structural_observation(html, resume_ids=discovered_ids))
        structure_equal = reads[0]["structure_sha256"] == reads[1]["structure_sha256"]
        if structure_equal:
            stable_structure_count += 1
        samples.append(
            {
                "resume_ref": _opaque_resume_ref(resume_id, key=key),
                "reads": reads,
                "body_equal": reads[0]["body_sha256"] == reads[1]["body_sha256"],
                "initial_state_equal": (
                    reads[0]["initial_state_sha256"] == reads[1]["initial_state_sha256"]
                ),
                "structure_equal": structure_equal,
            }
        )

    if not samples:
        raise BrowserNativeResumeObservationError("NO_RESUME_SAMPLE")
    if stable_structure_count != len(samples):
        raise BrowserNativeResumeObservationError("RESUME_STRUCTURE_DRIFT")

    private_packet: dict[str, object] = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M23_BROWSER_NATIVE_OBSERVATION_CONTRACT_REF,
        "authorization_ref": M23_AUTHORIZATION_REF,
        "source_m22_report_sha256": source_m22_report_sha256.casefold(),
        "m22_native_binding_set_sha256": binding_set_sha256,
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY",
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "local_loopback_result_methods": ["POST"],
        "discovered_resume_count": len(discovered_ids),
        "sampled_resume_count": len(samples),
        "authenticated_get_count": request_count,
        "stable_structure_count": stable_structure_count,
        "raw_html_persisted_count": 0,
        "raw_resume_id_persisted_count": 0,
        "inventory_reads": inventory_reads,
        "samples": samples,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }
    safe_report: dict[str, object] = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M23_BROWSER_NATIVE_OBSERVATION_CONTRACT_REF,
        "authorization_ref": M23_AUTHORIZATION_REF,
        "source_m22_report_sha256": source_m22_report_sha256.casefold(),
        "m22_native_binding_set_sha256": binding_set_sha256,
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY",
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "local_loopback_result_methods": ["POST"],
        "candidate_count": 39,
        "current_native_binding_ready_count": 38,
        "discovered_resume_count": len(discovered_ids),
        "sampled_resume_count": len(samples),
        "authenticated_get_count": request_count,
        "stable_structure_count": stable_structure_count,
        "raw_html_persisted_count": 0,
        "raw_resume_id_persisted_count": 0,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "ready_for_explicit_authorization_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }
    return safe_report, private_packet


def stopped_safe_report(code: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "STOPPED_SAFE",
        "source_contract_ref": M23_BROWSER_NATIVE_OBSERVATION_CONTRACT_REF,
        "authorization_ref": M23_AUTHORIZATION_REF,
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY",
        "error": code,
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "raw_html_persisted_count": 0,
        "raw_resume_id_persisted_count": 0,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }


def _assert_request_budget(count: int) -> None:
    if count > _MAX_AUTHENTICATED_GETS:
        raise BrowserNativeResumeObservationError("REQUEST_BUDGET_EXCEEDED")


__all__ = [
    "M23_AUTHORIZATION_REF",
    "M23_BROWSER_NATIVE_OBSERVATION_CONTRACT_REF",
    "BrowserNativeResumeObservationError",
    "run_browser_native_resume_observation",
    "stopped_safe_report",
]
