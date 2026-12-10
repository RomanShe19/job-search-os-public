from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Callable

from .browser_native_resume_observation import (
    BrowserGetOnlyCapture,
    BrowserNativeResumeObservationError,
    _capture_authenticated,
    _discover_resume_ids,
    _extract_initial_state,
    _opaque_resume_ref,
)
from .current_native_mapping_enrichment import (
    M23_AUTHORIZATION_REF,
    _INVENTORY_PATH,
    _INVENTORY_URL,
)
from .hashing import stable_hash

M37_CONTENT_CORRELATED_VALUE_SCHEMA_CONTRACT_REF = (
    "current-hh-native-content-correlated-value-schema-v1"
)
EXPECTED_M36_REPORT_SHA256 = (
    "870d68512b5f2c7e778fc67416a5cdfab4612e5f09ddbf8cc804bde55b8c1732"
)
EXPECTED_M35_REPORT_SHA256 = (
    "15364201c62db5b0df40d4294506aa27f1e5fa3e5a5385b137109d05529048cc"
)

_MAX_AUTHENTICATED_GETS = 8
_REPEATED_READ_DELAY_SECONDS = 1.0
_MAX_JSON_NODES = 40_000
_MAX_SAMPLE_RESUMES = 3
_MAX_VISIBLE_FINGERPRINTS = 50_000
_MAX_VISIBLE_VALUE_LENGTH = 4_000
_MAX_SCHEMA_DEPTH = 12
_MAX_SCHEMA_FIELDS = 2_000
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SPACE_RE = re.compile(r"\s+")
_FRAGMENT_SPLIT_RE = re.compile(r"(?:[\r\n]+|(?<=[.!?])\s+)")
_IGNORED_TEXT_TAGS = frozenset({"script", "style", "noscript", "template"})
_VISIBLE_VALUE_ATTRIBUTES = frozenset({"title", "aria-label"})

_SECTION_ORDER = (
    "desired_role",
    "summary",
    "core_competencies",
    "experience",
    "education",
    "languages",
    "certification",
)
_TARGETS = {
    "summary": ("resume_about", "about"),
    "experience": ("experience",),
    "education": ("education",),
}
_MIN_MATCHED_LEAVES = {
    "summary": 1,
    "experience": 2,
    "education": 2,
}
_SCOPE_RANK = {
    "EXACT_RESUME_ANCESTOR": 0,
    "SELF_RESUME_ALIAS": 1,
    "COMPOUND_RESUME_ANCESTOR": 2,
    "UNSCOPED": 3,
}


class CurrentNativeValueSchemaContentCorrelationError(RuntimeError):
    """Bounded M37 GET-only native value-schema correlation stopped safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class _Candidate:
    alias: str
    shape_class: str
    schema: Mapping[str, object]
    schema_sha256: str
    leaf_count: int
    matched_leaf_count: int
    content_digest_sha256: str
    scope_class: str
    scope_distance: int

    @property
    def ratio_ppm(self) -> int:
        if self.leaf_count <= 0:
            return 0
        return self.matched_leaf_count * 1_000_000 // self.leaf_count

    @property
    def score(self) -> tuple[int, int, int, int]:
        return (
            -self.matched_leaf_count,
            -self.ratio_ppm,
            _SCOPE_RANK[self.scope_class],
            self.scope_distance,
        )

    @property
    def equivalence_key(self) -> tuple[str, str, str]:
        return (
            self.shape_class,
            self.schema_sha256,
            self.content_digest_sha256,
        )


@dataclass(frozen=True, slots=True)
class _SelectedClass:
    alias: str
    shape_class: str
    schema: Mapping[str, object]
    schema_sha256: str
    leaf_count: int
    matched_leaf_count: int
    content_digest_sha256: str
    scope_class: str
    scope_distance: int
    equivalent_occurrence_count: int
    candidate_class_count: int


def _semantic_tokens(value: str) -> tuple[str, ...]:
    expanded = _CAMEL_BOUNDARY_RE.sub(" ", value)
    return tuple(_TOKEN_RE.findall(expanded.casefold()))


def _alias_tokens(alias: str) -> tuple[str, ...]:
    return tuple(_TOKEN_RE.findall(alias.casefold()))


def _exact_alias_name(value: str, alias: str) -> bool:
    return _semantic_tokens(value) == _alias_tokens(alias)


def _is_array(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    )


def _normalize_visible_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = _SPACE_RE.sub(" ", value).strip().casefold()
    if not normalized or len(normalized) > _MAX_VISIBLE_VALUE_LENGTH:
        return None
    return normalized


def _fingerprint(value: str, *, key: bytes) -> str:
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def _value_variants(value: str) -> tuple[str, ...]:
    normalized = _normalize_visible_value(value)
    if normalized is None:
        return ()
    variants = {normalized}
    if len(normalized) >= 80:
        for fragment in _FRAGMENT_SPLIT_RE.split(value):
            item = _normalize_visible_value(fragment)
            if item is not None and 20 <= len(item) <= _MAX_VISIBLE_VALUE_LENGTH:
                variants.add(item)
    return tuple(sorted(variants))


class _VisibleValueParser(HTMLParser):
    def __init__(self, *, key: bytes) -> None:
        super().__init__(convert_charrefs=True)
        self._key = key
        self._ignored_depth = 0
        self._stack: list[list[str]] = []
        self.fingerprints: set[str] = set()

    def _add_value(self, value: str) -> None:
        for variant in _value_variants(value):
            self.fingerprints.add(_fingerprint(variant, key=self._key))
            if len(self.fingerprints) > _MAX_VISIBLE_FINGERPRINTS:
                raise CurrentNativeValueSchemaContentCorrelationError(
                    "M37_VISIBLE_VALUE_BUDGET_EXCEEDED"
                )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() in _IGNORED_TEXT_TAGS:
            self._ignored_depth += 1
        self._stack.append([])
        if self._ignored_depth:
            return
        for name, value in attrs:
            if name.casefold() in _VISIBLE_VALUE_ATTRIBUTES and value:
                self._add_value(value)

    def handle_startendtag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if self._ignored_depth or tag.casefold() in _IGNORED_TEXT_TAGS:
            return
        for name, value in attrs:
            if name.casefold() in _VISIBLE_VALUE_ATTRIBUTES and value:
                self._add_value(value)

    def handle_endtag(self, tag: str) -> None:
        text_parts = self._stack.pop() if self._stack else []
        if tag.casefold() in _IGNORED_TEXT_TAGS:
            self._ignored_depth = max(0, self._ignored_depth - 1)
            return
        if self._ignored_depth:
            return
        joined = " ".join(text_parts)
        if joined:
            self._add_value(joined)
            if self._stack:
                self._stack[-1].append(joined)

    def handle_data(self, data: str) -> None:
        if self._ignored_depth:
            return
        self._add_value(data)
        if self._stack:
            self._stack[-1].append(data)


def _visible_fingerprints(html: str, *, key: bytes) -> frozenset[str]:
    parser = _VisibleValueParser(key=key)
    try:
        parser.feed(html)
        parser.close()
    except CurrentNativeValueSchemaContentCorrelationError:
        raise
    except Exception as exc:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_HTML_VISIBLE_PARSE_FAILED"
        ) from exc
    return frozenset(parser.fingerprints)


def _scope(
    ancestors: Sequence[str],
    candidate_key: str,
) -> tuple[str, int]:
    for reverse_index, name in enumerate(reversed(ancestors), start=1):
        tokens = _semantic_tokens(name)
        if tokens == ("resume",):
            return "EXACT_RESUME_ANCESTOR", reverse_index
    candidate_tokens = _semantic_tokens(candidate_key)
    if candidate_tokens and candidate_tokens[0] == "resume":
        return "SELF_RESUME_ALIAS", 0
    for reverse_index, name in enumerate(reversed(ancestors), start=1):
        if "resume" in _semantic_tokens(name):
            return "COMPOUND_RESUME_ANCESTOR", reverse_index
    return "UNSCOPED", len(ancestors) + 1


def _scalar_kind(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, str):
        return "STRING"
    if isinstance(value, int):
        return "INTEGER"
    if isinstance(value, float):
        return "NUMBER"
    return "UNKNOWN"


def _merge_schema(
    left: Mapping[str, object],
    right: Mapping[str, object],
) -> dict[str, object] | None:
    left_kind = left.get("kind")
    right_kind = right.get("kind")
    if left_kind == "NULL":
        output = dict(right)
        output["nullable"] = True
        return output
    if right_kind == "NULL":
        output = dict(left)
        output["nullable"] = True
        return output
    if left_kind != right_kind:
        return None

    nullable = bool(left.get("nullable")) or bool(right.get("nullable"))
    if left_kind == "SCALAR":
        left_types = left.get("scalar_types")
        right_types = right.get("scalar_types")
        if not isinstance(left_types, list) or not isinstance(right_types, list):
            return None
        types = sorted(
            {
                value
                for value in left_types + right_types
                if isinstance(value, str)
            }
        )
        return {
            "kind": "SCALAR",
            "scalar_types": types,
            "nullable": nullable,
        }

    if left_kind == "OBJECT":
        left_fields = left.get("fields")
        right_fields = right.get("fields")
        if not isinstance(left_fields, Mapping) or not isinstance(right_fields, Mapping):
            return None
        merged_fields: dict[str, object] = {}
        for name in sorted(set(left_fields) | set(right_fields)):
            left_child = left_fields.get(name)
            right_child = right_fields.get(name)
            if left_child is None:
                if not isinstance(right_child, Mapping):
                    return None
                child = dict(right_child)
                child["optional"] = True
                merged_fields[name] = child
                continue
            if right_child is None:
                if not isinstance(left_child, Mapping):
                    return None
                child = dict(left_child)
                child["optional"] = True
                merged_fields[name] = child
                continue
            if not isinstance(left_child, Mapping) or not isinstance(
                right_child, Mapping
            ):
                return None
            child = _merge_schema(left_child, right_child)
            if child is None:
                return None
            child["optional"] = bool(left_child.get("optional")) or bool(
                right_child.get("optional")
            )
            merged_fields[name] = child
        return {
            "kind": "OBJECT",
            "fields": merged_fields,
            "nullable": nullable,
        }

    if left_kind == "ARRAY":
        left_items = left.get("items")
        right_items = right.get("items")
        if not isinstance(left_items, Mapping) or not isinstance(right_items, Mapping):
            return None
        items = _merge_schema(left_items, right_items)
        if items is None:
            return None
        return {
            "kind": "ARRAY",
            "items": items,
            "nullable": nullable,
        }

    if left_kind in {"UNKNOWN", "MIXED"}:
        return dict(left) if left == right else None
    return None


def _schema_node(
    value: object,
    *,
    depth: int = 0,
    budget: list[int] | None = None,
) -> dict[str, object]:
    if depth > _MAX_SCHEMA_DEPTH:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_SCHEMA_DEPTH_EXCEEDED"
        )
    counter = budget if budget is not None else [0]
    counter[0] += 1
    if counter[0] > _MAX_SCHEMA_FIELDS:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_SCHEMA_FIELD_BUDGET_EXCEEDED"
        )

    if value is None:
        return {"kind": "NULL"}
    if isinstance(value, (str, bool, int, float)):
        return {
            "kind": "SCALAR",
            "scalar_types": [_scalar_kind(value)],
            "nullable": False,
        }
    if isinstance(value, Mapping):
        fields: dict[str, object] = {}
        for name, child in sorted(value.items(), key=lambda item: str(item[0])):
            if not isinstance(name, str):
                continue
            fields[name] = _schema_node(
                child,
                depth=depth + 1,
                budget=counter,
            )
        return {
            "kind": "OBJECT",
            "fields": fields,
            "nullable": False,
        }
    if _is_array(value):
        items = list(value)
        if not items:
            return {
                "kind": "ARRAY",
                "items": {"kind": "UNKNOWN"},
                "nullable": False,
            }
        item_schema = _schema_node(
            items[0],
            depth=depth + 1,
            budget=counter,
        )
        for item in items[1:]:
            other = _schema_node(
                item,
                depth=depth + 1,
                budget=counter,
            )
            merged = _merge_schema(item_schema, other)
            if merged is None:
                item_schema = {"kind": "MIXED"}
                break
            item_schema = merged
        return {
            "kind": "ARRAY",
            "items": item_schema,
            "nullable": False,
        }
    return {"kind": "UNKNOWN"}


def _shape_class(schema: Mapping[str, object]) -> str:
    kind = schema.get("kind")
    if kind == "SCALAR":
        return "SCALAR"
    if kind == "OBJECT":
        return "OBJECT"
    if kind == "ARRAY":
        items = schema.get("items")
        if not isinstance(items, Mapping):
            return "LIST_UNKNOWN"
        item_kind = items.get("kind")
        if item_kind == "SCALAR":
            return "LIST_SCALAR"
        if item_kind == "OBJECT":
            return "LIST_OBJECT"
        return "LIST_UNKNOWN"
    return "UNKNOWN"


def _schema_field_count(schema: Mapping[str, object]) -> int:
    kind = schema.get("kind")
    if kind == "OBJECT":
        fields = schema.get("fields")
        if not isinstance(fields, Mapping):
            return 0
        return len(fields) + sum(
            _schema_field_count(child)
            for child in fields.values()
            if isinstance(child, Mapping)
        )
    if kind == "ARRAY":
        items = schema.get("items")
        return _schema_field_count(items) if isinstance(items, Mapping) else 0
    return 0


def _string_leaves(value: object) -> list[str]:
    output: list[str] = []
    stack = [value]
    node_count = 0
    while stack:
        current = stack.pop()
        node_count += 1
        if node_count > _MAX_JSON_NODES:
            raise CurrentNativeValueSchemaContentCorrelationError(
                "M37_JSON_NODE_BUDGET_EXCEEDED"
            )
        if isinstance(current, str):
            normalized = _normalize_visible_value(current)
            if normalized is not None:
                output.append(normalized)
        elif isinstance(current, Mapping):
            stack.extend(current.values())
        elif _is_array(current):
            stack.extend(current)
    return output


def _candidate(
    *,
    alias: str,
    value: object,
    ancestors: Sequence[str],
    visible: frozenset[str],
    key: bytes,
) -> _Candidate:
    schema = _schema_node(value)
    shape = _shape_class(schema)
    leaves = _string_leaves(value)
    leaf_fingerprint_sets = [
        frozenset(_fingerprint(variant, key=key) for variant in _value_variants(leaf))
        for leaf in leaves
    ]
    canonical_leaf_fingerprints = [
        _fingerprint(leaf, key=key)
        for leaf in leaves
    ]
    frequency = Counter(canonical_leaf_fingerprints)
    matched = 0
    for canonical, variants in zip(
        canonical_leaf_fingerprints,
        leaf_fingerprint_sets,
        strict=True,
    ):
        if frequency[canonical] == 1 and any(item in visible for item in variants):
            matched += 1
    scope_class, scope_distance = _scope(ancestors, alias)
    content_digest = "sha256:" + stable_hash(sorted(canonical_leaf_fingerprints))
    return _Candidate(
        alias=alias,
        shape_class=shape,
        schema=schema,
        schema_sha256="sha256:" + stable_hash(schema),
        leaf_count=len(leaves),
        matched_leaf_count=matched,
        content_digest_sha256=content_digest,
        scope_class=scope_class,
        scope_distance=scope_distance,
    )


def _candidate_occurrences(
    initial_state: object,
    aliases: Sequence[str],
    *,
    visible: frozenset[str],
    key: bytes,
) -> tuple[_Candidate, ...]:
    output: list[_Candidate] = []
    stack: list[tuple[object, tuple[str, ...]]] = [(initial_state, ())]
    node_count = 0
    while stack:
        current, ancestors = stack.pop()
        node_count += 1
        if node_count > _MAX_JSON_NODES:
            raise CurrentNativeValueSchemaContentCorrelationError(
                "M37_JSON_NODE_BUDGET_EXCEEDED"
            )
        if isinstance(current, Mapping):
            for name, child in current.items():
                if not isinstance(name, str):
                    continue
                matched_alias = next(
                    (alias for alias in aliases if _exact_alias_name(name, alias)),
                    None,
                )
                if matched_alias is not None:
                    output.append(
                        _candidate(
                            alias=matched_alias,
                            value=child,
                            ancestors=ancestors,
                            visible=visible,
                            key=key,
                        )
                    )
                stack.append((child, ancestors + (name,)))
        elif _is_array(current):
            for child in current:
                stack.append((child, ancestors))
    return tuple(output)


def _select_candidate_class(
    candidates: Sequence[_Candidate],
    *,
    minimum_matched_leaves: int,
) -> _SelectedClass | None:
    eligible = [
        item
        for item in candidates
        if item.shape_class not in {"UNKNOWN", "LIST_UNKNOWN"}
        and item.matched_leaf_count >= minimum_matched_leaves
    ]
    if not eligible:
        return None

    classes: dict[tuple[str, str, str], list[_Candidate]] = {}
    for item in eligible:
        classes.setdefault(item.equivalence_key, []).append(item)

    class_representatives: list[tuple[_Candidate, int]] = []
    for members in classes.values():
        representative = min(members, key=lambda item: item.score)
        class_representatives.append((representative, len(members)))

    best_score = min(item.score for item, _count in class_representatives)
    best = [
        (item, count)
        for item, count in class_representatives
        if item.score == best_score
    ]
    if len(best) != 1:
        return None
    item, count = best[0]
    return _SelectedClass(
        alias=item.alias,
        shape_class=item.shape_class,
        schema=item.schema,
        schema_sha256=item.schema_sha256,
        leaf_count=item.leaf_count,
        matched_leaf_count=item.matched_leaf_count,
        content_digest_sha256=item.content_digest_sha256,
        scope_class=item.scope_class,
        scope_distance=item.scope_distance,
        equivalent_occurrence_count=count,
        candidate_class_count=len(class_representatives),
    )


def _content_structure(
    html: str,
    *,
    key: bytes,
) -> dict[str, object]:
    initial_state_text = _extract_initial_state(html)
    if initial_state_text is None:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_INITIAL_STATE_MISSING"
        )
    try:
        initial_state = json.loads(initial_state_text)
    except json.JSONDecodeError as exc:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_INITIAL_STATE_JSON_INVALID"
        ) from exc

    visible = _visible_fingerprints(html, key=key)
    targets: dict[str, dict[str, object]] = {}
    private_targets: dict[str, dict[str, object]] = {}
    for section, aliases in _TARGETS.items():
        candidates = _candidate_occurrences(
            initial_state,
            aliases,
            visible=visible,
            key=key,
        )
        selected = _select_candidate_class(
            candidates,
            minimum_matched_leaves=_MIN_MATCHED_LEAVES[section],
        )
        safe_item: dict[str, object] = {
            "candidate_occurrence_count": len(candidates),
            "selected": selected is not None,
        }
        private_item = dict(safe_item)
        if selected is not None:
            details = {
                "selected_native_candidate_alias": selected.alias,
                "shape_class": selected.shape_class,
                "schema_sha256": selected.schema_sha256,
                "schema_field_count": _schema_field_count(selected.schema),
                "leaf_count": selected.leaf_count,
                "matched_leaf_count": selected.matched_leaf_count,
                "content_digest_sha256": selected.content_digest_sha256,
                "scope_class": selected.scope_class,
                "scope_distance": selected.scope_distance,
                "equivalent_occurrence_count": selected.equivalent_occurrence_count,
                "candidate_class_count": selected.candidate_class_count,
            }
            safe_item.update(details)
            private_item.update(details)
            private_item["schema"] = dict(selected.schema)
        targets[section] = safe_item
        private_targets[section] = private_item

    safe_payload = {"targets": targets}
    private_payload = {"targets": private_targets}
    return {
        "safe_structure_sha256": "sha256:" + stable_hash(safe_payload),
        "private_structure_sha256": "sha256:" + stable_hash(private_payload),
        "safe": safe_payload,
        "private": private_payload,
    }


def _validate_m36_report(
    report: Mapping[str, object],
    *,
    source_sha256: str,
) -> dict[str, Mapping[str, object]]:
    if source_sha256.casefold() != EXPECTED_M36_REPORT_SHA256:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_SOURCE_M36_REPORT_SHA256_INVALID"
        )
    expected = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": (
            "current-hh-native-canonical-value-schema-refinement-v1"
        ),
        "source_m25_authenticated_get_count": 8,
        "m36_authenticated_get_count": 0,
        "hh_request_methods": [],
        "hh_page_navigation_count": 0,
        "required_section_count": 7,
        "source_mapping_complete": True,
        "native_value_schema_ready_count": 4,
        "direct_serialization_rule_ready_count": 0,
        "unresolved_value_schema_sections": ["summary", "experience", "education"],
        "unresolved_serialization_sections": list(_SECTION_ORDER),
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
    for name, value in expected.items():
        if report.get(name) != value:
            raise CurrentNativeValueSchemaContentCorrelationError(
                "M37_M36_" + name.upper() + "_INVALID"
            )
    if report.get("source_m35_report_sha256") != EXPECTED_M35_REPORT_SHA256:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_M36_SOURCE_M35_REPORT_SHA256_INVALID"
        )

    raw_sections = report.get("sections")
    if not isinstance(raw_sections, list) or len(raw_sections) != 7:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_M36_SECTIONS_INVALID"
        )
    sections: dict[str, Mapping[str, object]] = {}
    for raw in raw_sections:
        if not isinstance(raw, Mapping):
            raise CurrentNativeValueSchemaContentCorrelationError(
                "M37_M36_SECTION_INVALID"
            )
        section = raw.get("section")
        if not isinstance(section, str) or section in sections:
            raise CurrentNativeValueSchemaContentCorrelationError(
                "M37_M36_SECTION_INVALID"
            )
        sections[section] = raw
    if set(sections) != set(_SECTION_ORDER):
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_M36_SECTION_SET_INVALID"
        )
    return sections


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
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_CAPTURE_" + exc.code
        ) from exc


def _require_request_budget(count: int) -> None:
    if count > _MAX_AUTHENTICATED_GETS:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_REQUEST_BUDGET_EXCEEDED"
        )


def _validate_read_pair(
    reads: Sequence[Mapping[str, object]],
) -> None:
    if len(reads) != 2:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_READ_PAIR_INVALID"
        )
    first, second = reads
    if first.get("private_structure_sha256") != second.get("private_structure_sha256"):
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_SAMPLE_STRUCTURE_DRIFT"
        )


def _target_from_read(
    read: Mapping[str, object],
    section: str,
    *,
    private: bool,
) -> Mapping[str, object]:
    container = read.get("private" if private else "safe")
    if not isinstance(container, Mapping):
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_STRUCTURE_CONTAINER_INVALID"
        )
    targets = container.get("targets")
    if not isinstance(targets, Mapping):
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_STRUCTURE_TARGETS_INVALID"
        )
    target = targets.get(section)
    if not isinstance(target, Mapping):
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_STRUCTURE_TARGET_INVALID:" + section
        )
    return target


def _merge_target_schemas(
    private_reads: Sequence[Mapping[str, object]],
    section: str,
) -> tuple[dict[str, object] | None, str | None, str | None]:
    schemas: list[Mapping[str, object]] = []
    aliases: list[str] = []
    shapes: list[str] = []
    for read in private_reads:
        item = _target_from_read(read, section, private=True)
        if item.get("selected") is not True:
            return None, None, None
        schema = item.get("schema")
        alias = item.get("selected_native_candidate_alias")
        shape = item.get("shape_class")
        if (
            not isinstance(schema, Mapping)
            or not isinstance(alias, str)
            or not isinstance(shape, str)
        ):
            return None, None, None
        schemas.append(schema)
        aliases.append(alias)
        shapes.append(shape)
    if len(set(aliases)) != 1 or len(set(shapes)) != 1:
        return None, None, None

    merged: dict[str, object] = dict(schemas[0])
    for schema in schemas[1:]:
        candidate = _merge_schema(merged, schema)
        if candidate is None:
            return None, None, None
        merged = candidate
    return merged, aliases[0], shapes[0]


def run_current_native_value_schema_content_correlation(
    m36_report: Mapping[str, object],
    *,
    source_m36_report_sha256: str,
    fetcher: BrowserGetOnlyCapture,
    sample_limit: int = 3,
    sleeper: Callable[[float], None] = time.sleep,
    run_key: bytes | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    if type(sample_limit) is not int or sample_limit != _MAX_SAMPLE_RESUMES:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_SAMPLE_LIMIT_INVALID"
        )
    if run_key is not None and (
        not isinstance(run_key, bytes) or len(run_key) < 16
    ):
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_RUN_KEY_INVALID"
        )

    m36_sections = _validate_m36_report(
        m36_report,
        source_sha256=source_m36_report_sha256,
    )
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
            raise CurrentNativeValueSchemaContentCorrelationError(
                "M37_INVENTORY_RESUME_ID_NOT_FOUND"
            )
        inventory_sets.append(resume_ids)

    if inventory_sets[0] != inventory_sets[1]:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_INVENTORY_IDENTITY_DRIFT"
        )
    discovered_ids = inventory_sets[0]
    if len(discovered_ids) != 5:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_DISCOVERED_RESUME_COUNT_DRIFT"
        )

    private_samples: list[dict[str, object]] = []
    stable_structure_count = 0
    first_private_reads: list[Mapping[str, object]] = []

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
            reads.append(_content_structure(html, key=key))
        _validate_read_pair(reads)
        stable_structure_count += 1
        first_private_reads.append(reads[0])
        private_samples.append(
            {
                "resume_ref": _opaque_resume_ref(resume_id, key=key),
                "structure_equal": True,
                "reads": [
                    {
                        "private_structure_sha256": item["private_structure_sha256"],
                        "targets": item["private"]["targets"],
                    }
                    for item in reads
                ],
            }
        )

    if request_count != 8 or stable_structure_count != 3:
        raise CurrentNativeValueSchemaContentCorrelationError(
            "M37_ACQUISITION_ACCOUNTING_INVALID"
        )

    resolved_targets: dict[str, dict[str, object]] = {}
    for section in _TARGETS:
        merged_schema, native_alias, shape = _merge_target_schemas(
            first_private_reads,
            section,
        )
        ready = merged_schema is not None and native_alias is not None and shape is not None

        safe_samples: list[dict[str, object]] = []
        for read in first_private_reads:
            item = _target_from_read(read, section, private=False)
            safe_samples.append(
                {
                    name: item.get(name)
                    for name in (
                        "candidate_occurrence_count",
                        "selected",
                        "selected_native_candidate_alias",
                        "shape_class",
                        "schema_sha256",
                        "schema_field_count",
                        "leaf_count",
                        "matched_leaf_count",
                        "scope_class",
                        "scope_distance",
                        "equivalent_occurrence_count",
                        "candidate_class_count",
                    )
                    if name in item
                }
            )

        resolved_targets[section] = {
            "ready": ready,
            "selected_native_candidate_alias": native_alias,
            "canonical_value_shape_class": shape,
            "canonical_value_schema_sha256": (
                None
                if merged_schema is None
                else "sha256:" + stable_hash(merged_schema)
            ),
            "canonical_schema_field_count": (
                None if merged_schema is None else _schema_field_count(merged_schema)
            ),
            "sample_evidence": safe_samples,
        }

    sections: list[dict[str, object]] = []
    value_schema_ready_count = 0
    unresolved_value_schema_sections: list[str] = []
    for section in _SECTION_ORDER:
        prior = m36_sections[section]
        if section not in _TARGETS:
            ready = prior.get("canonical_value_schema_ready") is True
            shape = prior.get("canonical_value_shape_class")
            schema_sha = prior.get("canonical_value_schema_sha256")
            if (
                not ready
                or not isinstance(shape, str)
                or not isinstance(schema_sha, str)
            ):
                raise CurrentNativeValueSchemaContentCorrelationError(
                    "M37_M36_INHERITED_SCHEMA_INVALID:" + section
                )
            item = {
                "section": section,
                "structural_alias": prior.get("structural_alias"),
                "schema_source": "M36_ACCEPTED",
                "canonical_value_schema_ready": True,
                "canonical_value_shape_class": shape,
                "canonical_value_schema_sha256": schema_sha,
                "canonical_schema_field_count": prior.get("descendant_field_count"),
                "content_correlation_sample_support_count": 0,
                "serialization_blocker": prior.get("serialization_blocker"),
            }
        else:
            evidence = resolved_targets[section]
            ready = bool(evidence["ready"])
            item = {
                "section": section,
                "structural_alias": prior.get("structural_alias"),
                "schema_source": "M37_CONTENT_CORRELATION",
                "canonical_value_schema_ready": ready,
                "canonical_value_shape_class": evidence[
                    "canonical_value_shape_class"
                ],
                "canonical_value_schema_sha256": evidence[
                    "canonical_value_schema_sha256"
                ],
                "canonical_schema_field_count": evidence[
                    "canonical_schema_field_count"
                ],
                "selected_native_candidate_alias": evidence[
                    "selected_native_candidate_alias"
                ],
                "content_correlation_sample_support_count": 3 if ready else 0,
                "sample_evidence": evidence["sample_evidence"],
                "serialization_blocker": (
                    "MASTER_TO_NATIVE_SERIALIZATION_RULE_UNRESOLVED"
                    if ready
                    else "HH_NATIVE_VALUE_SCHEMA_UNRESOLVED"
                ),
            }
        value_schema_ready_count += int(ready)
        if not ready:
            unresolved_value_schema_sections.append(section)
        sections.append(item)

    safe_report = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M37_CONTENT_CORRELATED_VALUE_SCHEMA_CONTRACT_REF,
        "authorization_ref": M23_AUTHORIZATION_REF,
        "source_m36_report_sha256": source_m36_report_sha256.casefold(),
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY",
        "discovered_resume_count": len(discovered_ids),
        "sampled_resume_count": sample_limit,
        "stable_structure_count": stable_structure_count,
        "authenticated_get_count": request_count,
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "required_section_count": 7,
        "source_mapping_complete": True,
        "native_value_schema_ready_count": value_schema_ready_count,
        "direct_serialization_rule_ready_count": 0,
        "unresolved_value_schema_sections": unresolved_value_schema_sections,
        "unresolved_serialization_sections": list(_SECTION_ORDER),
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
    private_packet = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": M37_CONTENT_CORRELATED_VALUE_SCHEMA_CONTRACT_REF,
        "authorization_ref": M23_AUTHORIZATION_REF,
        "source_m36_report_sha256": source_m36_report_sha256.casefold(),
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY",
        "discovered_resume_count": len(discovered_ids),
        "sampled_resume_count": sample_limit,
        "stable_structure_count": stable_structure_count,
        "authenticated_get_count": request_count,
        "hh_request_methods": ["GET"],
        "hh_page_navigation_count": 0,
        "samples": private_samples,
        "raw_html_persisted_count": 0,
        "raw_resume_id_persisted_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }
    return safe_report, private_packet


def stopped_safe_report(error: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "STOPPED_SAFE",
        "source_contract_ref": M37_CONTENT_CORRELATED_VALUE_SCHEMA_CONTRACT_REF,
        "authorization_ref": M23_AUTHORIZATION_REF,
        "acquisition_mode": "USER_LOCAL_BROWSER_EXTENSION_AUTHENTICATED_GET_ONLY",
        "authenticated_get_count": 0,
        "hh_request_methods": [],
        "hh_page_navigation_count": 0,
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
        "error": error,
    }


__all__ = [
    "EXPECTED_M36_REPORT_SHA256",
    "M37_CONTENT_CORRELATED_VALUE_SCHEMA_CONTRACT_REF",
    "CurrentNativeValueSchemaContentCorrelationError",
    "run_current_native_value_schema_content_correlation",
    "stopped_safe_report",
]
