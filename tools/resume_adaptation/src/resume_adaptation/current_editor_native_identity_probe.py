from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlparse

from hh_retrieval.phase15_browser_spike import BrowserCapture

from .current_native_value_schema_content_correlation import (
    _Candidate,
    _SelectedClass,
    _candidate,
    _exact_alias_name,
    _is_array,
    _normalize_visible_value,
    _select_candidate_class,
    _semantic_tokens,
    _visible_fingerprints,
)
from .editor_get_only_transport import (
    BrowserNativeEditorGetOnlyFetcher,
    canonical_editor_target,
)
from .hashing import stable_hash
from .hh_curl_inventory_probe import _discover_resume_ids, _extract_initial_state

M46_EDITOR_NATIVE_IDENTITY_CONTRACT_REF = "current-hh-editor-native-identity-probe-v1"
M43_AUTHORIZATION_REF = (
    "research/process/RESUME_ADAPTATION_RUNTIME_M43_EDITOR_GET_ONLY_AUTHORIZATION_AND_"
    "EDUCATION_TOPOLOGY_2026-09-16.md"
)
M45_POLICY_REF = (
    "research/process/RESUME_ADAPTATION_RUNTIME_M45_SECTION_MUTABILITY_AND_PRESERVE_"
    "POLICY_2026-09-16.md"
)
EXPECTED_M37_SAFE_REPORT_SHA256 = (
    "24469c93de5d2a53e18a1fefc687b1db7a6765e42392198838e7f4fc649dd1b7"
)

_INVENTORY_URL = "https://hh.ru/applicant/profile/me"
_MAX_AUTHENTICATED_GETS = 16
_MAX_EXPERIENCE_ITEMS = 3
_REPEATED_READ_DELAY_SECONDS = 1.0
_MAX_JSON_NODES = 40_000
_MAX_CONTROLS = 512
_RESUME_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_LOGIN_MARKERS = ('"/account/login"', "hh.ru/account/login")
_CHALLENGE_MARKERS = (
    "ddos-guard",
    "captcha_key",
    "captchasid",
    "подтвердите, что вы не робот",
)

_SECTION_ORDER = (
    "desired_role",
    "summary",
    "core_competencies",
    "experience",
    "education",
    "languages",
    "certification",
)
_POLICY = {
    "desired_role": "ADAPTATION_ELIGIBLE",
    "summary": "ADAPTATION_ELIGIBLE",
    "core_competencies": "ADAPTATION_ELIGIBLE",
    "experience": "ADAPTATION_ELIGIBLE",
    "education": "PRESERVE_ONLY",
    "languages": "PRESERVE_ONLY",
    "certification": "PRESERVE_ONLY",
}
_ALIASES = {
    "desired_role": ("title",),
    "summary": ("resume_about", "about"),
    "core_competencies": ("key_skills",),
    "experience": ("experience",),
    "education": ("education",),
    "languages": ("language",),
    "certification": ("certificate",),
}
_MIN_MATCHES = {
    "desired_role": 1,
    "summary": 1,
    "core_competencies": 2,
    "experience": 2,
    "education": 1,
    "languages": 1,
    "certification": 1,
}
_EDITOR_SUFFIX = {
    "desired_role": "position",
    "summary": "about",
    "core_competencies": "keySkills",
}


class CurrentEditorNativeIdentityProbeError(RuntimeError):
    """The bounded M46 editor/native identity probe stopped safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class _Control:
    tag: str
    name: str | None
    data_qa: str | None
    input_type: str | None
    value: str | None
    checked: bool
    selected: bool

    @property
    def structural(self) -> dict[str, object]:
        return {
            "tag": self.tag,
            "name": self.name,
            "data_qa": self.data_qa,
            "input_type": self.input_type,
            "checked": self.checked,
            "selected": self.selected,
        }


@dataclass(frozen=True, slots=True)
class _RawCandidate:
    candidate: _Candidate
    value: object


class _EditorFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.controls: list[_Control] = []
        self._textarea_index: int | None = None
        self._textarea_parts: list[str] = []
        self._select_name: str | None = None

    @staticmethod
    def _attrs(attrs: list[tuple[str, str | None]]) -> dict[str, str | None]:
        return {name.casefold(): value for name, value in attrs}

    def _append_control(self, control: _Control) -> None:
        if len(self.controls) >= _MAX_CONTROLS:
            raise CurrentEditorNativeIdentityProbeError("M46_FORM_CONTROL_BUDGET_EXCEEDED")
        self.controls.append(control)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        normalized_tag = tag.casefold()
        values = self._attrs(attrs)
        if normalized_tag == "input":
            input_type = (values.get("type") or "text").casefold()
            self._append_control(
                _Control(
                    tag="input",
                    name=values.get("name"),
                    data_qa=values.get("data-qa"),
                    input_type=input_type,
                    value=values.get("value"),
                    checked="checked" in values,
                    selected=False,
                )
            )
            return
        if normalized_tag == "textarea":
            self._append_control(
                _Control(
                    tag="textarea",
                    name=values.get("name"),
                    data_qa=values.get("data-qa"),
                    input_type=None,
                    value="",
                    checked=False,
                    selected=False,
                )
            )
            self._textarea_index = len(self.controls) - 1
            self._textarea_parts = []
            return
        if normalized_tag == "select":
            self._select_name = values.get("name")
            self._append_control(
                _Control(
                    tag="select",
                    name=self._select_name,
                    data_qa=values.get("data-qa"),
                    input_type=None,
                    value=None,
                    checked=False,
                    selected=False,
                )
            )
            return
        if normalized_tag == "option" and self._select_name is not None:
            self._append_control(
                _Control(
                    tag="option",
                    name=self._select_name,
                    data_qa=values.get("data-qa"),
                    input_type=None,
                    value=values.get("value"),
                    checked=False,
                    selected="selected" in values,
                )
            )

    def handle_data(self, data: str) -> None:
        if self._textarea_index is not None:
            self._textarea_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        normalized_tag = tag.casefold()
        if normalized_tag == "textarea" and self._textarea_index is not None:
            old = self.controls[self._textarea_index]
            self.controls[self._textarea_index] = _Control(
                tag=old.tag,
                name=old.name,
                data_qa=old.data_qa,
                input_type=old.input_type,
                value="".join(self._textarea_parts),
                checked=old.checked,
                selected=old.selected,
            )
            self._textarea_index = None
            self._textarea_parts = []
        elif normalized_tag == "select":
            self._select_name = None


def _parse_editor_controls(html: str) -> tuple[_Control, ...]:
    parser = _EditorFormParser()
    try:
        parser.feed(html)
        parser.close()
    except CurrentEditorNativeIdentityProbeError:
        raise
    except Exception as exc:
        raise CurrentEditorNativeIdentityProbeError("M46_EDITOR_HTML_PARSE_FAILED") from exc
    return tuple(parser.controls)


def _normalized_control_value(control: _Control) -> str | None:
    if control.input_type == "hidden":
        return None
    if control.tag == "option" and not control.selected:
        return None
    if control.input_type in {"checkbox", "radio"} and not control.checked:
        return None
    return _normalize_visible_value(control.value)


def _control_fingerprints(controls: Sequence[_Control], *, key: bytes) -> frozenset[str]:
    output: set[str] = set()
    for control in controls:
        normalized = _normalized_control_value(control)
        if normalized is None:
            continue
        output.add(hmac.new(key, normalized.encode("utf-8"), hashlib.sha256).hexdigest())
    return frozenset(output)


def _editor_evidence(html: str, *, key: bytes) -> tuple[dict[str, object], dict[str, object], tuple[_Control, ...]]:
    controls = _parse_editor_controls(html)
    topology = [control.structural for control in controls]
    canonical_values: list[dict[str, object]] = []
    for control in controls:
        normalized = _normalized_control_value(control)
        if normalized is None:
            continue
        canonical_values.append(
            {
                "tag": control.tag,
                "name": control.name,
                "input_type": control.input_type,
                "checked": control.checked,
                "selected": control.selected,
                "value": normalized,
            }
        )
    private = {
        "control_count": len(controls),
        "value_control_count": len(canonical_values),
        "topology_sha256": "sha256:" + stable_hash(topology),
        "identity_sha256": "sha256:" + stable_hash(canonical_values),
        "controls": topology,
    }
    safe = {
        "control_count": len(controls),
        "value_control_count": len(canonical_values),
        "topology_sha256": private["topology_sha256"],
        "identity_sha256": private["identity_sha256"],
    }
    return safe, private, controls


def _parse_initial_state(html: str) -> object:
    raw = _extract_initial_state(html)
    if raw is None:
        raise CurrentEditorNativeIdentityProbeError("M46_INITIAL_STATE_MISSING")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CurrentEditorNativeIdentityProbeError("M46_INITIAL_STATE_JSON_INVALID") from exc


def _candidate_records(
    initial_state: object,
    aliases: Sequence[str],
    *,
    visible: frozenset[str],
    key: bytes,
) -> tuple[_RawCandidate, ...]:
    output: list[_RawCandidate] = []
    stack: list[tuple[object, tuple[str, ...]]] = [(initial_state, ())]
    count = 0
    while stack:
        current, ancestors = stack.pop()
        count += 1
        if count > _MAX_JSON_NODES:
            raise CurrentEditorNativeIdentityProbeError("M46_JSON_NODE_BUDGET_EXCEEDED")
        if isinstance(current, Mapping):
            for name, child in current.items():
                if not isinstance(name, str):
                    continue
                alias = next(
                    (item for item in aliases if _exact_alias_name(name, item)),
                    None,
                )
                if alias is not None:
                    output.append(
                        _RawCandidate(
                            candidate=_candidate(
                                alias=alias,
                                value=child,
                                ancestors=ancestors,
                                visible=visible,
                                key=key,
                            ),
                            value=child,
                        )
                    )
                stack.append((child, ancestors + (name,)))
        elif _is_array(current):
            for child in current:
                stack.append((child, ancestors))
    return tuple(output)


def _select_raw_candidate(
    records: Sequence[_RawCandidate],
    *,
    minimum_matched_leaves: int,
) -> tuple[_SelectedClass, object] | None:
    selected = _select_candidate_class(
        [item.candidate for item in records],
        minimum_matched_leaves=minimum_matched_leaves,
    )
    if selected is None:
        return None
    key = (
        selected.shape_class,
        selected.schema_sha256,
        selected.content_digest_sha256,
    )
    matching = [item for item in records if item.candidate.equivalence_key == key]
    if not matching:
        raise CurrentEditorNativeIdentityProbeError("M46_SELECTED_CANDIDATE_DISAPPEARED")
    return selected, matching[0].value


def _native_section_evidence(
    initial_state: object,
    *,
    section: str,
    visible: frozenset[str],
    key: bytes,
) -> tuple[dict[str, object], dict[str, object], object | None]:
    records = _candidate_records(initial_state, _ALIASES[section], visible=visible, key=key)
    selected_raw = _select_raw_candidate(
        records,
        minimum_matched_leaves=_MIN_MATCHES[section],
    )
    safe: dict[str, object] = {
        "candidate_occurrence_count": len(records),
        "native_candidate_ready": selected_raw is not None,
    }
    private = dict(safe)
    if selected_raw is None:
        return safe, private, None
    selected, raw_value = selected_raw
    identity_sha = "sha256:" + stable_hash(raw_value)
    details = {
        "selected_alias": selected.alias,
        "shape_class": selected.shape_class,
        "schema_sha256": selected.schema_sha256,
        "native_identity_sha256": identity_sha,
        "matched_leaf_count": selected.matched_leaf_count,
        "leaf_count": selected.leaf_count,
        "scope_class": selected.scope_class,
        "scope_distance": selected.scope_distance,
        "equivalent_occurrence_count": selected.equivalent_occurrence_count,
        "candidate_class_count": selected.candidate_class_count,
    }
    safe.update(details)
    private.update(details)
    private["schema"] = dict(selected.schema)
    return safe, private, raw_value


def _candidate_item_ids(experience_value: object) -> tuple[str, ...] | None:
    if not _is_array(experience_value):
        return None
    output: list[str] = []
    for raw_item in experience_value:
        if not isinstance(raw_item, Mapping):
            return None
        candidates: list[str] = []
        for name, value in raw_item.items():
            if _semantic_tokens(str(name)) not in {("id",), ("experience", "id")}:
                continue
            rendered = str(value)
            if _ITEM_ID_RE.fullmatch(rendered) is not None:
                candidates.append(rendered)
        unique = tuple(dict.fromkeys(candidates))
        if len(unique) != 1:
            return None
        output.append(unique[0])
    if len(output) != len(set(output)):
        return None
    return tuple(output)


def _membership_evidence(
    controls: Sequence[_Control],
    *,
    resume_id: str,
) -> dict[str, object]:
    target_selected = any(
        item.input_type == "checkbox" and item.value == resume_id and item.checked
        for item in controls
    )
    groups: dict[str, list[_Control]] = {}
    for item in controls:
        if (
            item.input_type != "checkbox"
            or item.name is None
            or item.value is None
            or _RESUME_ID_RE.fullmatch(item.value) is None
        ):
            continue
        groups.setdefault(item.name, []).append(item)

    candidate_groups: list[tuple[str, list[_Control]]] = []
    for group_name, group_controls in groups.items():
        target_controls = [item for item in group_controls if item.value == resume_id]
        if len(target_controls) == 1 and target_controls[0].checked:
            candidate_groups.append((group_name, group_controls))

    if len(candidate_groups) != 1:
        return {
            "membership_ready": False,
            "target_resume_selected": target_selected,
            "selected_membership_count": 0,
            "membership_set_sha256": None,
        }

    _group_name, group_controls = candidate_groups[0]
    members = sorted(
        {
            item.value
            for item in group_controls
            if item.checked
            and item.value is not None
            and _RESUME_ID_RE.fullmatch(item.value) is not None
        }
    )
    if resume_id not in members:
        return {
            "membership_ready": False,
            "target_resume_selected": target_selected,
            "selected_membership_count": len(members),
            "membership_set_sha256": None,
        }
    return {
        "membership_ready": True,
        "target_resume_selected": True,
        "selected_membership_count": len(members),
        "membership_set_sha256": "sha256:" + stable_hash(members),
    }


def _opaque_ref(value: str, *, key: bytes) -> str:
    return "hmac-sha256:" + hmac.new(
        key,
        value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _assert_request_budget(count: int) -> None:
    if count > _MAX_AUTHENTICATED_GETS:
        raise CurrentEditorNativeIdentityProbeError("M46_REQUEST_BUDGET_EXCEEDED")


def _require_capture(
    capture: BrowserCapture,
    *,
    expected_url: str,
) -> str:
    if capture.status_code != 200:
        if capture.status_code == 401:
            raise CurrentEditorNativeIdentityProbeError("M46_SESSION_INVALID")
        if capture.status_code == 403:
            raise CurrentEditorNativeIdentityProbeError("M46_HTTP_403_CHALLENGE")
        if capture.status_code == 429:
            raise CurrentEditorNativeIdentityProbeError("M46_RATE_LIMITED")
        raise CurrentEditorNativeIdentityProbeError(
            "M46_HTTP_STATUS_" + str(capture.status_code)
        )
    try:
        expected_identity = canonical_editor_target(expected_url)
        actual_identity = canonical_editor_target(capture.final_url)
    except Exception as exc:
        raise CurrentEditorNativeIdentityProbeError("M46_RESPONSE_TARGET_INVALID") from exc
    if actual_identity != expected_identity:
        parsed = urlparse(capture.final_url)
        if parsed.path.startswith("/account/login") or parsed.path.startswith("/account/captcha"):
            raise CurrentEditorNativeIdentityProbeError("M46_SESSION_NOT_READY")
        raise CurrentEditorNativeIdentityProbeError("M46_RESPONSE_TARGET_MISMATCH")
    lowered = capture.html.casefold()
    if any(marker in lowered for marker in _LOGIN_MARKERS):
        raise CurrentEditorNativeIdentityProbeError("M46_SESSION_NOT_READY")
    if any(marker in lowered for marker in _CHALLENGE_MARKERS):
        raise CurrentEditorNativeIdentityProbeError("M46_BODY_CHALLENGE_DETECTED")
    if "hh-lux-initialstate" not in lowered:
        raise CurrentEditorNativeIdentityProbeError("M46_AUTHENTICATED_SSR_MARKER_MISSING")
    return capture.html


def _capture_pair(
    fetcher: BrowserNativeEditorGetOnlyFetcher,
    *,
    url: str,
    request_counter: list[int],
    sleeper: Callable[[float], None],
) -> tuple[str, str]:
    reads: list[str] = []
    for index in range(2):
        if index:
            sleeper(_REPEATED_READ_DELAY_SECONDS)
        capture = fetcher.capture(url)
        request_counter[0] += 1
        _assert_request_budget(request_counter[0])
        reads.append(_require_capture(capture, expected_url=url))
    return reads[0], reads[1]


def _validate_m37(report: Mapping[str, object], *, source_sha256: str) -> None:
    if source_sha256.casefold() != EXPECTED_M37_SAFE_REPORT_SHA256:
        raise CurrentEditorNativeIdentityProbeError("M46_SOURCE_M37_SHA256_INVALID")
    expected = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-hh-native-content-correlated-value-schema-v1",
        "native_value_schema_ready_count": 4,
        "direct_serialization_rule_ready_count": 0,
        "serialization_ready": False,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }
    for name, value in expected.items():
        if report.get(name) != value:
            raise CurrentEditorNativeIdentityProbeError(
                "M46_M37_" + name.upper() + "_INVALID"
            )


def run_current_editor_native_identity_probe(
    m37_report: Mapping[str, object],
    *,
    source_m37_report_sha256: str,
    fetcher: BrowserNativeEditorGetOnlyFetcher,
    sleeper: Callable[[float], None] = time.sleep,
    run_key: bytes | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Probe mutable editors and preserve-only identities without any HH mutation."""

    _validate_m37(m37_report, source_sha256=source_m37_report_sha256)
    key = run_key if run_key is not None else secrets.token_bytes(32)
    if not isinstance(key, bytes) or len(key) < 16:
        raise CurrentEditorNativeIdentityProbeError("M46_RUN_KEY_INVALID")

    request_counter = [0]
    inventory_a, inventory_b = _capture_pair(
        fetcher,
        url=_INVENTORY_URL,
        request_counter=request_counter,
        sleeper=sleeper,
    )
    ids_a = _discover_resume_ids(inventory_a, expected_host="hh.ru")
    ids_b = _discover_resume_ids(inventory_b, expected_host="hh.ru")
    if not ids_a or ids_a != ids_b:
        raise CurrentEditorNativeIdentityProbeError("M46_INVENTORY_IDENTITY_DRIFT")
    resume_id = ids_a[0]

    detail_url = "https://hh.ru/resume/" + resume_id
    detail_a, detail_b = _capture_pair(
        fetcher,
        url=detail_url,
        request_counter=request_counter,
        sleeper=sleeper,
    )
    detail_states = (_parse_initial_state(detail_a), _parse_initial_state(detail_b))
    detail_visible = (
        _visible_fingerprints(detail_a, key=key),
        _visible_fingerprints(detail_b, key=key),
    )

    editor_results: dict[str, dict[str, object]] = {}
    private_editor_results: dict[str, dict[str, object]] = {}
    editor_fingerprints: dict[str, frozenset[str]] = {}

    for section, suffix in _EDITOR_SUFFIX.items():
        url = f"https://hh.ru/resume/edit/{resume_id}/{suffix}"
        first, second = _capture_pair(
            fetcher,
            url=url,
            request_counter=request_counter,
            sleeper=sleeper,
        )
        safe_first, private_first, controls_first = _editor_evidence(first, key=key)
        safe_second, private_second, _controls_second = _editor_evidence(second, key=key)
        stable = (
            safe_first["topology_sha256"] == safe_second["topology_sha256"]
            and safe_first["identity_sha256"] == safe_second["identity_sha256"]
        )
        editor_results[section] = {
            "editor_probe_ready": stable,
            "read_count": 2,
            **safe_first,
        }
        private_editor_results[section] = {
            "editor_probe_ready": stable,
            "read_count": 2,
            "first": private_first,
            "second": private_second,
        }
        editor_fingerprints[section] = frozenset(
            set(_control_fingerprints(controls_first, key=key))
            | set(_visible_fingerprints(first, key=key))
        )

    sections: list[dict[str, object]] = []
    private_sections: list[dict[str, object]] = []
    raw_values: dict[str, object | None] = {}
    new_schema_ready = 0
    preserve_ready = 0
    mutable_mapping_ready = 0

    for section in _SECTION_ORDER:
        if section in editor_fingerprints:
            visible_sets = (editor_fingerprints[section], editor_fingerprints[section])
        else:
            visible_sets = detail_visible
        read_evidence = [
            _native_section_evidence(
                state,
                section=section,
                visible=visible,
                key=key,
            )
            for state, visible in zip(detail_states, visible_sets, strict=True)
        ]
        safe_a, private_a, value_a = read_evidence[0]
        safe_b, private_b, _value_b = read_evidence[1]
        candidate_ready = bool(safe_a.get("native_candidate_ready")) and bool(
            safe_b.get("native_candidate_ready")
        )
        stable_native = candidate_ready and all(
            safe_a.get(name) == safe_b.get(name)
            for name in ("selected_alias", "shape_class", "schema_sha256", "native_identity_sha256")
        )
        raw_values[section] = value_a if stable_native else None
        if section in {"summary", "experience", "education"} and stable_native:
            new_schema_ready += 1

        editor = editor_results.get(section)
        if _POLICY[section] == "PRESERVE_ONLY":
            section_ready = stable_native
            preserve_ready += int(section_ready)
        else:
            section_ready = stable_native and editor is not None and bool(
                editor.get("editor_probe_ready")
            )
            if section != "experience":
                mutable_mapping_ready += int(section_ready)

        safe_item = {
            "section": section,
            "policy": _POLICY[section],
            "native_candidate_ready": stable_native,
            "native_value_shape_class": safe_a.get("shape_class") if stable_native else None,
            "native_schema_sha256": safe_a.get("schema_sha256") if stable_native else None,
            "native_identity_sha256": (
                safe_a.get("native_identity_sha256") if stable_native else None
            ),
            "editor_probe_ready": None if editor is None else editor.get("editor_probe_ready"),
            "stage2_section_evidence_ready": section_ready,
        }
        private_item = {
            **safe_item,
            "read_a": private_a,
            "read_b": private_b,
            "editor": private_editor_results.get(section),
        }
        sections.append(safe_item)
        private_sections.append(private_item)

    experience_value = raw_values.get("experience")
    item_ids = _candidate_item_ids(experience_value) if experience_value is not None else None
    experience_items: list[dict[str, object]] = []
    private_experience_items: list[dict[str, object]] = []
    experience_editor_ready = False
    experience_discovery_state = "NATIVE_EXPERIENCE_UNRESOLVED"

    if item_ids is not None:
        if len(item_ids) == 0:
            experience_discovery_state = "NO_EXPERIENCE_ITEMS"
        elif len(item_ids) > _MAX_EXPERIENCE_ITEMS:
            experience_discovery_state = "EXPERIENCE_ITEM_BUDGET_EXCEEDED"
        elif request_counter[0] + 2 * len(item_ids) > _MAX_AUTHENTICATED_GETS:
            experience_discovery_state = "EXPERIENCE_GET_BUDGET_EXCEEDED"
        else:
            all_ready = True
            experience_discovery_state = "EDITOR_ITEMS_PROBED"
            for item_id in item_ids:
                url = (
                    "https://hh.ru/profile/edit/experience/"
                    + item_id
                    + "?resumeFrom="
                    + resume_id
                )
                first, second = _capture_pair(
                    fetcher,
                    url=url,
                    request_counter=request_counter,
                    sleeper=sleeper,
                )
                safe_first, private_first, controls_first = _editor_evidence(first, key=key)
                safe_second, private_second, _controls_second = _editor_evidence(second, key=key)
                membership_first = _membership_evidence(
                    controls_first,
                    resume_id=resume_id,
                )
                stable = (
                    safe_first["topology_sha256"] == safe_second["topology_sha256"]
                    and safe_first["identity_sha256"] == safe_second["identity_sha256"]
                    and bool(membership_first["membership_ready"])
                )
                all_ready = all_ready and stable
                experience_items.append(
                    {
                        "item_ref": _opaque_ref(item_id, key=key),
                        "editor_probe_ready": stable,
                        "topology_sha256": safe_first["topology_sha256"],
                        "identity_sha256": safe_first["identity_sha256"],
                        **membership_first,
                    }
                )
                private_experience_items.append(
                    {
                        "item_ref": _opaque_ref(item_id, key=key),
                        "editor_probe_ready": stable,
                        "membership": membership_first,
                        "first": private_first,
                        "second": private_second,
                    }
                )
            experience_editor_ready = all_ready
            mutable_mapping_ready += int(experience_editor_ready)

    for item in sections:
        if item["section"] == "experience":
            item["editor_probe_ready"] = experience_editor_ready
            item["stage2_section_evidence_ready"] = bool(
                item["native_candidate_ready"]
            ) and experience_editor_ready
            item["experience_editor_discovery_state"] = experience_discovery_state
            item["experience_item_count"] = 0 if item_ids is None else len(item_ids)
            item["experience_membership_ready_count"] = sum(
                int(bool(entry["membership_ready"])) for entry in experience_items
            )
            break
    for item in private_sections:
        if item["section"] == "experience":
            item["editor_probe_ready"] = experience_editor_ready
            item["stage2_section_evidence_ready"] = bool(
                item["native_candidate_ready"]
            ) and experience_editor_ready
            item["experience_editor_discovery_state"] = experience_discovery_state
            item["experience_items"] = private_experience_items
            break

    blockers: list[str] = []
    for item in sections:
        section = str(item["section"])
        if not bool(item["native_candidate_ready"]):
            blockers.append("NATIVE_IDENTITY_UNRESOLVED:" + section)
        elif item["policy"] == "ADAPTATION_ELIGIBLE" and not bool(
            item["stage2_section_evidence_ready"]
        ):
            blockers.append("EDITOR_MAPPING_UNRESOLVED:" + section)
    if mutable_mapping_ready < 4:
        blockers.append("MASTER_TO_NATIVE_SERIALIZATION_RULES_UNRESOLVED")
    else:
        blockers.append("MASTER_TO_NATIVE_SERIALIZATION_RULES_UNRESOLVED")
    blockers.append("EXPECTED_NATIVE_CONTENT_HASH_UNRESOLVED")

    schema_ready_count = 4 + new_schema_ready
    safe_report: dict[str, object] = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M46_EDITOR_NATIVE_IDENTITY_CONTRACT_REF,
        "authorization_ref": M43_AUTHORIZATION_REF,
        "section_policy_ref": M45_POLICY_REF,
        "source_m37_report_sha256": source_m37_report_sha256.casefold(),
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY_EDITORS",
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "discovered_resume_count": len(ids_a),
        "sampled_resume_count": 1,
        "authenticated_get_count": request_counter[0],
        "request_budget": _MAX_AUTHENTICATED_GETS,
        "native_value_schema_ready_count": schema_ready_count,
        "legacy_direct_serialization_rule_ready_count": 0,
        "mutable_editor_mapping_ready_count": mutable_mapping_ready,
        "preserve_native_identity_ready_count": preserve_ready,
        "sections": sections,
        "experience_items": experience_items,
        "remaining_stage2_blockers": sorted(set(blockers)),
        "serialization_ready": False,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "inventory_version_identity_ready_count": 0,
        "write_surface_ready_count": 0,
        "post_write_readback_ready_count": 0,
        "ready_for_explicit_authorization_count": 0,
        "raw_html_persisted_count": 0,
        "raw_resume_id_persisted_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }
    private_packet: dict[str, object] = {
        **safe_report,
        "resume_ref": _opaque_ref(resume_id, key=key),
        "sections": private_sections,
        "experience_items": private_experience_items,
    }
    return safe_report, private_packet


def stopped_safe_report(error: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "STOPPED_SAFE",
        "source_contract_ref": M46_EDITOR_NATIVE_IDENTITY_CONTRACT_REF,
        "authorization_ref": M43_AUTHORIZATION_REF,
        "section_policy_ref": M45_POLICY_REF,
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY_EDITORS",
        "error": error,
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "serialization_ready": False,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "inventory_version_identity_ready_count": 0,
        "write_surface_ready_count": 0,
        "post_write_readback_ready_count": 0,
        "ready_for_explicit_authorization_count": 0,
        "raw_html_persisted_count": 0,
        "raw_resume_id_persisted_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }


__all__ = [
    "EXPECTED_M37_SAFE_REPORT_SHA256",
    "M43_AUTHORIZATION_REF",
    "M45_POLICY_REF",
    "M46_EDITOR_NATIVE_IDENTITY_CONTRACT_REF",
    "CurrentEditorNativeIdentityProbeError",
    "run_current_editor_native_identity_probe",
    "stopped_safe_report",
]
