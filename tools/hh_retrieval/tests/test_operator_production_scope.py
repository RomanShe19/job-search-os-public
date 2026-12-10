from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

import pytest

from hh_retrieval.operational_runtime import (
    OPERATIONAL_CONTRACT_SCHEMA_VERSION,
    load_canonical_partitions,
    operational_contract_payload,
)
from hh_retrieval.operator_scope import (
    OPERATOR_PRECISION_LANE_IDS,
    OperatorScopeError,
    load_operator_production_scope,
)
from hh_retrieval.phase8 import load_manifest


HH_ROOT = Path(__file__).resolve().parents[1]
CONFIG = HH_ROOT / "config"


def _values(url: str) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for key, value in parse_qsl(urlparse(url).query, keep_blank_values=True):
        result.setdefault(key, []).append(value)
    return result


def test_production_scope_uses_full_phase8_v2_precision_matrix_not_representative_subset() -> None:
    partitions = load_canonical_partitions()
    precision = [item for item in partitions if item.query_id.startswith("op-precision-")]
    control = [item for item in partitions if item.query_id == "op-control-project-management"]
    lane_ids = {item.query_id.removeprefix("op-precision-") for item in precision}
    manifest = load_manifest(CONFIG / "phase8_scope_v2_remediation.json")
    manifest_lane_ids = {lane.lane_id for lane in manifest.precision_lanes}

    assert len(partitions) == 36
    assert len(precision) == 34
    assert len(control) == 2
    assert lane_ids == OPERATOR_PRECISION_LANE_IDS == manifest_lane_ids
    assert len(lane_ids) == 17
    assert lane_ids != {"it-project-manager", "delivery-manager", "ru-implementation"}


def test_each_production_lane_covers_both_accepted_geographies_at_page9() -> None:
    partitions = load_canonical_partitions()
    expected_geographies = {"moscow_accepted_formats", "russia_remote"}

    for lane_id in OPERATOR_PRECISION_LANE_IDS:
        lane_partitions = [
            item for item in partitions if item.query_id == f"op-precision-{lane_id}"
        ]
        assert {item.partition_id for item in lane_partitions} == expected_geographies
        assert all(item.max_page == 9 for item in lane_partitions)

    control = [item for item in partitions if item.query_id == "op-control-project-management"]
    assert {item.partition_id for item in control} == expected_geographies
    assert all(item.max_page == 9 for item in control)


def test_production_query_materialization_preserves_accepted_hh_surface() -> None:
    partitions = load_canonical_partitions()

    for item in partitions:
        parsed = urlparse(item.base_url)
        values = _values(item.base_url)
        assert parsed.scheme == "https"
        assert parsed.hostname == "hh.ru"
        assert parsed.path == "/search/vacancy"
        assert values["order_by"] == ["publication_time"]
        assert values["search_period"] == ["30"]
        assert values["items_on_page"] == ["50"]
        assert values["no_magic"] == ["true"]
        if item.query_id.startswith("op-precision-"):
            assert len(values["text"]) == 1
            assert "professional_role" not in values
        else:
            assert "text" not in values
            assert values["professional_role"] == ["107"]
        if item.partition_id == "moscow_accepted_formats":
            assert values["area"] == ["1"]
            assert values["work_format"] == ["ON_SITE", "HYBRID", "REMOTE"]
        else:
            assert values["area"] == ["113"]
            assert values["work_format"] == ["REMOTE"]


def test_production_scope_shrink_fails_closed(tmp_path: Path) -> None:
    source = json.loads((CONFIG / "operator_production_scope_v1.json").read_text(encoding="utf-8"))
    source["precision_lane_ids"].remove("project-manager")
    mutated = tmp_path / "scope.json"
    mutated.write_text(json.dumps(source), encoding="utf-8")
    manifest = load_manifest(CONFIG / "phase8_scope_v2_remediation.json")

    with pytest.raises(OperatorScopeError, match="precision lane set drifted"):
        load_operator_production_scope(mutated, phase8_manifest=manifest)


def test_operational_contract_marks_production_scope_revision() -> None:
    partitions = load_canonical_partitions()
    payload = operational_contract_payload(partitions)

    assert OPERATIONAL_CONTRACT_SCHEMA_VERSION == 2
    assert payload["operator_contract_schema_version"] == 2
    assert len(payload["partitions"]) == 36
