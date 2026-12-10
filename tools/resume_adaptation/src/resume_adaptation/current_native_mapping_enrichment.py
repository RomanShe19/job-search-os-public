from __future__ import annotations

import json
import re
import secrets
import time
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable, Mapping, Sequence
from urllib.parse import urlparse

from .browser_native_resume_observation import (
    BrowserGetOnlyCapture,
    BrowserNativeResumeObservationError,
    _capture_authenticated,
    _discover_resume_ids,
    _extract_initial_state,
    _opaque_resume_ref,
    _sanitize_structural_value,
)
from .hashing import stable_hash

M25_NATIVE_MAPPING_ENRICHMENT_CONTRACT_REF = "current-hh-native-mapping-enrichment-v1"
M23_AUTHORIZATION_REF = (
    "research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_READ_ONLY_"
    "AUTHORIZATION_2026-09-15.md"
)
EXPECTED_M24_REPORT_SHA256 = (
    "e8026677866c4dac9047926a9ffdd839ce8cc1b5617554cbab6ad99369fbc7e4"
)
EXPECTED_M23_PRIVATE_PACKET_SHA256 = (
    "4cb9e6c14b4a1987dfe16a7d47e1c362c134384ad02bf6410094d3d590383224"
)

_INVENTORY_PATH = "/applicant/profile/me"
_INVENTORY_URL = "https://hh.ru" + _INVENTORY_PATH
_MAX_AUTHENTICATED_GETS = 8
_REPEATED_READ_DELAY_SECONDS = 1.0
_MAX_NODES = 20_000
_MAX_SCHEMA_ENTRIES = 10_000
_MAX_HTML_DEPTH = 256
_MAX_JSON_DEPTH = 32
_MARKER_ATTRIBUTES = frozenset({"data-qa", "name", "role", "type", "itemprop"})
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SAFE_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_.{}-]{1,160}$")


class CurrentNativeMappingEnrichmentError(RuntimeError):
    """Bounded M25 read-only evidence enrichment stopped safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class _SectionRequirement:
    section: str
    aliases: tuple[str, ...]
    presentation_kind: str


_SECTION_REQUIREMENTS = (
    _SectionRequirement(
        "desired_role",
        ("title", "position", "professional_role", "professional_roles", "specialization"),
        "SINGLETON",
    ),
    _SectionRequirement(
        "summary",
        ("summary", "about", "about_me", "resume_about"),
        "SINGLETON",
    ),
    _SectionRequirement(
        "core_competencies",
        ("skill_set", "key_skills", "skills"),
        "ORDERED_LIST",
    ),
    _SectionRequirement(
        "experience",
        ("experience", "work_experience", "employment"),
        "ORDERED_LIST",
    ),
    _SectionRequirement("education", ("education",), "ORDERED_LIST"),
    _SectionRequirement("languages", ("language", "languages"), "ORDERED_LIST"),
    _SectionRequirement(
        "certification",
        ("certificate", "certificates", "certification"),
        "ORDERED_LIST",
    ),
)


@dataclass(slots=True)
class _Node:
    tag: str
    attr_names: tuple[str, ...]
    markers: tuple[str, ...]
    href_path: str | None
    children: list[_Node] = field(default_factory=list)

    @property
    def signals(self) -> tuple[str, ...]:
        if self.href_path is None:
            return self.markers
        return self.markers + ("href=" + self.href_path,)


class _RichStructureParser(HTMLParser):
    def __init__(self, *, resume_ids: Sequence[str]) -> None:
        super().__init__(convert_charrefs=True)
        self._resume_ids = tuple(resume_ids)
        self.root = _Node("__root__", (), (), None)
        self._stack: list[_Node] = [self.root]
        self.node_count = 0

    def _node(self, tag: str, attrs: list[tuple[str, str | None]]) -> _Node:
        normalized_tag = tag.casefold()
        attr_names = tuple(sorted(name.casefold() for name, _value in attrs))
        markers: list[str] = []
        href_path: str | None = None
        for name, value in attrs:
            normalized_name = name.casefold()
            if value is None:
                continue
            if normalized_name in _MARKER_ATTRIBUTES:
                sanitized = _sanitize_structural_value(value, resume_ids=self._resume_ids)
                markers.append(normalized_name + "=" + sanitized)
            elif normalized_name == "href":
                href_path = _normalize_hh_path(value, resume_ids=self._resume_ids)
        return _Node(
            tag=normalized_tag,
            attr_names=attr_names,
            markers=tuple(sorted(markers)),
            href_path=href_path,
        )

    def _attach(self, node: _Node, *, push: bool) -> None:
        self.node_count += 1
        if self.node_count > _MAX_NODES:
            raise CurrentNativeMappingEnrichmentError("M25_HTML_NODE_BUDGET_EXCEEDED")
        self._stack[-1].children.append(node)
        if push:
            if len(self._stack) >= _MAX_HTML_DEPTH:
                raise CurrentNativeMappingEnrichmentError("M25_HTML_DEPTH_BUDGET_EXCEEDED")
            self._stack.append(node)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = self._node(tag, attrs)
        self._attach(node, push=node.tag not in _VOID_TAGS)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._attach(self._node(tag, attrs), push=False)

    def handle_endtag(self, tag: str) -> None:
        normalized = tag.casefold()
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == normalized:
                del self._stack[index:]
                return


def _normalize_hh_path(value: str, *, resume_ids: Sequence[str]) -> str | None:
    raw = value.strip()
    parsed = urlparse(raw)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme.casefold() != "https" or (parsed.hostname or "").casefold() != "hh.ru":
            return None
    elif not raw.startswith("/"):
        return None

    path = parsed.path or "/"
    for resume_id in resume_ids:
        path = path.replace(resume_id, "{resume_id}")
    normalized: list[str] = []
    for segment in path.split("/"):
        if not segment:
            normalized.append("")
            continue
        if segment == "{resume_id}":
            normalized.append(segment)
            continue
        if not _SAFE_PATH_SEGMENT.fullmatch(segment):
            normalized.append("{opaque}")
            continue
        if segment.isdigit() or (len(segment) >= 12 and any(char.isdigit() for char in segment)):
            normalized.append("{opaque}")
            continue
        normalized.append(segment)
    return "/".join(normalized) or "/"


def _kind(value: object) -> str:
    if isinstance(value, Mapping):
        return "OBJECT"
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return "ARRAY"
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, (int, float)):
        return "NUMBER"
    return "STRING"


def _json_schema_entries(value: object, *, resume_ids: Sequence[str]) -> list[dict[str, str]]:
    entries: dict[tuple[str, str], None] = {}
    stack: list[tuple[str, object, int]] = [("$", value, 0)]
    while stack:
        path, current, depth = stack.pop()
        if depth > _MAX_JSON_DEPTH:
            raise CurrentNativeMappingEnrichmentError("M25_JSON_DEPTH_BUDGET_EXCEEDED")
        current_kind = _kind(current)
        entries[(path, current_kind)] = None
        if len(entries) > _MAX_SCHEMA_ENTRIES:
            raise CurrentNativeMappingEnrichmentError("M25_JSON_SCHEMA_BUDGET_EXCEEDED")
        if isinstance(current, Mapping):
            for key, child in current.items():
                if not isinstance(key, str):
                    continue
                safe_key = _sanitize_structural_value(key, resume_ids=resume_ids)
                stack.append((path + "." + safe_key, child, depth + 1))
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            for child in current:
                stack.append((path + "[]", child, depth + 1))
    return [
        {"path": path, "kind": kind}
        for path, kind in sorted(entries, key=lambda item: (item[0], item[1]))
    ]


def _node_shape(node: _Node, cache: dict[int, str]) -> str:
    key = id(node)
    cached = cache.get(key)
    if cached is not None:
        return cached
    value = stable_hash(
        {
            "tag": node.tag,
            "attr_names": node.attr_names,
            "markers": node.markers,
            "href_path": node.href_path,
        }
    )
    cache[key] = value
    return value


def _tree_repeat_metrics(root: _Node) -> tuple[dict[int, str], dict[int, int]]:
    shape_cache: dict[int, str] = {}
    subtree_repeat: dict[int, int] = {}

    def visit(node: _Node) -> int:
        counts = Counter(
            _node_shape(child, shape_cache) for child in node.children if child.signals
        )
        maximum = max(counts.values(), default=1)
        for child in node.children:
            maximum = max(maximum, visit(child))
        subtree_repeat[id(node)] = maximum
        return maximum

    visit(root)
    return shape_cache, subtree_repeat


def _marker_contexts(root: _Node) -> list[dict[str, object]]:
    contexts: list[dict[str, object]] = []
    shape_cache, subtree_repeat = _tree_repeat_metrics(root)

    def walk(node: _Node, ancestors: tuple[str, ...], sibling_repeat: int) -> None:
        signals = node.signals
        if signals:
            contexts.append(
                {
                    "signals": list(signals),
                    "ancestor_signals": list(ancestors[-6:]),
                    "sibling_repeat_count": sibling_repeat,
                    "subtree_max_structural_repeat_count": subtree_repeat[id(node)],
                }
            )
        child_counts = Counter(
            _node_shape(child, shape_cache) for child in node.children if child.signals
        )
        next_ancestors = ancestors + signals
        for child in node.children:
            repeat = (
                child_counts.get(_node_shape(child, shape_cache), 1) if child.signals else 1
            )
            walk(child, next_ancestors, repeat)

    walk(root, (), 1)
    return contexts


def _rich_structure(html: str, *, resume_ids: Sequence[str]) -> dict[str, object]:
    parser = _RichStructureParser(resume_ids=resume_ids)
    try:
        parser.feed(html)
        parser.close()
    except CurrentNativeMappingEnrichmentError:
        raise
    except Exception as exc:
        raise CurrentNativeMappingEnrichmentError("M25_HTML_STRUCTURE_PARSE_FAILED") from exc

    initial_state_text = _extract_initial_state(html)
    schema_entries: list[dict[str, str]] = []
    if initial_state_text is not None:
        try:
            initial_state = json.loads(initial_state_text)
        except json.JSONDecodeError as exc:
            raise CurrentNativeMappingEnrichmentError("M25_INITIAL_STATE_JSON_INVALID") from exc
        schema_entries = _json_schema_entries(initial_state, resume_ids=resume_ids)

    contexts = _marker_contexts(parser.root)
    payload = {"json_schema": schema_entries, "html_contexts": contexts}
    return {
        "structure_sha256": "sha256:" + stable_hash(payload),
        "json_schema": schema_entries,
        "html_contexts": contexts,
    }


def _tokens(value: str) -> tuple[str, ...]:
    return tuple(_TOKEN_RE.findall(value.casefold()))


def _alias_tokens(alias: str) -> tuple[str, ...]:
    return tuple(part for part in alias.casefold().split("_") if part)


def _contains_alias(value: str, alias: str) -> bool:
    haystack = _tokens(value)
    needle = _alias_tokens(alias)
    if not needle or len(needle) > len(haystack):
        return False
    width = len(needle)
    return any(
        haystack[index : index + width] == needle
        for index in range(len(haystack) - width + 1)
    )


def _json_alias_evidence(structure: Mapping[str, object], alias: str) -> list[Mapping[str, str]]:
    raw = structure.get("json_schema")
    if not isinstance(raw, list):
        return []
    output: list[Mapping[str, str]] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        path = entry.get("path")
        kind = entry.get("kind")
        if not isinstance(path, str) or not isinstance(kind, str):
            continue
        if "resume" not in _tokens(path) or not _contains_alias(path, alias):
            continue
        output.append({"path": path, "kind": kind})
    return output


def _context_alias_evidence(
    structure: Mapping[str, object], alias: str
) -> list[Mapping[str, object]]:
    raw = structure.get("html_contexts")
    if not isinstance(raw, list):
        return []
    output: list[Mapping[str, object]] = []
    for context in raw:
        if not isinstance(context, Mapping):
            continue
        signals = context.get("signals")
        ancestors = context.get("ancestor_signals")
        if not isinstance(signals, list) or not isinstance(ancestors, list):
            continue
        combined_raw = signals + ancestors
        if not all(isinstance(value, str) for value in combined_raw):
            continue
        combined = tuple(value for value in combined_raw if isinstance(value, str))
        if not any("resume" in _tokens(value) for value in combined):
            continue
        if any(_contains_alias(value, alias) for value in combined):
            output.append(context)
    return output


def _field_support(structure: Mapping[str, object], alias: str) -> tuple[bool, tuple[str, ...]]:
    sources: list[str] = []
    if _json_alias_evidence(structure, alias):
        sources.append("JSON_SCHEMA")
    if _context_alias_evidence(structure, alias):
        sources.append("HTML_STRUCTURE")
    return bool(sources), tuple(sources)


def _presentation_support(
    structure: Mapping[str, object], *, alias: str, presentation_kind: str
) -> tuple[bool, tuple[str, ...]]:
    sources: list[str] = []
    json_evidence = _json_alias_evidence(structure, alias)
    contexts = _context_alias_evidence(structure, alias)

    if presentation_kind == "ORDERED_LIST":
        if any(entry["kind"] == "ARRAY" or "[]" in entry["path"] for entry in json_evidence):
            sources.append("JSON_ARRAY")
        for context in contexts:
            sibling_repeat = context.get("sibling_repeat_count")
            subtree_repeat = context.get("subtree_max_structural_repeat_count")
            sibling_ready = isinstance(sibling_repeat, int) and sibling_repeat >= 2
            subtree_ready = isinstance(subtree_repeat, int) and subtree_repeat >= 2
            if sibling_ready or subtree_ready:
                sources.append("HTML_REPEAT_STRUCTURE")
                break
    elif presentation_kind == "SINGLETON":
        if any(entry["kind"] != "ARRAY" and "[]" not in entry["path"] for entry in json_evidence):
            sources.append("JSON_SINGLETON")
        if len(contexts) == 1:
            sources.append("HTML_SINGLE_OCCURRENCE")
    else:
        raise CurrentNativeMappingEnrichmentError("M25_PRESENTATION_KIND_INVALID")

    unique = tuple(sorted(set(sources)))
    return bool(unique), unique


def _assess_sections(
    structures: Sequence[Mapping[str, object]],
) -> tuple[list[dict[str, object]], int, int]:
    sample_count = len(structures)
    sections: list[dict[str, object]] = []
    field_ready_count = 0
    presentation_ready_count = 0

    for requirement in _SECTION_REQUIREMENTS:
        alias_support: dict[str, int] = {}
        alias_sources: dict[str, set[str]] = {}
        for alias in requirement.aliases:
            support_count = 0
            sources: set[str] = set()
            for structure in structures:
                supported, observed_sources = _field_support(structure, alias)
                support_count += int(supported)
                sources.update(observed_sources)
            alias_support[alias] = support_count
            alias_sources[alias] = sources

        stable_aliases = tuple(
            alias for alias, count in alias_support.items() if count == sample_count
        )
        partial_aliases = tuple(
            alias for alias, count in alias_support.items() if 0 < count < sample_count
        )
        if len(stable_aliases) == 1:
            field_state = "STRUCTURAL_ALIAS_OBSERVED_ALL_SAMPLES"
            alias: str | None = stable_aliases[0]
            field_ready_count += 1
        elif len(stable_aliases) > 1:
            field_state = "AMBIGUOUS_MULTIPLE_STABLE_ALIASES"
            alias = None
        elif partial_aliases:
            field_state = "PARTIAL_SAMPLE_EVIDENCE_ONLY"
            alias = None
        else:
            field_state = "UNOBSERVED_IN_ENRICHED_STRUCTURE"
            alias = None

        presentation_support_count = 0
        presentation_sources: set[str] = set()
        if alias is not None:
            for structure in structures:
                supported, observed_sources = _presentation_support(
                    structure,
                    alias=alias,
                    presentation_kind=requirement.presentation_kind,
                )
                presentation_support_count += int(supported)
                presentation_sources.update(observed_sources)

        if alias is not None and presentation_support_count == sample_count:
            presentation_state = "STRUCTURAL_PRESENTATION_OBSERVED_ALL_SAMPLES"
            presentation_ready_count += 1
        elif presentation_support_count:
            presentation_state = "PRESENTATION_PARTIAL_SAMPLE_EVIDENCE"
        else:
            presentation_state = "UNRESOLVED_FROM_ENRICHED_STRUCTURE"

        stable_sources: set[str] = set()
        for stable_alias in stable_aliases:
            stable_sources.update(alias_sources[stable_alias])
        sections.append(
            {
                "section": requirement.section,
                "required_presentation_kind": requirement.presentation_kind,
                "field_mapping_state": field_state,
                "structural_alias": alias,
                "stable_aliases": list(stable_aliases),
                "partial_aliases": list(partial_aliases),
                "alias_sample_support": dict(sorted(alias_support.items())),
                "field_evidence_sources": sorted(stable_sources),
                "presentation_mapping_state": presentation_state,
                "presentation_sample_support_count": presentation_support_count,
                "presentation_evidence_sources": sorted(presentation_sources),
            }
        )

    return sections, field_ready_count, presentation_ready_count


def _validate_m24_report(report: Mapping[str, object], *, source_sha256: str) -> None:
    if source_sha256.casefold() != EXPECTED_M24_REPORT_SHA256:
        raise CurrentNativeMappingEnrichmentError("M25_SOURCE_M24_SHA256_INVALID")
    expected = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-hh-native-field-presentation-mapping-v1",
        "source_m23_private_packet_sha256": EXPECTED_M23_PRIVATE_PACKET_SHA256,
        "required_section_count": 7,
        "exact_structural_field_mapping_count": 3,
        "presentation_mapping_ready_count": 0,
        "native_field_presentation_mapping_complete": False,
        "serialization_ready": False,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "inventory_version_identity_ready_count": 0,
        "write_surface_ready_count": 0,
        "post_write_readback_ready_count": 0,
        "ready_for_explicit_authorization_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }
    for name, value in expected.items():
        if report.get(name) != value:
            raise CurrentNativeMappingEnrichmentError("M25_M24_" + name.upper() + "_INVALID")
    unresolved = report.get("unresolved_sections")
    if unresolved != [requirement.section for requirement in _SECTION_REQUIREMENTS]:
        raise CurrentNativeMappingEnrichmentError("M25_M24_UNRESOLVED_SECTIONS_INVALID")


def _capture(
    fetcher: BrowserGetOnlyCapture,
    *,
    url: str,
    path: str,
    require_inventory_marker: bool,
) -> str:
    try:
        return _capture_authenticated(
            fetcher,
            url=url,
            path=path,
            require_inventory_marker=require_inventory_marker,
        )
    except BrowserNativeResumeObservationError as exc:
        raise CurrentNativeMappingEnrichmentError("M25_CAPTURE_" + exc.code) from exc


def _require_request_budget(count: int) -> None:
    if count > _MAX_AUTHENTICATED_GETS:
        raise CurrentNativeMappingEnrichmentError("M25_REQUEST_BUDGET_EXCEEDED")


def run_current_native_mapping_enrichment(
    m24_report: Mapping[str, object],
    *,
    source_m24_report_sha256: str,
    fetcher: BrowserGetOnlyCapture,
    sample_limit: int = 3,
    sleeper: Callable[[float], None] = time.sleep,
    run_key: bytes | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Acquire richer GET-only structural evidence without persisting HTML or raw resume ids."""

    if type(sample_limit) is not int or sample_limit < 1 or sample_limit > 3:
        raise CurrentNativeMappingEnrichmentError("M25_SAMPLE_LIMIT_INVALID")
    if run_key is not None and (not isinstance(run_key, bytes) or len(run_key) < 16):
        raise CurrentNativeMappingEnrichmentError("M25_RUN_KEY_INVALID")
    _validate_m24_report(m24_report, source_sha256=source_m24_report_sha256)
    key = run_key if run_key is not None else secrets.token_bytes(32)

    inventory_sets: list[tuple[str, ...]] = []
    request_count = 0
    for read_index in range(2):
        if read_index:
            sleeper(_REPEATED_READ_DELAY_SECONDS)
        html = _capture(
            fetcher,
            url=_INVENTORY_URL,
            path=_INVENTORY_PATH,
            require_inventory_marker=True,
        )
        request_count += 1
        _require_request_budget(request_count)
        resume_ids = _discover_resume_ids(html, expected_host="hh.ru")
        if not resume_ids:
            raise CurrentNativeMappingEnrichmentError("M25_INVENTORY_RESUME_ID_NOT_FOUND")
        inventory_sets.append(resume_ids)

    if inventory_sets[0] != inventory_sets[1]:
        raise CurrentNativeMappingEnrichmentError("M25_INVENTORY_IDENTITY_DRIFT")
    discovered_ids = inventory_sets[0]

    samples: list[dict[str, object]] = []
    structures: list[Mapping[str, object]] = []
    stable_structure_count = 0
    for resume_id in discovered_ids[:sample_limit]:
        path = "/resume/" + resume_id
        url = "https://hh.ru" + path
        reads: list[dict[str, object]] = []
        for read_index in range(2):
            if read_index:
                sleeper(_REPEATED_READ_DELAY_SECONDS)
            html = _capture(
                fetcher,
                url=url,
                path=path,
                require_inventory_marker=False,
            )
            request_count += 1
            _require_request_budget(request_count)
            reads.append(_rich_structure(html, resume_ids=discovered_ids))
        structure_equal = reads[0]["structure_sha256"] == reads[1]["structure_sha256"]
        if not structure_equal:
            raise CurrentNativeMappingEnrichmentError("M25_RESUME_STRUCTURE_DRIFT")
        stable_structure_count += 1
        structures.append(reads[0])
        samples.append(
            {
                "resume_ref": _opaque_resume_ref(resume_id, key=key),
                "reads": reads,
                "structure_equal": True,
            }
        )

    if not samples:
        raise CurrentNativeMappingEnrichmentError("M25_NO_RESUME_SAMPLE")

    sections, field_ready_count, presentation_ready_count = _assess_sections(structures)
    mapping_complete = (
        field_ready_count == len(_SECTION_REQUIREMENTS)
        and presentation_ready_count == len(_SECTION_REQUIREMENTS)
    )
    unresolved_sections = [
        item["section"]
        for item in sections
        if item["field_mapping_state"] != "STRUCTURAL_ALIAS_OBSERVED_ALL_SAMPLES"
        or item["presentation_mapping_state"]
        != "STRUCTURAL_PRESENTATION_OBSERVED_ALL_SAMPLES"
    ]

    common: dict[str, object] = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M25_NATIVE_MAPPING_ENRICHMENT_CONTRACT_REF,
        "authorization_ref": M23_AUTHORIZATION_REF,
        "source_m24_report_sha256": source_m24_report_sha256.casefold(),
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY",
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "discovered_resume_count": len(discovered_ids),
        "sampled_resume_count": len(samples),
        "authenticated_get_count": request_count,
        "stable_structure_count": stable_structure_count,
        "required_section_count": len(_SECTION_REQUIREMENTS),
        "field_mapping_ready_count": field_ready_count,
        "presentation_mapping_ready_count": presentation_ready_count,
        "native_field_presentation_mapping_complete": mapping_complete,
        "unresolved_sections": unresolved_sections,
        "sections": sections,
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
    private_packet = dict(common)
    private_packet["samples"] = samples
    private_packet["rich_structure_set_sha256"] = "sha256:" + stable_hash(
        [sample["reads"][0]["structure_sha256"] for sample in samples]
    )

    safe_report = dict(common)
    safe_report["private_packet_sha256"] = None
    return safe_report, private_packet


def stopped_safe_report(error: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "STOPPED_SAFE",
        "source_contract_ref": M25_NATIVE_MAPPING_ENRICHMENT_CONTRACT_REF,
        "authorization_ref": M23_AUTHORIZATION_REF,
        "error": error,
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "serialization_ready": False,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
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
    "EXPECTED_M24_REPORT_SHA256",
    "M25_NATIVE_MAPPING_ENRICHMENT_CONTRACT_REF",
    "CurrentNativeMappingEnrichmentError",
    "run_current_native_mapping_enrichment",
    "stopped_safe_report",
]
