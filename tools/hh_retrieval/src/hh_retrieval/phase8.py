from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .phase5 import MAX_PHASE5_PAGE_INDEX

PHASE8_SCHEMA_VERSION = 1
PHASE8_CONVERGENCE_POLICY = "phase6-strict-full-reread-v1"
PHASE8_SORTING = "publication_time_desc"
CONTROL_ONLY_STAGE = "RAW_BEFORE_L0_L1"
CONTROL_GROUND_TRUTH_DESTINATION = "PHASE10_GROUND_TRUTH"
CONTROL_SELECTOR_KIND = "professional_role_filter_cluster"
CONTROL_PARTITION_STRATEGY = "geography_x_professional_scope"
CONTROL_SAMPLE_RULE = "ALL_IF_LE_SAMPLE_SIZE_ELSE_RANDOM_SAMPLE_SIZE"
CONTROL_SAMPLE_ALGORITHM = "sha256_seed_rank_v1"
MAX_MANIFEST_BYTES = 1_000_000

REQUIRED_PRECISION_FAMILIES = frozenset(
    {
        "project",
        "it_project",
        "technical_project",
        "delivery",
        "service_delivery",
        "implementation",
        "integration",
        "russian_pm",
        "russian_implementation",
        "launch_discovery",
        "onboarding_discovery",
        "client_integration_discovery",
    }
)
REQUIRED_GEOGRAPHY_LANES = frozenset({"moscow_accepted_formats", "russia_remote"})
REQUIRED_CONTROL_PROFESSIONAL_SCOPE = frozenset(
    {"project_management", "delivery", "implementation", "integration"}
)
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_VACANCY_ID = re.compile(r"^[1-9][0-9]*$")


class Phase8Error(RuntimeError):
    """Base error for Phase 8 design/manifest failures."""


class Phase8InputError(ValueError):
    """Raised when a Phase 8 manifest or raw-ID input violates the contract."""


class ScopeRevisionMismatch(Phase8Error):
    """Raised when scope semantics change without a new scope_revision."""


@dataclass(frozen=True, slots=True)
class PrecisionLane:
    lane_id: str
    family: str
    search_text: str


@dataclass(frozen=True, slots=True)
class GeographyLane:
    lane_id: str
    location_scope: str
    work_format_scope: str


@dataclass(frozen=True, slots=True)
class ControlDesign:
    control_id: str
    selector_kind: str
    professional_scope: tuple[str, ...]
    recency_days: int
    geography_lane_ids: tuple[str, ...]
    partition_strategy: str
    sample_rule: str
    sample_size: int
    random_seed: int


@dataclass(frozen=True, slots=True)
class Phase8ScopeManifest:
    schema_version: int
    scope_revision: str
    precision_lanes: tuple[PrecisionLane, ...]
    geography_lanes: tuple[GeographyLane, ...]
    control: ControlDesign
    sorting: str
    max_page: int
    convergence_policy: str
    control_only_stage: str
    control_ground_truth_destination: str


@dataclass(frozen=True, slots=True)
class PrecisionPartitionBlueprint:
    query_id: str
    partition_id: str
    lane_id: str
    family: str
    search_text: str
    geography_lane_id: str
    sorting: str
    max_page: int


@dataclass(frozen=True, slots=True)
class ControlPartitionBlueprint:
    query_id: str
    partition_id: str
    control_id: str
    professional_scope: str
    geography_lane_id: str
    recency_days: int
    sorting: str
    max_page: int


@dataclass(frozen=True, slots=True)
class ControlOnlySelection:
    raw_precision_count: int
    raw_control_count: int
    control_only_count: int
    selected_count: int
    selected_ids: tuple[str, ...]
    sample_rule: str
    sample_algorithm: str
    sample_size: int
    random_seed: int

    def safe_summary(self) -> dict[str, object]:
        return {
            "raw_precision_count": self.raw_precision_count,
            "raw_control_count": self.raw_control_count,
            "control_only_count": self.control_only_count,
            "selected_count": self.selected_count,
            "sample_rule": self.sample_rule,
            "sample_algorithm": self.sample_algorithm,
            "sample_size": self.sample_size,
            "random_seed": self.random_seed,
            "selected_ids_digest": _digest_ids(self.selected_ids),
        }


@dataclass(frozen=True, slots=True)
class Phase8DesignSummary:
    state: str
    schema_version: int
    scope_revision: str
    semantic_fingerprint: str
    manifest_fingerprint: str
    precision_lane_count: int
    precision_partition_count: int
    control_partition_count: int
    geography_lane_ids: tuple[str, ...]
    recency_days: int
    sample_rule: str
    sample_algorithm: str
    sample_size: int
    random_seed: int
    max_page: int
    convergence_policy: str

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "schema_version": self.schema_version,
            "scope_revision": self.scope_revision,
            "semantic_fingerprint": self.semantic_fingerprint,
            "manifest_fingerprint": self.manifest_fingerprint,
            "precision_lane_count": self.precision_lane_count,
            "precision_partition_count": self.precision_partition_count,
            "control_partition_count": self.control_partition_count,
            "geography_lane_ids": list(self.geography_lane_ids),
            "recency_days": self.recency_days,
            "sample_rule": self.sample_rule,
            "sample_algorithm": self.sample_algorithm,
            "sample_size": self.sample_size,
            "random_seed": self.random_seed,
            "max_page": self.max_page,
            "convergence_policy": self.convergence_policy,
        }


def load_manifest(path: str | Path) -> Phase8ScopeManifest:
    manifest_path = Path(path)
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise Phase8InputError("Phase 8 manifest must be a regular non-symlink file.")
    if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise Phase8InputError("Phase 8 manifest exceeds the size limit.")
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise Phase8InputError("Phase 8 manifest must be valid UTF-8.") from exc
    try:
        value = json.loads(raw, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise Phase8InputError("Phase 8 manifest must contain strict JSON.") from exc
    return manifest_from_mapping(value)


def manifest_from_mapping(value: object) -> Phase8ScopeManifest:
    root = _require_mapping(value, "manifest")
    _require_exact_keys(
        root,
        {
            "schema_version",
            "scope_revision",
            "precision_lanes",
            "geography_lanes",
            "control",
            "sorting",
            "max_page",
            "convergence_policy",
            "control_only_stage",
            "control_ground_truth_destination",
        },
        "manifest",
    )

    precision_values = _require_sequence(root["precision_lanes"], "precision_lanes")
    geography_values = _require_sequence(root["geography_lanes"], "geography_lanes")

    precision_lanes = tuple(_precision_lane(item) for item in precision_values)
    geography_lanes = tuple(_geography_lane(item) for item in geography_values)
    control = _control_design(root["control"])

    manifest = Phase8ScopeManifest(
        schema_version=_require_int(root["schema_version"], "schema_version"),
        scope_revision=_require_id(root["scope_revision"], "scope_revision"),
        precision_lanes=precision_lanes,
        geography_lanes=geography_lanes,
        control=control,
        sorting=_require_text(root["sorting"], "sorting", max_chars=128),
        max_page=_require_int(root["max_page"], "max_page"),
        convergence_policy=_require_text(
            root["convergence_policy"], "convergence_policy", max_chars=128
        ),
        control_only_stage=_require_text(
            root["control_only_stage"], "control_only_stage", max_chars=128
        ),
        control_ground_truth_destination=_require_text(
            root["control_ground_truth_destination"],
            "control_ground_truth_destination",
            max_chars=128,
        ),
    )
    validate_manifest(manifest)
    return manifest


def validate_manifest(manifest: Phase8ScopeManifest) -> None:
    if manifest.schema_version != PHASE8_SCHEMA_VERSION:
        raise Phase8InputError("Unsupported Phase 8 manifest schema version.")
    _require_id(manifest.scope_revision, "scope_revision")

    if manifest.sorting != PHASE8_SORTING:
        raise Phase8InputError("Phase 8 sorting must remain publication_time_desc.")
    if (
        isinstance(manifest.max_page, bool)
        or not isinstance(manifest.max_page, int)
        or manifest.max_page < 0
        or manifest.max_page > MAX_PHASE5_PAGE_INDEX
    ):
        raise Phase8InputError(
            f"Phase 8 max_page must be an integer from 0 to {MAX_PHASE5_PAGE_INDEX}."
        )
    if manifest.convergence_policy != PHASE8_CONVERGENCE_POLICY:
        raise Phase8InputError("Phase 8 must preserve the accepted Phase 6 convergence policy.")
    if manifest.control_only_stage != CONTROL_ONLY_STAGE:
        raise Phase8InputError("control-only must be computed from raw IDs before L0/L1.")
    if manifest.control_ground_truth_destination != CONTROL_GROUND_TRUTH_DESTINATION:
        raise Phase8InputError("Declared control-only sample must hand off directly to Phase 10.")

    if not manifest.precision_lanes:
        raise Phase8InputError("Phase 8 precision matrix must not be empty.")
    lane_ids: set[str] = set()
    families: set[str] = set()
    for lane in manifest.precision_lanes:
        _require_id(lane.lane_id, "precision lane_id")
        _require_id(lane.family, "precision family")
        _require_text(lane.search_text, "precision search_text", max_chars=200)
        if lane.lane_id in lane_ids:
            raise Phase8InputError("Phase 8 precision lane_id values must be unique.")
        lane_ids.add(lane.lane_id)
        families.add(lane.family)
    missing_families = REQUIRED_PRECISION_FAMILIES - families
    if missing_families:
        missing = ", ".join(sorted(missing_families))
        raise Phase8InputError(f"Phase 8 precision matrix is missing required families: {missing}.")

    if not manifest.geography_lanes:
        raise Phase8InputError("Phase 8 geography design must not be empty.")
    geography_by_id: dict[str, GeographyLane] = {}
    for lane in manifest.geography_lanes:
        _require_id(lane.lane_id, "geography lane_id")
        _require_id(lane.location_scope, "geography location_scope")
        _require_id(lane.work_format_scope, "geography work_format_scope")
        if lane.lane_id in geography_by_id:
            raise Phase8InputError("Phase 8 geography lane_id values must be unique.")
        geography_by_id[lane.lane_id] = lane
    missing_geography = REQUIRED_GEOGRAPHY_LANES - geography_by_id.keys()
    if missing_geography:
        missing = ", ".join(sorted(missing_geography))
        raise Phase8InputError(f"Phase 8 geography design is missing required lanes: {missing}.")

    moscow = geography_by_id["moscow_accepted_formats"]
    if moscow.location_scope != "moscow" or moscow.work_format_scope != "accepted_formats":
        raise Phase8InputError("Moscow geography lane semantics changed without a new contract.")
    russia_remote = geography_by_id["russia_remote"]
    if russia_remote.location_scope != "russia" or russia_remote.work_format_scope != "remote_only":
        raise Phase8InputError("Russia-remote geography lane semantics changed without a new contract.")

    control = manifest.control
    _require_id(control.control_id, "control_id")
    if control.selector_kind != CONTROL_SELECTOR_KIND:
        raise Phase8InputError("Phase 8 control must use the independent professional-role selector.")
    if control.partition_strategy != CONTROL_PARTITION_STRATEGY:
        raise Phase8InputError("Unsupported Phase 8 control partition strategy.")
    if control.sample_rule != CONTROL_SAMPLE_RULE:
        raise Phase8InputError("Unsupported Phase 8 control sample rule.")
    if (
        isinstance(control.recency_days, bool)
        or not isinstance(control.recency_days, int)
        or control.recency_days < 1
        or control.recency_days > 90
    ):
        raise Phase8InputError("Phase 8 control recency_days must be from 1 to 90.")
    if (
        isinstance(control.sample_size, bool)
        or not isinstance(control.sample_size, int)
        or control.sample_size < 1
        or control.sample_size > 500
    ):
        raise Phase8InputError("Phase 8 control sample_size must be from 1 to 500.")
    if (
        isinstance(control.random_seed, bool)
        or not isinstance(control.random_seed, int)
        or control.random_seed < 0
        or control.random_seed > (2**63 - 1)
    ):
        raise Phase8InputError("Phase 8 control random_seed must be a non-negative 63-bit integer.")

    professional_scope = set(control.professional_scope)
    if len(professional_scope) != len(control.professional_scope):
        raise Phase8InputError("Phase 8 control professional_scope must not contain duplicates.")
    for value in control.professional_scope:
        _require_id(value, "control professional_scope")
    missing_professional = REQUIRED_CONTROL_PROFESSIONAL_SCOPE - professional_scope
    if missing_professional:
        missing = ", ".join(sorted(missing_professional))
        raise Phase8InputError(f"Phase 8 control scope is missing required clusters: {missing}.")

    control_geography = set(control.geography_lane_ids)
    if len(control_geography) != len(control.geography_lane_ids):
        raise Phase8InputError("Phase 8 control geography_lane_ids must not contain duplicates.")
    if not REQUIRED_GEOGRAPHY_LANES.issubset(control_geography):
        raise Phase8InputError("Phase 8 control must cover both mandatory geography lanes.")
    unknown_geography = control_geography - geography_by_id.keys()
    if unknown_geography:
        unknown = ", ".join(sorted(unknown_geography))
        raise Phase8InputError(f"Phase 8 control references unknown geography lanes: {unknown}.")


def semantic_fingerprint(manifest: Phase8ScopeManifest) -> str:
    payload = _canonical_payload(manifest, include_scope_revision=False)
    return _digest_json(payload)


def manifest_fingerprint(manifest: Phase8ScopeManifest) -> str:
    payload = _canonical_payload(manifest, include_scope_revision=True)
    return _digest_json(payload)


def assert_scope_transition(
    previous: Phase8ScopeManifest,
    candidate: Phase8ScopeManifest,
) -> None:
    validate_manifest(previous)
    validate_manifest(candidate)
    if (
        previous.scope_revision == candidate.scope_revision
        and semantic_fingerprint(previous) != semantic_fingerprint(candidate)
    ):
        raise ScopeRevisionMismatch(
            "Phase 8 scope semantics changed under the same scope_revision; create a new revision."
        )


def precision_partition_blueprints(
    manifest: Phase8ScopeManifest,
) -> tuple[PrecisionPartitionBlueprint, ...]:
    validate_manifest(manifest)
    result: list[PrecisionPartitionBlueprint] = []
    for lane in sorted(manifest.precision_lanes, key=lambda item: item.lane_id):
        for geography in sorted(manifest.geography_lanes, key=lambda item: item.lane_id):
            result.append(
                PrecisionPartitionBlueprint(
                    query_id=f"p8-{lane.lane_id}",
                    partition_id=geography.lane_id,
                    lane_id=lane.lane_id,
                    family=lane.family,
                    search_text=lane.search_text,
                    geography_lane_id=geography.lane_id,
                    sorting=manifest.sorting,
                    max_page=manifest.max_page,
                )
            )
    return tuple(result)


def control_partition_blueprints(
    manifest: Phase8ScopeManifest,
) -> tuple[ControlPartitionBlueprint, ...]:
    validate_manifest(manifest)
    result: list[ControlPartitionBlueprint] = []
    for professional_scope in sorted(manifest.control.professional_scope):
        for geography_lane_id in sorted(manifest.control.geography_lane_ids):
            result.append(
                ControlPartitionBlueprint(
                    query_id=f"c8-{manifest.control.control_id}-{professional_scope}",
                    partition_id=geography_lane_id,
                    control_id=manifest.control.control_id,
                    professional_scope=professional_scope,
                    geography_lane_id=geography_lane_id,
                    recency_days=manifest.control.recency_days,
                    sorting=manifest.sorting,
                    max_page=manifest.max_page,
                )
            )
    return tuple(result)


def derive_control_only(
    raw_precision_ids: Iterable[str],
    raw_control_ids: Iterable[str],
) -> tuple[str, ...]:
    precision = _normalize_raw_ids(raw_precision_ids, "raw_precision_ids")
    control = _normalize_raw_ids(raw_control_ids, "raw_control_ids")
    return tuple(sorted(control - precision, key=int))


def select_control_only_sample(
    raw_precision_ids: Iterable[str],
    raw_control_ids: Iterable[str],
    control: ControlDesign,
) -> ControlOnlySelection:
    precision = _normalize_raw_ids(raw_precision_ids, "raw_precision_ids")
    control_ids = _normalize_raw_ids(raw_control_ids, "raw_control_ids")
    control_only = tuple(sorted(control_ids - precision, key=int))
    if control.sample_rule != CONTROL_SAMPLE_RULE:
        raise Phase8InputError("Unsupported Phase 8 control sample rule.")
    if (
        isinstance(control.sample_size, bool)
        or not isinstance(control.sample_size, int)
        or control.sample_size < 1
        or control.sample_size > 500
    ):
        raise Phase8InputError("Phase 8 control sample_size must be from 1 to 500.")
    if (
        isinstance(control.random_seed, bool)
        or not isinstance(control.random_seed, int)
        or control.random_seed < 0
        or control.random_seed > (2**63 - 1)
    ):
        raise Phase8InputError("Phase 8 control random_seed must be a non-negative 63-bit integer.")
    if len(control_only) <= control.sample_size:
        selected = control_only
    else:
        selected = _select_by_seeded_sha256_rank(
            control_only,
            sample_size=control.sample_size,
            random_seed=control.random_seed,
        )
    return ControlOnlySelection(
        raw_precision_count=len(precision),
        raw_control_count=len(control_ids),
        control_only_count=len(control_only),
        selected_count=len(selected),
        selected_ids=selected,
        sample_rule=control.sample_rule,
        sample_algorithm=CONTROL_SAMPLE_ALGORITHM,
        sample_size=control.sample_size,
        random_seed=control.random_seed,
    )


def build_design_summary(manifest: Phase8ScopeManifest) -> Phase8DesignSummary:
    validate_manifest(manifest)
    precision = precision_partition_blueprints(manifest)
    control = control_partition_blueprints(manifest)
    return Phase8DesignSummary(
        state="PHASE8_DESIGN_PASS",
        schema_version=manifest.schema_version,
        scope_revision=manifest.scope_revision,
        semantic_fingerprint=semantic_fingerprint(manifest),
        manifest_fingerprint=manifest_fingerprint(manifest),
        precision_lane_count=len(manifest.precision_lanes),
        precision_partition_count=len(precision),
        control_partition_count=len(control),
        geography_lane_ids=tuple(sorted(lane.lane_id for lane in manifest.geography_lanes)),
        recency_days=manifest.control.recency_days,
        sample_rule=manifest.control.sample_rule,
        sample_algorithm=CONTROL_SAMPLE_ALGORITHM,
        sample_size=manifest.control.sample_size,
        random_seed=manifest.control.random_seed,
        max_page=manifest.max_page,
        convergence_policy=manifest.convergence_policy,
    )


def _precision_lane(value: object) -> PrecisionLane:
    item = _require_mapping(value, "precision lane")
    _require_exact_keys(item, {"lane_id", "family", "search_text"}, "precision lane")
    return PrecisionLane(
        lane_id=_require_id(item["lane_id"], "precision lane_id"),
        family=_require_id(item["family"], "precision family"),
        search_text=_require_text(item["search_text"], "precision search_text", max_chars=200),
    )


def _geography_lane(value: object) -> GeographyLane:
    item = _require_mapping(value, "geography lane")
    _require_exact_keys(
        item,
        {"lane_id", "location_scope", "work_format_scope"},
        "geography lane",
    )
    return GeographyLane(
        lane_id=_require_id(item["lane_id"], "geography lane_id"),
        location_scope=_require_id(item["location_scope"], "geography location_scope"),
        work_format_scope=_require_id(item["work_format_scope"], "geography work_format_scope"),
    )


def _control_design(value: object) -> ControlDesign:
    item = _require_mapping(value, "control")
    _require_exact_keys(
        item,
        {
            "control_id",
            "selector_kind",
            "professional_scope",
            "recency_days",
            "geography_lane_ids",
            "partition_strategy",
            "sample_rule",
            "sample_size",
            "random_seed",
        },
        "control",
    )
    professional = _require_sequence(item["professional_scope"], "control professional_scope")
    geography = _require_sequence(item["geography_lane_ids"], "control geography_lane_ids")
    return ControlDesign(
        control_id=_require_id(item["control_id"], "control_id"),
        selector_kind=_require_id(item["selector_kind"], "control selector_kind"),
        professional_scope=tuple(
            _require_id(part, "control professional_scope") for part in professional
        ),
        recency_days=_require_int(item["recency_days"], "control recency_days"),
        geography_lane_ids=tuple(
            _require_id(part, "control geography_lane_id") for part in geography
        ),
        partition_strategy=_require_id(item["partition_strategy"], "control partition_strategy"),
        sample_rule=_require_id(item["sample_rule"], "control sample_rule"),
        sample_size=_require_int(item["sample_size"], "control sample_size"),
        random_seed=_require_int(item["random_seed"], "control random_seed"),
    )


def _canonical_payload(
    manifest: Phase8ScopeManifest,
    *,
    include_scope_revision: bool,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": manifest.schema_version,
        "precision_lanes": [
            {
                "lane_id": lane.lane_id,
                "family": lane.family,
                "search_text": lane.search_text,
            }
            for lane in sorted(manifest.precision_lanes, key=lambda item: item.lane_id)
        ],
        "geography_lanes": [
            {
                "lane_id": lane.lane_id,
                "location_scope": lane.location_scope,
                "work_format_scope": lane.work_format_scope,
            }
            for lane in sorted(manifest.geography_lanes, key=lambda item: item.lane_id)
        ],
        "control": {
            "control_id": manifest.control.control_id,
            "selector_kind": manifest.control.selector_kind,
            "professional_scope": sorted(manifest.control.professional_scope),
            "recency_days": manifest.control.recency_days,
            "geography_lane_ids": sorted(manifest.control.geography_lane_ids),
            "partition_strategy": manifest.control.partition_strategy,
            "sample_rule": manifest.control.sample_rule,
            "sample_algorithm": CONTROL_SAMPLE_ALGORITHM,
            "sample_size": manifest.control.sample_size,
            "random_seed": manifest.control.random_seed,
        },
        "sorting": manifest.sorting,
        "max_page": manifest.max_page,
        "convergence_policy": manifest.convergence_policy,
        "control_only_stage": manifest.control_only_stage,
        "control_ground_truth_destination": manifest.control_ground_truth_destination,
    }
    if include_scope_revision:
        payload["scope_revision"] = manifest.scope_revision
    return payload


def _normalize_raw_ids(values: Iterable[str], label: str) -> set[str]:
    if isinstance(values, (str, bytes, bytearray)):
        raise Phase8InputError(f"{label} must be an iterable of vacancy IDs, not scalar text.")
    result: set[str] = set()
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise Phase8InputError(f"{label} must be an iterable of vacancy IDs.") from exc
    for value in iterator:
        if not isinstance(value, str) or not _VACANCY_ID.fullmatch(value):
            raise Phase8InputError(
                f"{label} must contain canonical decimal HH vacancy IDs only."
            )
        result.add(value)
    return result


def _select_by_seeded_sha256_rank(
    vacancy_ids: Sequence[str],
    *,
    sample_size: int,
    random_seed: int,
) -> tuple[str, ...]:
    def rank(vacancy_id: str) -> tuple[bytes, int]:
        digest = hashlib.sha256(f"{random_seed}:{vacancy_id}".encode("ascii")).digest()
        return digest, int(vacancy_id)

    ranked = sorted(vacancy_ids, key=rank)
    return tuple(sorted(ranked[:sample_size], key=int))


def _digest_ids(ids: Sequence[str]) -> str:
    payload = "\n".join(ids).encode("ascii", errors="strict")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _digest_json(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _require_mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise Phase8InputError(f"{label} must be a JSON object.")
    if any(not isinstance(key, str) for key in value):
        raise Phase8InputError(f"{label} keys must be strings.")
    return value


def _require_sequence(value: object, label: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise Phase8InputError(f"{label} must be a JSON array.")
    return value


def _require_exact_keys(value: Mapping[str, Any], expected: set[str], label: str) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise Phase8InputError(f"{label} keys mismatch; missing={missing}, extra={extra}.")


def _require_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value):
        raise Phase8InputError(f"{label} must be a short safe identifier.")
    return value


def _require_text(value: object, label: str, *, max_chars: int) -> str:
    if not isinstance(value, str):
        raise Phase8InputError(f"{label} must be text.")
    text = value.strip()
    if not text or len(text) > max_chars:
        raise Phase8InputError(f"{label} must contain 1..{max_chars} characters.")
    return text


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise Phase8InputError(f"{label} must be an integer.")
    return value


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant is not allowed: {value}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase8-scope",
        description="Validate and fingerprint the pre-run HH Retrieval Phase 8 scope manifest.",
    )
    parser.add_argument("--manifest", required=True)
    parser.add_argument(
        "--previous-manifest",
        help="Optional prior manifest; same-revision semantic drift fails closed.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        manifest = load_manifest(args.manifest)
        if args.previous_manifest:
            previous = load_manifest(args.previous_manifest)
            assert_scope_transition(previous, manifest)
        print(json.dumps(build_design_summary(manifest).as_dict(), ensure_ascii=False, sort_keys=True))
        return 0
    except (Phase8InputError, ScopeRevisionMismatch) as exc:
        print(f"PHASE8_ERROR: {exc}", file=sys.stderr)
        return 3
    except OSError:
        print("PHASE8_ERROR: local manifest operation failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE8_ERROR: manifest validation failed safely.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
