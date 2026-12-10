from __future__ import annotations

import copy

import pytest

from resume_adaptation.effective_readiness import (
    EffectiveReadinessBlocker,
    EffectiveReadinessError,
    build_effective_readiness_ledger,
)


def _item(
    opportunity_id: str,
    *,
    origin: str = "M1_ACCEPTED",
    select_count: int = 0,
    approval_bound: bool = False,
) -> dict[str, object]:
    counts: dict[str, int] = {"EMPHASIZE": 2}
    if select_count:
        counts["SELECT"] = select_count
    return {
        "opportunity_id": opportunity_id,
        "spec_origin": origin,
        "effective_spec_id": f"RAS-{opportunity_id}-abcdef012345",
        "effective_spec_hash": "a" * 64,
        "effective_plan_signature": "b" * 64,
        "source_projection_hash": "sha256:" + "c" * 64,
        "fact_count": 12,
        "selected_fact_count": select_count,
        "emphasized_fact_count": 2,
        "reordered_fact_count": 0,
        "coverage_approval_bound": approval_bound,
        "operation_type_counts": counts,
        "expected_content_hash": None,
        "native_content_identity_ready": False,
        "native_blockers": [
            "HH_NATIVE_FIELD_MAPPING_UNRESOLVED",
            "HH_NATIVE_PRESENTATION_MAPPING_UNRESOLVED",
            "HH_NATIVE_SERIALIZATION_UNRESOLVED",
        ],
        "external_write_count": 0,
        "materialization_authority": False,
    }


def _report() -> dict[str, object]:
    items = [
        _item("OPP-0001", select_count=1, approval_bound=True),
        _item("OPP-0002", origin="M9_REPLANNED"),
    ]
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "fact-presentation-semantics-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "effective_candidate_count": 2,
        "m9_replacement_count": 1,
        "coverage_approval_bound_count": 1,
        "source_projection_resolved_count": 2,
        "native_content_identity_ready_count": 0,
        "unresolved_expected_content_hash_count": 2,
        "operation_type_counts": {"EMPHASIZE": 4, "SELECT": 1},
        "items": items,
    }


def test_build_effective_readiness_ledger_keeps_all_materialization_gates_blocked() -> None:
    ledger = build_effective_readiness_ledger(_report())

    assert len(ledger) == 2
    selected = ledger[0]
    replanned = ledger[1]
    assert selected.coverage_gate_state == "SATISFIED"
    assert replanned.coverage_gate_state == "NOT_REQUIRED"
    assert replanned.spec_origin == "M9_REPLANNED"
    assert all(item.semantic_identity_state == "PROVEN_BY_ACCEPTED_M10" for item in ledger)
    assert all(item.source_projection_state == "PROVEN_BY_ACCEPTED_M10" for item in ledger)
    assert all(item.reusable_variant_state == "NOT_APPROVED" for item in ledger)
    assert all(item.materialization_state == "BLOCKED" for item in ledger)
    assert all(item.external_write_count == 0 for item in ledger)
    assert all(item.materialization_authority is False for item in ledger)
    expected = {
        EffectiveReadinessBlocker.CURRENT_FRESHNESS_UNPROVEN,
        EffectiveReadinessBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN,
        EffectiveReadinessBlocker.HH_INVENTORY_VERSION_IDENTITY_UNPROVEN,
        EffectiveReadinessBlocker.HH_WRITE_SURFACE_UNPROVEN,
        EffectiveReadinessBlocker.HH_POST_WRITE_READBACK_UNPROVEN,
    }
    assert all(set(item.blockers) == expected for item in ledger)


def test_coverage_sensitive_item_requires_exact_m10_approval_binding() -> None:
    report = _report()
    report["items"][0]["coverage_approval_bound"] = False  # type: ignore[index]

    with pytest.raises(EffectiveReadinessError, match="M11_COVERAGE_BINDING_DRIFT"):
        build_effective_readiness_ledger(report)


def test_spec_id_must_bind_opportunity() -> None:
    report = _report()
    report["items"][0]["effective_spec_id"] = "RAS-OPP-9999-abcdef012345"  # type: ignore[index]

    with pytest.raises(EffectiveReadinessError, match="M11_SPEC_ID_OPPORTUNITY_MISMATCH"):
        build_effective_readiness_ledger(report)


def test_native_content_hash_cannot_be_promoted_from_source_projection() -> None:
    report = _report()
    report["items"][0]["expected_content_hash"] = "sha256:" + "d" * 64  # type: ignore[index]

    with pytest.raises(EffectiveReadinessError, match="M11_NATIVE_CONTENT_HASH_PREMATURE"):
        build_effective_readiness_ledger(report)


def test_native_blocker_drift_fails_closed() -> None:
    report = _report()
    report["items"][0]["native_blockers"] = [  # type: ignore[index]
        "HH_NATIVE_FIELD_MAPPING_UNRESOLVED"
    ]

    with pytest.raises(EffectiveReadinessError, match="M11_NATIVE_BLOCKERS_DRIFT"):
        build_effective_readiness_ledger(report)


def test_aggregate_operation_count_drift_fails_closed() -> None:
    report = _report()
    report["operation_type_counts"] = {"EMPHASIZE": 5, "SELECT": 1}

    with pytest.raises(EffectiveReadinessError, match="M11_M10_OPERATION_COUNT_DRIFT"):
        build_effective_readiness_ledger(report)


def test_duplicate_opportunity_fails_closed() -> None:
    report = _report()
    duplicate = copy.deepcopy(report["items"][0])  # type: ignore[index]
    report["items"].append(duplicate)  # type: ignore[union-attr]
    report["effective_candidate_count"] = 3
    report["source_projection_resolved_count"] = 3
    report["unresolved_expected_content_hash_count"] = 3
    report["coverage_approval_bound_count"] = 2
    report["operation_type_counts"] = {"EMPHASIZE": 6, "SELECT": 2}

    with pytest.raises(EffectiveReadinessError, match="M11_DUPLICATE_OPPORTUNITY"):
        build_effective_readiness_ledger(report)
