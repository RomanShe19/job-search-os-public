from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from hh_retrieval.phase8 import assert_scope_transition, load_manifest
from hh_retrieval.phase11_miss_attribution import (
    AttributionClass,
    AttributionDecision,
)
from hh_retrieval.phase11_remediation import (
    DEFAULT_REMEDIATION_CONTRACT,
    CoverageState,
    build_precision_base_url,
    evaluate_coverage,
    validate_candidate_manifest,
)


CONFIG = (Path(__file__).resolve().parents[1] / "config")
BASE_MANIFEST = CONFIG / "phase8_scope_v1.json"
CANDIDATE_MANIFEST = CONFIG / "phase8_scope_v2_remediation.json"


def _decision(
    vacancy_id: str,
    *,
    lane_id: str | None,
    attribution_class: AttributionClass,
    reason_code: str = "phase11-project",
) -> AttributionDecision:
    return AttributionDecision(
        vacancy_id=vacancy_id,
        evidence_digest="sha256:" + vacancy_id[-1] * 64,
        reason_code=reason_code,
        lane_id=lane_id,
        attribution_class=attribution_class,
    )


def test_candidate_manifest_is_minimal_versioned_transition() -> None:
    base = load_manifest(BASE_MANIFEST)
    candidate = load_manifest(CANDIDATE_MANIFEST)

    assert_scope_transition(base, candidate)
    validate_candidate_manifest(base=base, candidate=candidate)

    assert base.scope_revision == "phase8-v1"
    assert candidate.scope_revision == "phase8-v2-remediation"
    assert candidate.control == base.control
    assert candidate.geography_lanes == base.geography_lanes
    assert candidate.sorting == base.sorting
    assert candidate.max_page == base.max_page == 9
    assert candidate.convergence_policy == base.convergence_policy

    base_lanes = {lane.lane_id: (lane.family, lane.search_text) for lane in base.precision_lanes}
    candidate_lanes = {
        lane.lane_id: (lane.family, lane.search_text) for lane in candidate.precision_lanes
    }
    assert {key: candidate_lanes[key] for key in base_lanes} == base_lanes
    added = {key: value for key, value in candidate_lanes.items() if key not in base_lanes}
    assert added == {
        "ru-project-administrator-delivery": ("delivery", "Администратор проектов"),
        "product-owner-1c-delivery": ("delivery", "Product Owner 1C"),
    }


def test_remediation_contract_is_bound_to_measured_attribution() -> None:
    contract = DEFAULT_REMEDIATION_CONTRACT

    assert contract.revision == "phase11-remediation-v1"
    assert contract.sample_digest == (
        "sha256:3e11f610b3159603fcc06e13d053c60d3a1039a3f362694bc532f8e1f20d70de"
    )
    assert contract.relevant_miss_digest == (
        "sha256:3185021e2554382261ea61587e59433df1f73e4e64f346442a4ee4f027cc4bf8"
    )
    assert contract.relevant_miss_count == 19
    assert set(contract.existing_lane_ids) == {
        "implementation-manager",
        "it-project-manager",
        "project-manager",
        "ru-it-project-lead",
        "ru-manager-projects",
        "ru-project-lead",
        "technical-project-manager",
    }
    assert set(contract.new_lane_ids) == {
        "ru-project-administrator-delivery",
        "product-owner-1c-delivery",
    }
    assert contract.max_page == 9


def test_precision_url_preserves_accepted_hh_materialization() -> None:
    url = build_precision_base_url(
        search_text="Project Manager",
        geography_lane_id="moscow_accepted_formats",
    )
    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    assert parsed.scheme == "https"
    assert parsed.netloc == "hh.ru"
    assert parsed.path == "/search/vacancy"
    assert parsed.fragment == ""
    assert query == {
        "text": ["Project Manager"],
        "area": ["1"],
        "work_format": ["ON_SITE", "HYBRID", "REMOTE"],
        "search_period": ["30"],
        "items_on_page": ["50"],
        "order_by": ["publication_time"],
        "no_magic": ["true"],
    }


def test_existing_lane_miss_requires_selected_lane_in_original_geography() -> None:
    decision = _decision(
        "201",
        lane_id="project-manager",
        attribution_class=AttributionClass.EXISTING_LANE_NOT_EXECUTED,
    )

    wrong_lane = evaluate_coverage(
        decisions=(decision,),
        geographies_by_vacancy={"201": ("moscow_accepted_formats",)},
        seen_ids_by_partition={
            ("ru-manager-projects", "moscow_accepted_formats"): frozenset({"201"}),
        },
    )
    assert wrong_lane.state is CoverageState.FAILED
    assert wrong_lane.covered_count == 0

    correct_lane = evaluate_coverage(
        decisions=(decision,),
        geographies_by_vacancy={"201": ("moscow_accepted_formats",)},
        seen_ids_by_partition={
            ("project-manager", "moscow_accepted_formats"): frozenset({"201"}),
        },
    )
    assert correct_lane.state is CoverageState.PASS
    assert correct_lane.covered_count == 1


def test_new_lane_miss_must_be_found_by_one_of_two_narrow_new_lanes() -> None:
    decision = _decision(
        "202",
        lane_id=None,
        attribution_class=AttributionClass.NEW_LANE_REQUIRED,
        reason_code="phase11-delivery",
    )

    report = evaluate_coverage(
        decisions=(decision,),
        geographies_by_vacancy={"202": ("russia_remote",)},
        seen_ids_by_partition={
            ("product-owner-1c-delivery", "russia_remote"): frozenset({"202"}),
        },
    )

    assert report.state is CoverageState.PASS
    assert report.covered_count == 1
    assert report.uncovered_count == 0


def test_safe_coverage_report_contains_no_raw_vacancy_ids() -> None:
    decision = _decision(
        "203",
        lane_id="technical-project-manager",
        attribution_class=AttributionClass.EXISTING_LANE_NOT_EXECUTED,
    )
    report = evaluate_coverage(
        decisions=(decision,),
        geographies_by_vacancy={"203": ("moscow_accepted_formats",)},
        seen_ids_by_partition={},
    )

    payload = report.as_dict()
    serialized = repr(payload)
    assert "203" not in serialized
    assert payload["confirmed_miss_count"] == 1
    assert payload["covered_count"] == 0
    assert payload["uncovered_count"] == 1
    assert payload["state"] == "PHASE11_REMEDIATION_COVERAGE_FAILED"


def test_unknown_geography_fails_closed() -> None:
    with pytest.raises(ValueError, match="geography"):
        build_precision_base_url(
            search_text="Project Manager",
            geography_lane_id="unknown",
        )
