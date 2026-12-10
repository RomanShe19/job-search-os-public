from __future__ import annotations

import pytest

from resume_adaptation.hh_inventory import (
    HHInventoryError,
    HHInventoryIssueCode,
    HHObservedResumeAvailability,
    HHObservedResumeVersion,
    KnownHHArtifactBinding,
    SubmittedHHResumeVersion,
    build_hh_inventory_snapshot,
    resolve_hh_inventory,
)

ACCOUNT = "sha256:" + "a" * 64
CONTENT = "sha256:" + "c" * 64
OLD_CONTENT = "sha256:" + "d" * 64
ARTIFACT = "e" * 64
MASTER_HASH = "f" * 64


def _record(*, version: str, current: bool, content_hash: str):
    return HHObservedResumeVersion(
        hh_resume_id="resume-1",
        version_token=version,
        availability=HHObservedResumeAvailability.ACTIVE,
        is_current=current,
        observed_at="2026-09-11T08:59:00+00:00",
        content_hash=content_hash,
    )


def _binding(*, version: str, content_hash: str):
    return KnownHHArtifactBinding(
        account_scope_hash=ACCOUNT,
        hh_resume_id="resume-1",
        version_token=version,
        artifact_identity_key=ARTIFACT if version == "v1" else "1" * 64,
        master_revision_id="rev-1",
        master_content_hash=MASTER_HASH,
        content_hash=content_hash,
        captured_at="2026-09-11T08:30:00+00:00",
    )


def _submitted(version: str):
    return SubmittedHHResumeVersion(
        account_scope_hash=ACCOUNT,
        hh_resume_id="resume-1",
        version_token=version,
    )


def _resolve(snapshot, *, bindings, submitted):
    return resolve_hh_inventory(
        snapshot,
        trusted_bindings=bindings,
        submitted_versions=submitted,
        current_master_revision_id="rev-1",
        current_master_content_hash=MASTER_HASH,
        now="2026-09-11T09:05:00+00:00",
        max_age_seconds=600,
    )


def test_observed_historical_submitted_version_must_have_trusted_binding() -> None:
    snapshot = build_hh_inventory_snapshot(
        (
            _record(version="v0", current=False, content_hash=OLD_CONTENT),
            _record(version="v1", current=True, content_hash=CONTENT),
        ),
        account_scope_hash=ACCOUNT,
        captured_at="2026-09-11T09:00:00+00:00",
    )
    resolution = _resolve(
        snapshot,
        bindings=(_binding(version="v1", content_hash=CONTENT),),
        submitted=(_submitted("v0"),),
    )
    assert resolution.materialization_safe is False
    assert HHInventoryIssueCode.SUBMITTED_VERSION_UNBOUND in {
        issue.code for issue in resolution.issues
    }


def test_bound_historical_submitted_version_is_preserved_locked() -> None:
    snapshot = build_hh_inventory_snapshot(
        (
            _record(version="v0", current=False, content_hash=OLD_CONTENT),
            _record(version="v1", current=True, content_hash=CONTENT),
        ),
        account_scope_hash=ACCOUNT,
        captured_at="2026-09-11T09:00:00+00:00",
    )
    resolution = _resolve(
        snapshot,
        bindings=(
            _binding(version="v0", content_hash=OLD_CONTENT),
            _binding(version="v1", content_hash=CONTENT),
        ),
        submitted=(_submitted("v0"),),
    )
    assert resolution.materialization_safe is True
    locked = [item for item in resolution.mapped_inventory if item.version_token == "v0"]
    assert len(locked) == 1
    assert locked[0].submitted_locked is True
    assert resolution.submitted_locked_count == 1


def test_public_inventory_api_rejects_wrong_record_and_snapshot_types_cleanly() -> None:
    with pytest.raises(HHInventoryError, match="RECORD_TYPE_INVALID"):
        build_hh_inventory_snapshot(
            ({"hh_resume_id": "not-a-dataclass"},),
            account_scope_hash=ACCOUNT,
            captured_at="2026-09-11T09:00:00+00:00",
        )

    with pytest.raises(HHInventoryError, match="SNAPSHOT_TYPE_INVALID"):
        resolve_hh_inventory(
            {"schema_version": 1},
            trusted_bindings=(),
            submitted_versions=(),
            current_master_revision_id="rev-1",
            current_master_content_hash=MASTER_HASH,
            now="2026-09-11T09:05:00+00:00",
            max_age_seconds=600,
        )
