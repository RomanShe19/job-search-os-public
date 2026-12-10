from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from hh_retrieval.phase8 import load_manifest
from hh_retrieval.phase11_miss_attribution import AttributionClass, AttributionDecision
from hh_retrieval.phase11_remediation import (
    DEFAULT_REMEDIATION_CONTRACT,
    PHASE11_REMEDIATION_NEW_LANES,
    RemediationRunReport,
    _validate_runtime_store_path,
    build_schedule,
    evaluate_coverage,
    validate_candidate_manifest,
)


CONFIG = (Path(__file__).resolve().parents[1] / "config")
BASE = CONFIG / "phase8_scope_v1.json"
CANDIDATE = CONFIG / "phase8_scope_v2_remediation.json"


def _decision(
    vacancy_id: str,
    *,
    lane_id: str | None,
    kind: AttributionClass,
    reason_code: str = "phase11-project",
) -> AttributionDecision:
    return AttributionDecision(
        vacancy_id=vacancy_id,
        evidence_digest="sha256:" + "a" * 64,
        reason_code=reason_code,
        lane_id=lane_id,
        attribution_class=kind,
    )


def test_existing_lane_semantic_mutation_is_rejected() -> None:
    base = load_manifest(BASE)
    candidate = load_manifest(CANDIDATE)
    mutated_lanes = tuple(
        replace(lane, search_text="Project Manager delivery")
        if lane.lane_id == "project-manager"
        else lane
        for lane in candidate.precision_lanes
    )

    with pytest.raises(ValueError, match="existing Phase 8 precision lane semantics drifted"):
        validate_candidate_manifest(base=base, candidate=replace(candidate, precision_lanes=mutated_lanes))


def test_control_or_geography_mutation_is_rejected() -> None:
    base = load_manifest(BASE)
    candidate = load_manifest(CANDIDATE)

    changed_control = replace(candidate.control, random_seed=candidate.control.random_seed + 1)
    with pytest.raises(ValueError, match="control design"):
        validate_candidate_manifest(base=base, candidate=replace(candidate, control=changed_control))

    changed_geo = replace(candidate.geography_lanes[0], work_format_scope="remote_only")
    with pytest.raises(ValueError, match="geography"):
        validate_candidate_manifest(
            base=base,
            candidate=replace(
                candidate,
                geography_lanes=(changed_geo, *candidate.geography_lanes[1:]),
            ),
        )


def test_extra_unmeasured_lane_is_rejected() -> None:
    base = load_manifest(BASE)
    candidate = load_manifest(CANDIDATE)
    extra = replace(
        candidate.precision_lanes[-1],
        lane_id="generic-product-owner",
        search_text="Product Owner",
    )

    with pytest.raises(ValueError, match="exactly the two measured delivery lanes"):
        validate_candidate_manifest(
            base=base,
            candidate=replace(candidate, precision_lanes=(*candidate.precision_lanes, extra)),
        )


def test_schedule_is_affected_lane_and_original_geography_only() -> None:
    candidate = load_manifest(CANDIDATE)
    decisions = (
        _decision(
            "201",
            lane_id="project-manager",
            kind=AttributionClass.EXISTING_LANE_NOT_EXECUTED,
        ),
        _decision(
            "202",
            lane_id=None,
            kind=AttributionClass.NEW_LANE_REQUIRED,
            reason_code="phase11-delivery",
        ),
    )
    schedule = build_schedule(
        decisions=decisions,
        geographies_by_vacancy={
            "201": ("moscow_accepted_formats",),
            "202": ("russia_remote",),
        },
        candidate_manifest=candidate,
    )

    pairs = {(item.lane_id, item.geography_lane_id) for item in schedule}
    assert pairs == {
        ("project-manager", "moscow_accepted_formats"),
        ("ru-project-administrator-delivery", "russia_remote"),
        ("product-owner-1c-delivery", "russia_remote"),
    }
    assert all(item.query_id.startswith("p11r-") for item in schedule)
    assert all(not item.query_id.startswith("c") for item in schedule)
    assert all(item.max_page == DEFAULT_REMEDIATION_CONTRACT.max_page == 9 for item in schedule)


def test_new_gap_cannot_be_covered_by_unrelated_existing_lane() -> None:
    decision = _decision(
        "204",
        lane_id=None,
        kind=AttributionClass.NEW_LANE_REQUIRED,
        reason_code="phase11-delivery",
    )
    report = evaluate_coverage(
        decisions=(decision,),
        geographies_by_vacancy={"204": ("moscow_accepted_formats",)},
        seen_ids_by_partition={
            ("project-manager", "moscow_accepted_formats"): frozenset({"204"}),
        },
    )

    assert report.uncovered_count == 1
    assert report.new_lane_covered_count == 0


def test_new_gap_cannot_be_covered_in_wrong_geography() -> None:
    decision = _decision(
        "205",
        lane_id=None,
        kind=AttributionClass.NEW_LANE_REQUIRED,
        reason_code="phase11-delivery",
    )
    report = evaluate_coverage(
        decisions=(decision,),
        geographies_by_vacancy={"205": ("russia_remote",)},
        seen_ids_by_partition={
            ("product-owner-1c-delivery", "moscow_accepted_formats"): frozenset({"205"}),
        },
    )

    assert report.uncovered_count == 1


def test_runtime_store_cannot_escape_dot_runtime(tmp_path: Path) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    escaped = runtime / ".." / "remediation.sqlite3"

    with pytest.raises(ValueError, match="escape"):
        _validate_runtime_store_path(escaped)


def test_runtime_store_rejects_symlink_ancestor(tmp_path: Path) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = runtime / "linked"
    try:
        linked.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is unavailable")

    with pytest.raises(ValueError, match="symbolic link"):
        _validate_runtime_store_path(linked / "remediation.sqlite3")


def test_safe_run_report_contains_only_aggregate_fields() -> None:
    report = RemediationRunReport(
        state="PHASE11_REMEDIATION_COVERAGE_FAILED",
        remediation_revision="phase11-remediation-v1",
        candidate_manifest_fingerprint="sha256:" + "b" * 64,
        sample_digest="sha256:" + "c" * 64,
        relevant_miss_digest="sha256:" + "d" * 64,
        confirmed_miss_count=19,
        scheduled_partition_count=10,
        attempted_partition_count=10,
        completed_partition_count=10,
        precision_unique_id_count=123,
        covered_count=18,
        uncovered_count=1,
        existing_lane_covered_count=17,
        new_lane_covered_count=1,
        circuit_open=False,
        circuit_failure=None,
        failure=None,
        failure_reason=None,
    )
    payload = report.as_dict()

    forbidden_keys = {
        "vacancy_id",
        "vacancy_ids",
        "title",
        "company",
        "company_name",
        "description",
        "jd",
        "url",
        "cookie",
        "token",
        "store",
        "phase9_store",
        "phase10_store",
        "attribution_state",
    }
    assert not (set(payload) & forbidden_keys)
    assert payload["confirmed_miss_count"] == 19
    assert payload["uncovered_count"] == 1


def test_new_lanes_are_bounded_to_two_delivery_queries() -> None:
    assert PHASE11_REMEDIATION_NEW_LANES == {
        "ru-project-administrator-delivery": ("delivery", "Администратор проектов"),
        "product-owner-1c-delivery": ("delivery", "Product Owner 1C"),
    }
