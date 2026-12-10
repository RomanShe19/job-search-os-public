from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from hh_retrieval.phase8 import (
    CONTROL_GROUND_TRUTH_DESTINATION,
    CONTROL_ONLY_STAGE,
    CONTROL_SAMPLE_ALGORITHM,
    CONTROL_SAMPLE_RULE,
    PHASE8_CONVERGENCE_POLICY,
    PHASE8_SORTING,
    Phase8InputError,
    ScopeRevisionMismatch,
    assert_scope_transition,
    build_design_summary,
    control_partition_blueprints,
    derive_control_only,
    load_manifest,
    manifest_fingerprint,
    manifest_from_mapping,
    precision_partition_blueprints,
    select_control_only_sample,
    semantic_fingerprint,
)

MANIFEST_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")


def raw_manifest() -> dict[str, object]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_canonical_phase8_manifest_passes_and_is_bounded() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    summary = build_design_summary(manifest)

    assert summary.state == "PHASE8_DESIGN_PASS"
    assert summary.scope_revision == "phase8-v1"
    assert summary.precision_lane_count == 15
    assert summary.precision_partition_count == 30
    assert summary.control_partition_count == 8
    assert summary.geography_lane_ids == ("moscow_accepted_formats", "russia_remote")
    assert summary.recency_days == 30
    assert summary.sample_rule == CONTROL_SAMPLE_RULE
    assert summary.sample_algorithm == CONTROL_SAMPLE_ALGORITHM
    assert summary.sample_size == 100
    assert summary.random_seed == 20260821
    assert summary.max_page == 9
    assert summary.convergence_policy == PHASE8_CONVERGENCE_POLICY
    assert manifest.sorting == PHASE8_SORTING
    assert manifest.control_only_stage == CONTROL_ONLY_STAGE
    assert manifest.control_ground_truth_destination == CONTROL_GROUND_TRUTH_DESTINATION


def test_canonical_phase8_scope_fingerprints_are_locked() -> None:
    manifest = load_manifest(MANIFEST_PATH)

    assert semantic_fingerprint(manifest) == (
        "sha256:ec411a74899f512f589788a7995dd179bd3f73772a3217c63f60dc55fea8321e"
    )
    assert manifest_fingerprint(manifest) == (
        "sha256:5c6aa1f1496924988ffb5dda89e5d6b8a3f226821c167541be0654c73cff58ca"
    )


def test_precision_blueprints_cross_every_lane_with_both_geographies() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    blueprints = precision_partition_blueprints(manifest)

    assert len(blueprints) == len(manifest.precision_lanes) * 2
    for lane in manifest.precision_lanes:
        lane_parts = [item for item in blueprints if item.lane_id == lane.lane_id]
        assert {item.partition_id for item in lane_parts} == {
            "moscow_accepted_formats",
            "russia_remote",
        }
        assert {item.query_id for item in lane_parts} == {f"p8-{lane.lane_id}"}
        assert {item.max_page for item in lane_parts} == {9}
        assert {item.sorting for item in lane_parts} == {PHASE8_SORTING}


def test_control_blueprints_are_independent_professional_scope_partitions() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    blueprints = control_partition_blueprints(manifest)

    assert len(blueprints) == 8
    assert {item.professional_scope for item in blueprints} == {
        "project_management",
        "delivery",
        "implementation",
        "integration",
    }
    assert {item.partition_id for item in blueprints} == {
        "moscow_accepted_formats",
        "russia_remote",
    }
    assert all(item.recency_days == 30 for item in blueprints)
    assert all(item.query_id.startswith("c8-broad-role-control-") for item in blueprints)


def test_semantic_fingerprint_is_order_invariant() -> None:
    original = raw_manifest()
    reordered = raw_manifest()
    reordered["precision_lanes"] = list(reversed(reordered["precision_lanes"]))
    reordered["geography_lanes"] = list(reversed(reordered["geography_lanes"]))
    control = reordered["control"]
    assert isinstance(control, dict)
    control["professional_scope"] = list(reversed(control["professional_scope"]))
    control["geography_lane_ids"] = list(reversed(control["geography_lane_ids"]))

    left = manifest_from_mapping(original)
    right = manifest_from_mapping(reordered)

    assert semantic_fingerprint(left) == semantic_fingerprint(right)
    assert manifest_fingerprint(left) == manifest_fingerprint(right)
    assert_scope_transition(left, right)


def test_same_revision_semantic_change_fails_closed() -> None:
    previous = load_manifest(MANIFEST_PATH)
    changed = replace(previous, control=replace(previous.control, recency_days=14))

    with pytest.raises(ScopeRevisionMismatch, match="same scope_revision"):
        assert_scope_transition(previous, changed)


def test_new_revision_allows_explicit_semantic_change() -> None:
    previous = load_manifest(MANIFEST_PATH)
    changed = replace(
        previous,
        scope_revision="phase8-v2",
        control=replace(previous.control, recency_days=14),
    )

    assert_scope_transition(previous, changed)
    assert semantic_fingerprint(previous) != semantic_fingerprint(changed)
    assert manifest_fingerprint(previous) != manifest_fingerprint(changed)


def test_scope_revision_alone_does_not_mutate_semantic_fingerprint() -> None:
    previous = load_manifest(MANIFEST_PATH)
    revised = replace(previous, scope_revision="phase8-v2")

    assert semantic_fingerprint(previous) == semantic_fingerprint(revised)
    assert manifest_fingerprint(previous) != manifest_fingerprint(revised)


def test_control_only_is_raw_set_difference_before_sampling() -> None:
    control_only = derive_control_only(
        raw_precision_ids=["100", "200", "200"],
        raw_control_ids=["50", "100", "150", "200", "250", "250"],
    )
    assert control_only == ("50", "150", "250")


def test_small_control_only_pool_is_all_selected() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    selected = select_control_only_sample(
        raw_precision_ids=["1", "2"],
        raw_control_ids=["1", "2", "3", "4"],
        control=manifest.control,
    )

    assert selected.control_only_count == 2
    assert selected.selected_ids == ("3", "4")
    assert selected.selected_count == 2
    assert selected.sample_algorithm == CONTROL_SAMPLE_ALGORITHM
    safe = selected.safe_summary()
    assert "selected_ids" not in safe
    assert safe["sample_algorithm"] == CONTROL_SAMPLE_ALGORITHM
    assert safe["selected_ids_digest"].startswith("sha256:")


def test_large_control_only_sample_is_seeded_and_input_order_invariant() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    control_ids = [str(value) for value in range(1, 501)]
    first = select_control_only_sample([], control_ids, manifest.control)
    second = select_control_only_sample([], list(reversed(control_ids)), manifest.control)

    assert first.selected_count == 100
    assert first.selected_ids == second.selected_ids
    assert first.sample_algorithm == CONTROL_SAMPLE_ALGORITHM
    assert first.safe_summary()["selected_ids_digest"] == second.safe_summary()["selected_ids_digest"]


def test_control_sample_excludes_all_precision_overlap_even_when_pool_is_large() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    precision = [str(value) for value in range(1, 101)]
    control = [str(value) for value in range(1, 401)]
    selected = select_control_only_sample(precision, control, manifest.control)

    assert selected.control_only_count == 300
    assert selected.selected_count == 100
    assert not (set(selected.selected_ids) & set(precision))


@pytest.mark.parametrize(
    ("mutator", "match"),
    [
        (lambda data: data.__setitem__("max_page", 10), "max_page"),
        (
            lambda data: data.__setitem__("convergence_policy", "permissive-v2"),
            "convergence policy",
        ),
        (
            lambda data: data.__setitem__("control_only_stage", "AFTER_L0"),
            "before L0/L1",
        ),
        (
            lambda data: data.__setitem__("control_ground_truth_destination", "L1"),
            "Phase 10",
        ),
    ],
)
def test_core_phase8_invariants_cannot_be_relaxed(mutator, match: str) -> None:
    data = raw_manifest()
    mutator(data)
    with pytest.raises(Phase8InputError, match=match):
        manifest_from_mapping(data)


def test_missing_mandatory_precision_family_is_rejected() -> None:
    data = raw_manifest()
    lanes = data["precision_lanes"]
    assert isinstance(lanes, list)
    data["precision_lanes"] = [lane for lane in lanes if lane["family"] != "service_delivery"]

    with pytest.raises(Phase8InputError, match="service_delivery"):
        manifest_from_mapping(data)


def test_missing_required_geography_is_rejected() -> None:
    data = raw_manifest()
    geographies = data["geography_lanes"]
    assert isinstance(geographies, list)
    data["geography_lanes"] = [
        lane for lane in geographies if lane["lane_id"] != "russia_remote"
    ]

    with pytest.raises(Phase8InputError, match="russia_remote"):
        manifest_from_mapping(data)


def test_control_cannot_drop_one_required_geography() -> None:
    data = raw_manifest()
    control = data["control"]
    assert isinstance(control, dict)
    control["geography_lane_ids"] = ["moscow_accepted_formats"]

    with pytest.raises(Phase8InputError, match="both mandatory geography"):
        manifest_from_mapping(data)


def test_control_cannot_be_redefined_as_precision_text_search() -> None:
    data = raw_manifest()
    control = data["control"]
    assert isinstance(control, dict)
    control["selector_kind"] = "precision_search_text"

    with pytest.raises(Phase8InputError, match="independent professional-role"):
        manifest_from_mapping(data)


def test_unknown_manifest_fields_are_rejected_fail_closed() -> None:
    data = raw_manifest()
    data["post_hoc_override"] = True

    with pytest.raises(Phase8InputError, match="extra=.*post_hoc_override"):
        manifest_from_mapping(data)


@pytest.mark.parametrize("values", [["123", "abc"], ["123", "-1"], ["123", "1.0"]])
def test_raw_id_sets_accept_only_decimal_hh_vacancy_ids(values: list[str]) -> None:
    with pytest.raises(Phase8InputError, match="decimal HH vacancy IDs"):
        derive_control_only([], values)
