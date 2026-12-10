from __future__ import annotations

import pytest

from resume_adaptation.first_write_authorization import (
    FirstWriteAuthorizationError,
    build_first_write_authorization_package,
)
from resume_adaptation.native_serialization_foundation import (
    NativeSerializationFoundationError,
    build_native_serialization_foundation,
)
from resume_adaptation.write_readback_foundation import build_write_readback_foundation


def _m11_report() -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "effective-materialization-readiness-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "master_document_id": "master-doc",
        "master_revision_id": "master-rev",
        "master_content_hash": "sha256:" + "a" * 64,
        "effective_candidate_count": 1,
        "native_content_identity_ready_count": 0,
        "items": [
            {
                "opportunity_id": "OPP-0001",
                "effective_spec_id": "RAS-OPP-0001-123456789abc",
                "effective_spec_hash": "1" * 64,
                "effective_plan_signature": "2" * 64,
                "source_projection_hash": "sha256:" + "3" * 64,
                "expected_content_hash": None,
                "native_content_identity_state": "UNPROVEN",
                "blockers": [
                    "CURRENT_FRESHNESS_UNPROVEN",
                    "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
                    "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
                    "HH_WRITE_SURFACE_UNPROVEN",
                    "HH_POST_WRITE_READBACK_UNPROVEN",
                ],
                "external_write_count": 0,
                "materialization_authority": False,
            }
        ],
    }


def _m13_report(*, current: bool) -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-materialization-freshness-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "items": [
            {
                "opportunity_id": "OPP-0001",
                "current_freshness_state": (
                    "PROVEN_CURRENT" if current else "UNPROVEN_CURRENT"
                ),
                "evidence_digest": "sha256:" + "4" * 64 if current else None,
                "external_write_count": 0,
                "materialization_authority": False,
            }
        ],
    }


def test_m14_binding_key_is_not_promoted_to_content_hash() -> None:
    foundation = build_native_serialization_foundation(_m11_report())
    (item,) = foundation.items

    assert len(item.native_evidence_binding_key) == 64
    assert item.native_evidence_binding_key != item.source_projection_hash.removeprefix("sha256:")
    assert item.expected_content_hash is None
    assert item.native_content_identity_state == "UNPROVEN"
    assert {blocker.value for blocker in item.blockers} == {
        "HH_NATIVE_FIELD_MAPPING_UNRESOLVED",
        "HH_NATIVE_PRESENTATION_MAPPING_UNRESOLVED",
        "HH_NATIVE_SERIALIZATION_UNRESOLVED",
        "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
    }
    assert item.materialization_authority is False


def test_m14_rejects_premature_native_content_hash() -> None:
    report = _m11_report()
    report["items"][0]["expected_content_hash"] = "sha256:" + "5" * 64  # type: ignore[index]

    with pytest.raises(
        NativeSerializationFoundationError,
        match="M14_NATIVE_CONTENT_HASH_PREMATURE",
    ):
        build_native_serialization_foundation(report)


def test_m14_rejects_m11_materialization_blocker_drift() -> None:
    report = _m11_report()
    report["items"][0]["blockers"].remove(  # type: ignore[index, union-attr]
        "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN"
    )

    with pytest.raises(
        NativeSerializationFoundationError,
        match="M14_M11_BLOCKERS_DRIFT",
    ):
        build_native_serialization_foundation(report)


def test_m14_rejects_noncanonical_master_content_hash() -> None:
    report = _m11_report()
    report["master_content_hash"] = "matching-but-not-a-digest"

    with pytest.raises(
        NativeSerializationFoundationError,
        match="M14_M11_MASTER_CONTENT_HASH_INVALID",
    ):
        build_native_serialization_foundation(report)


def test_m15_leaves_write_and_readback_surfaces_uninvented() -> None:
    m14 = build_native_serialization_foundation(_m11_report())
    m15 = build_write_readback_foundation(m14)
    (item,) = m15.items

    assert item.inventory_version_identity_state == "UNPROVEN_M4_BLOCKED"
    assert item.write_surface_state == "UNPROVEN"
    assert item.post_write_readback_state == "UNPROVEN"
    assert item.mutation_method is None
    assert item.mutation_target is None
    assert item.version_precondition is None
    assert item.readback_target is None
    assert item.materialization_authority is False
    assert item.mutation_authority is False


def test_m16_never_grants_mutation_authority_when_freshness_is_current() -> None:
    m11 = _m11_report()
    m14 = build_native_serialization_foundation(m11)
    m15 = build_write_readback_foundation(m14)
    package = build_first_write_authorization_package(
        m11,
        _m13_report(current=True),
        m14,
        m15,
    )
    (item,) = package.items

    assert item.current_freshness_state == "PROVEN_CURRENT"
    assert item.authorization_state == "BLOCKED"
    assert "CURRENT_FRESHNESS_UNPROVEN" not in {blocker.value for blocker in item.blockers}
    assert {blocker.value for blocker in item.blockers} == {
        "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
        "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
        "HH_WRITE_SURFACE_UNPROVEN",
        "HH_POST_WRITE_READBACK_UNPROVEN",
    }
    assert item.explicit_user_authorization_required is True
    assert item.materialization_authority is False
    assert item.mutation_authority is False
    assert package.ready_for_explicit_authorization_count == 0


def test_m16_preserves_freshness_blocker_when_current_evidence_missing() -> None:
    m11 = _m11_report()
    m14 = build_native_serialization_foundation(m11)
    m15 = build_write_readback_foundation(m14)
    package = build_first_write_authorization_package(
        m11,
        _m13_report(current=False),
        m14,
        m15,
    )

    assert {blocker.value for blocker in package.items[0].blockers} == {
        "CURRENT_FRESHNESS_UNPROVEN",
        "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
        "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
        "HH_WRITE_SURFACE_UNPROVEN",
        "HH_POST_WRITE_READBACK_UNPROVEN",
    }


def test_m16_rejects_source_cohort_drift() -> None:
    m11 = _m11_report()
    m14 = build_native_serialization_foundation(m11)
    m15 = build_write_readback_foundation(m14)
    m13 = _m13_report(current=False)
    m13["items"][0]["opportunity_id"] = "OPP-9999"  # type: ignore[index]

    with pytest.raises(FirstWriteAuthorizationError, match="M16_COHORT_MISMATCH"):
        build_first_write_authorization_package(m11, m13, m14, m15)
