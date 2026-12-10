from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse

from .phase5 import MAX_PHASE5_PAGE_INDEX
from .phase8 import Phase8ScopeManifest

OPERATOR_SCOPE_SCHEMA_VERSION = 1
OPERATOR_SCOPE_REVISION = "hh-operator-production-v1"
OPERATOR_PHASE8_SCOPE_REVISION = "phase8-v2-remediation"
OPERATOR_MAX_PAGE = 9
OPERATOR_SEARCH_PERIOD_DAYS = 30
OPERATOR_ITEMS_ON_PAGE = 50
OPERATOR_ORDER_BY = "publication_time"
OPERATOR_CONTROL_ROLE_IDS = ("107",)
OPERATOR_GEOGRAPHIES = ("moscow_accepted_formats", "russia_remote")
OPERATOR_PRECISION_LANE_IDS = frozenset(
    {
        "project-manager",
        "it-project-manager",
        "technical-project-manager",
        "delivery-manager",
        "service-delivery-manager",
        "implementation-manager",
        "integration-manager",
        "ru-manager-projects",
        "ru-project-lead",
        "ru-it-project-lead",
        "ru-implementation",
        "ru-integration-projects",
        "launch-discovery",
        "onboarding-discovery",
        "client-integration-discovery",
        "ru-project-administrator-delivery",
        "product-owner-1c-delivery",
    }
)
_MAX_CONFIG_BYTES = 64 * 1024


class OperatorScopeError(RuntimeError):
    """Raised when the production HH search scope is unsafe or inconsistent."""


@dataclass(frozen=True, slots=True)
class OperatorProductionScope:
    schema_version: int
    scope_revision: str
    phase8_scope_revision: str
    precision_lane_ids: tuple[str, ...]
    geography_lane_ids: tuple[str, ...]
    control_professional_role_ids: tuple[str, ...]
    max_page: int


@dataclass(frozen=True, slots=True)
class ProductionPartition:
    query_id: str
    partition_id: str
    base_url: str
    max_page: int


def load_operator_production_scope(
    path: str | Path,
    *,
    phase8_manifest: Phase8ScopeManifest,
) -> OperatorProductionScope:
    config_path = Path(path)
    if config_path.is_symlink() or not config_path.is_file():
        raise OperatorScopeError("Operator production scope must be a regular non-symlink file.")
    if config_path.stat().st_size > _MAX_CONFIG_BYTES:
        raise OperatorScopeError("Operator production scope exceeds the safe size limit.")
    try:
        raw = config_path.read_text(encoding="utf-8")
        value = json.loads(raw, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise OperatorScopeError("Operator production scope must contain strict UTF-8 JSON.") from exc
    if not isinstance(value, dict):
        raise OperatorScopeError("Operator production scope root must be an object.")
    expected_keys = {
        "schema_version",
        "scope_revision",
        "phase8_scope_revision",
        "precision_lane_ids",
        "geography_lane_ids",
        "control_professional_role_ids",
        "max_page",
    }
    if set(value) != expected_keys:
        raise OperatorScopeError("Operator production scope keys do not match the contract.")

    scope = OperatorProductionScope(
        schema_version=_require_int(value["schema_version"], "schema_version"),
        scope_revision=_require_text(value["scope_revision"], "scope_revision"),
        phase8_scope_revision=_require_text(
            value["phase8_scope_revision"], "phase8_scope_revision"
        ),
        precision_lane_ids=_require_text_sequence(
            value["precision_lane_ids"], "precision_lane_ids"
        ),
        geography_lane_ids=_require_text_sequence(
            value["geography_lane_ids"], "geography_lane_ids"
        ),
        control_professional_role_ids=_require_text_sequence(
            value["control_professional_role_ids"], "control_professional_role_ids"
        ),
        max_page=_require_int(value["max_page"], "max_page"),
    )
    _validate_scope(scope, phase8_manifest=phase8_manifest)
    return scope


def materialize_operator_partitions(
    scope: OperatorProductionScope,
    *,
    phase8_manifest: Phase8ScopeManifest,
) -> tuple[ProductionPartition, ...]:
    _validate_scope(scope, phase8_manifest=phase8_manifest)
    lane_by_id = {lane.lane_id: lane for lane in phase8_manifest.precision_lanes}
    result: list[ProductionPartition] = []

    for lane_id in sorted(scope.precision_lane_ids):
        lane = lane_by_id[lane_id]
        for geography_id in sorted(scope.geography_lane_ids):
            result.append(
                ProductionPartition(
                    query_id=f"op-precision-{lane_id}",
                    partition_id=geography_id,
                    base_url=_build_base_url(
                        geography_id=geography_id,
                        text=lane.search_text,
                        professional_role_ids=(),
                    ),
                    max_page=scope.max_page,
                )
            )

    for geography_id in sorted(scope.geography_lane_ids):
        result.append(
            ProductionPartition(
                query_id="op-control-project-management",
                partition_id=geography_id,
                base_url=_build_base_url(
                    geography_id=geography_id,
                    text=None,
                    professional_role_ids=scope.control_professional_role_ids,
                ),
                max_page=scope.max_page,
            )
        )

    identities = {(item.query_id, item.partition_id) for item in result}
    if len(result) != 36 or len(identities) != len(result):
        raise OperatorScopeError("Operator production partition schedule is inconsistent.")
    return tuple(result)


def _validate_scope(
    scope: OperatorProductionScope,
    *,
    phase8_manifest: Phase8ScopeManifest,
) -> None:
    if scope.schema_version != OPERATOR_SCOPE_SCHEMA_VERSION:
        raise OperatorScopeError("Unsupported Operator production scope schema version.")
    if scope.scope_revision != OPERATOR_SCOPE_REVISION:
        raise OperatorScopeError("Operator production scope revision drifted.")
    if scope.phase8_scope_revision != OPERATOR_PHASE8_SCOPE_REVISION:
        raise OperatorScopeError("Operator Phase 8 scope revision drifted.")
    if phase8_manifest.scope_revision != OPERATOR_PHASE8_SCOPE_REVISION:
        raise OperatorScopeError("Loaded Phase 8 manifest is not the production scope revision.")

    if len(scope.precision_lane_ids) != len(set(scope.precision_lane_ids)):
        raise OperatorScopeError("Operator precision lane IDs must be unique.")
    if set(scope.precision_lane_ids) != OPERATOR_PRECISION_LANE_IDS:
        raise OperatorScopeError("Operator precision lane set drifted from the accepted Phase 8 scope.")
    manifest_lane_ids = {lane.lane_id for lane in phase8_manifest.precision_lanes}
    if set(scope.precision_lane_ids) != manifest_lane_ids:
        raise OperatorScopeError("Operator precision lanes do not cover the Phase 8 production manifest.")

    if tuple(scope.geography_lane_ids) != OPERATOR_GEOGRAPHIES:
        raise OperatorScopeError("Operator geography scope drifted.")
    manifest_geographies = {lane.lane_id for lane in phase8_manifest.geography_lanes}
    if set(scope.geography_lane_ids) != manifest_geographies:
        raise OperatorScopeError("Operator geography scope disagrees with Phase 8.")

    if tuple(scope.control_professional_role_ids) != OPERATOR_CONTROL_ROLE_IDS:
        raise OperatorScopeError("Operator control professional-role mapping is unverified.")
    if "project_management" not in phase8_manifest.control.professional_scope:
        raise OperatorScopeError("Phase 8 no longer contains the verified Project Management control.")

    if (
        isinstance(scope.max_page, bool)
        or scope.max_page != OPERATOR_MAX_PAGE
        or scope.max_page != phase8_manifest.max_page
        or scope.max_page > MAX_PHASE5_PAGE_INDEX
    ):
        raise OperatorScopeError("Operator max_page drifted from the accepted bounded cap.")


def _build_base_url(
    *,
    geography_id: str,
    text: str | None,
    professional_role_ids: tuple[str, ...],
) -> str:
    if geography_id == "moscow_accepted_formats":
        area_id = "1"
        work_formats = ("ON_SITE", "HYBRID", "REMOTE")
    elif geography_id == "russia_remote":
        area_id = "113"
        work_formats = ("REMOTE",)
    else:
        raise OperatorScopeError("Unknown Operator geography.")

    pairs: list[tuple[str, str]] = []
    if text is not None:
        normalized = text.strip()
        if not normalized or len(normalized) > 200:
            raise OperatorScopeError("Operator precision text must be bounded and non-empty.")
        pairs.append(("text", normalized))
    for role_id in professional_role_ids:
        if role_id != "107":
            raise OperatorScopeError("Unverified professional_role cannot enter Operator scope.")
        pairs.append(("professional_role", role_id))
    pairs.append(("area", area_id))
    pairs.extend(("work_format", item) for item in work_formats)
    pairs.extend(
        [
            ("order_by", OPERATOR_ORDER_BY),
            ("search_period", str(OPERATOR_SEARCH_PERIOD_DAYS)),
            ("items_on_page", str(OPERATOR_ITEMS_ON_PAGE)),
            ("no_magic", "true"),
        ]
    )
    url = "https://hh.ru/search/vacancy?" + urlencode(pairs)
    _validate_materialized_url(url, precision=text is not None, geography_id=geography_id)
    return url


def _validate_materialized_url(url: str, *, precision: bool, geography_id: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "hh.ru" or parsed.path != "/search/vacancy":
        raise OperatorScopeError("Operator query left the accepted HH search surface.")
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise OperatorScopeError("Operator query contains forbidden URL components.")
    values: dict[str, list[str]] = {}
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        values.setdefault(key, []).append(value)
    if values.get("order_by") != [OPERATOR_ORDER_BY]:
        raise OperatorScopeError("Operator query lost publication-time ordering.")
    if values.get("search_period") != [str(OPERATOR_SEARCH_PERIOD_DAYS)]:
        raise OperatorScopeError("Operator query lost the bounded base recency.")
    if values.get("items_on_page") != [str(OPERATOR_ITEMS_ON_PAGE)]:
        raise OperatorScopeError("Operator query lost the accepted page size.")
    if values.get("no_magic") != ["true"]:
        raise OperatorScopeError("Operator precision/control query lost no_magic=true.")
    if precision:
        if len(values.get("text", [])) != 1 or "professional_role" in values:
            raise OperatorScopeError("Operator precision selector semantics drifted.")
    elif "text" in values or values.get("professional_role") != ["107"]:
        raise OperatorScopeError("Operator control selector semantics drifted.")
    if geography_id == "moscow_accepted_formats":
        if values.get("area") != ["1"] or values.get("work_format") != [
            "ON_SITE",
            "HYBRID",
            "REMOTE",
        ]:
            raise OperatorScopeError("Operator Moscow geography mapping drifted.")
    elif geography_id == "russia_remote":
        if values.get("area") != ["113"] or values.get("work_format") != ["REMOTE"]:
            raise OperatorScopeError("Operator Russia-remote geography mapping drifted.")


def _require_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise OperatorScopeError(f"{field} must be an integer.")
    return value


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise OperatorScopeError(f"{field} must be a bounded non-empty string.")
    return value


def _require_text_sequence(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise OperatorScopeError(f"{field} must be a non-empty array.")
    return tuple(_require_text(item, field) for item in value)


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"Non-finite JSON constant is not allowed: {value}")
