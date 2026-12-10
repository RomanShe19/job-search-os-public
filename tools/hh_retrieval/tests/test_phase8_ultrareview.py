from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from hh_retrieval.phase8 import (
    CONTROL_SAMPLE_ALGORITHM,
    CONTROL_SAMPLE_RULE,
    ControlDesign,
    Phase8InputError,
    ScopeRevisionMismatch,
    assert_scope_transition,
    derive_control_only,
    load_manifest,
    manifest_from_mapping,
    select_control_only_sample,
    semantic_fingerprint,
)

MANIFEST_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")


def raw_manifest() -> dict[str, object]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_string_is_not_accepted_as_raw_id_iterable() -> None:
    with pytest.raises(Phase8InputError, match="iterable of vacancy IDs"):
        derive_control_only("123", ["456"])


def test_noncanonical_leading_zero_vacancy_id_is_rejected() -> None:
    with pytest.raises(Phase8InputError, match="canonical decimal HH vacancy IDs"):
        derive_control_only([], ["00123"])


@pytest.mark.parametrize(
    "control",
    [
        ControlDesign(
            control_id="x",
            selector_kind="professional_role_filter_cluster",
            professional_scope=("project_management",),
            recency_days=30,
            geography_lane_ids=("moscow_accepted_formats",),
            partition_strategy="geography_x_professional_scope",
            sample_rule=CONTROL_SAMPLE_RULE,
            sample_size=0,
            random_seed=1,
        ),
        ControlDesign(
            control_id="x",
            selector_kind="professional_role_filter_cluster",
            professional_scope=("project_management",),
            recency_days=30,
            geography_lane_ids=("moscow_accepted_formats",),
            partition_strategy="geography_x_professional_scope",
            sample_rule=CONTROL_SAMPLE_RULE,
            sample_size=10,
            random_seed=-1,
        ),
    ],
)
def test_direct_control_sampling_still_enforces_numeric_bounds(control: ControlDesign) -> None:
    with pytest.raises(Phase8InputError):
        select_control_only_sample([], ["1", "2"], control)


def test_manifest_rejects_duplicate_precision_lane_id_even_if_families_complete() -> None:
    data = raw_manifest()
    lanes = data["precision_lanes"]
    assert isinstance(lanes, list)
    duplicate = dict(lanes[0])
    duplicate["family"] = "service_delivery"
    duplicate["search_text"] = "Service Delivery Manager alternative"
    lanes.append(duplicate)

    with pytest.raises(Phase8InputError, match="lane_id values must be unique"):
        manifest_from_mapping(data)


def test_manifest_rejects_duplicate_control_scope_and_geography_values() -> None:
    data = raw_manifest()
    control = data["control"]
    assert isinstance(control, dict)
    control["professional_scope"].append("delivery")

    with pytest.raises(Phase8InputError, match="professional_scope must not contain duplicates"):
        manifest_from_mapping(data)

    data = raw_manifest()
    control = data["control"]
    assert isinstance(control, dict)
    control["geography_lane_ids"].append("russia_remote")
    with pytest.raises(Phase8InputError, match="geography_lane_ids must not contain duplicates"):
        manifest_from_mapping(data)


def test_same_revision_cannot_change_sampling_seed_after_results() -> None:
    previous = load_manifest(MANIFEST_PATH)
    changed = replace(previous, control=replace(previous.control, random_seed=20260822))

    with pytest.raises(ScopeRevisionMismatch):
        assert_scope_transition(previous, changed)


def test_same_revision_cannot_change_search_text_after_results() -> None:
    previous = load_manifest(MANIFEST_PATH)
    lanes = list(previous.precision_lanes)
    lanes[0] = replace(lanes[0], search_text="Project Delivery Manager")
    changed = replace(previous, precision_lanes=tuple(lanes))

    with pytest.raises(ScopeRevisionMismatch):
        assert_scope_transition(previous, changed)


def test_same_revision_cannot_drop_a_precision_lane_after_results() -> None:
    previous = load_manifest(MANIFEST_PATH)
    changed = replace(previous, precision_lanes=previous.precision_lanes[:-1])

    with pytest.raises(Phase8InputError, match="client_integration_discovery"):
        assert_scope_transition(previous, changed)


def test_scope_fingerprint_changes_when_control_sample_size_changes() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    changed = replace(
        manifest,
        scope_revision="phase8-v2",
        control=replace(manifest.control, sample_size=50),
    )
    assert semantic_fingerprint(manifest) != semantic_fingerprint(changed)


def test_control_only_large_pool_never_contains_precision_ids() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    precision = [str(value) for value in range(1, 501)]
    control = [str(value) for value in range(250, 1250)]
    selection = select_control_only_sample(precision, control, manifest.control)

    assert selection.control_only_count == 749
    assert selection.selected_count == 100
    assert set(selection.selected_ids).isdisjoint(precision)


def test_seeded_sample_has_versioned_golden_digest() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    control = [str(value) for value in range(1, 1001)]
    selection = select_control_only_sample([], control, manifest.control)

    assert selection.sample_algorithm == CONTROL_SAMPLE_ALGORITHM
    assert selection.selected_count == 100
    assert selection.selected_ids != tuple(str(value) for value in range(1, 101))
    assert selection.safe_summary()["selected_ids_digest"] == (
        "sha256:a9998c874d6c437799bf595f2f57a7e2b3d1c0c68c53287b153b80a1d27b5fdf"
    )


def test_hidden_post_filter_configuration_cannot_enter_manifest() -> None:
    data = raw_manifest()
    control = data["control"]
    assert isinstance(control, dict)
    control["l0_filter"] = "drop_likely_irrelevant"

    with pytest.raises(Phase8InputError, match="extra=.*l0_filter"):
        manifest_from_mapping(data)


def test_geography_semantics_cannot_be_swapped_under_same_ids() -> None:
    data = raw_manifest()
    geographies = data["geography_lanes"]
    assert isinstance(geographies, list)
    for lane in geographies:
        if lane["lane_id"] == "russia_remote":
            lane["work_format_scope"] = "accepted_formats"

    with pytest.raises(Phase8InputError, match="Russia-remote geography lane semantics"):
        manifest_from_mapping(data)
