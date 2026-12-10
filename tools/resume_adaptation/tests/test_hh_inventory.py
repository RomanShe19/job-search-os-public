from __future__ import annotations

from dataclasses import replace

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
from resume_adaptation.materialization_intent import HHResumeInventoryState

ACCOUNT = "sha256:" + "a" * 64
OTHER_ACCOUNT = "sha256:" + "b" * 64
CONTENT = "sha256:" + "c" * 64
OTHER_CONTENT = "sha256:" + "d" * 64
ARTIFACT = "e" * 64
OTHER_ARTIFACT = "2" * 64
MASTER_HASH = "f" * 64
OLD_MASTER_HASH = "1" * 64
CAPTURED = "2026-09-11T09:00:00+00:00"
NOW = "2026-09-11T09:05:00+00:00"


def _record(
    *,
    resume_id: str = "resume-1",
    version: str | None = "v1",
    content_hash: str | None = CONTENT,
    availability: HHObservedResumeAvailability = HHObservedResumeAvailability.ACTIVE,
    current: bool = True,
    observed_at: str = "2026-09-11T08:59:00+00:00",
) -> HHObservedResumeVersion:
    return HHObservedResumeVersion(
        hh_resume_id=resume_id,
        version_token=version,
        availability=availability,
        is_current=current,
        observed_at=observed_at,
        content_hash=content_hash,
    )


def _binding(
    *,
    resume_id: str = "resume-1",
    version: str = "v1",
    content_hash: str = CONTENT,
    account: str = ACCOUNT,
    master_revision: str = "rev-1",
    master_hash: str = MASTER_HASH,
    captured_at: str = "2026-09-11T08:30:00+00:00",
    artifact_identity_key: str = ARTIFACT,
) -> KnownHHArtifactBinding:
    return KnownHHArtifactBinding(
        account_scope_hash=account,
        hh_resume_id=resume_id,
        version_token=version,
        artifact_identity_key=artifact_identity_key,
        master_revision_id=master_revision,
        master_content_hash=master_hash,
        content_hash=content_hash,
        captured_at=captured_at,
    )


def _snapshot(*records: HHObservedResumeVersion):
    return build_hh_inventory_snapshot(
        records,
        account_scope_hash=ACCOUNT,
        captured_at=CAPTURED,
    )


def _resolve(snapshot, *, bindings=(), submitted=(), now: str = NOW, max_age: int = 600):
    return resolve_hh_inventory(
        snapshot,
        trusted_bindings=bindings,
        submitted_versions=submitted,
        current_master_revision_id="rev-1",
        current_master_content_hash=MASTER_HASH,
        now=now,
        max_age_seconds=max_age,
    )


def test_empty_inventory_is_valid_and_materialization_safe_when_fresh() -> None:
    resolution = _resolve(_snapshot())
    assert resolution.materialization_safe is True
    assert resolution.current_record_count == 0
    assert resolution.mapped_current_count == 0
    assert resolution.mapped_inventory == ()
    assert resolution.issues == ()


def test_exact_bound_current_version_maps_active_and_preserves_submission_lock() -> None:
    snapshot = _snapshot(_record())
    submitted = SubmittedHHResumeVersion(
        account_scope_hash=ACCOUNT,
        hh_resume_id="resume-1",
        version_token="v1",
    )
    resolution = _resolve(snapshot, bindings=(_binding(),), submitted=(submitted,))
    assert resolution.materialization_safe is True
    assert resolution.current_record_count == 1
    assert resolution.mapped_current_count == 1
    assert resolution.submitted_locked_count == 1
    assert len(resolution.mapped_inventory) == 1
    item = resolution.mapped_inventory[0]
    assert item.state is HHResumeInventoryState.ACTIVE
    assert item.submitted_locked is True
    assert item.content_hash == CONTENT


def test_bound_current_version_on_old_master_maps_stale_without_losing_inventory() -> None:
    resolution = _resolve(
        _snapshot(_record()),
        bindings=(
            _binding(master_revision="rev-old", master_hash=OLD_MASTER_HASH),
        ),
    )
    assert resolution.materialization_safe is True
    assert resolution.mapped_inventory[0].state is HHResumeInventoryState.STALE


def test_non_active_remote_version_maps_retired() -> None:
    resolution = _resolve(
        _snapshot(_record(availability=HHObservedResumeAvailability.INACTIVE)),
        bindings=(_binding(),),
    )
    assert resolution.materialization_safe is True
    assert resolution.mapped_inventory[0].state is HHResumeInventoryState.RETIRED


def test_unbound_current_version_blocks_materialization_inventory() -> None:
    resolution = _resolve(_snapshot(_record()))
    assert resolution.materialization_safe is False
    assert resolution.mapped_current_count == 0
    assert resolution.issues[0].code is HHInventoryIssueCode.CURRENT_VERSION_UNBOUND


@pytest.mark.parametrize(
    ("record", "issue"),
    [
        (_record(version=None), HHInventoryIssueCode.CURRENT_VERSION_TOKEN_MISSING),
        (_record(content_hash=None), HHInventoryIssueCode.CURRENT_CONTENT_HASH_MISSING),
    ],
)
def test_missing_current_identity_blocks(record, issue) -> None:
    resolution = _resolve(_snapshot(record))
    assert resolution.materialization_safe is False
    assert issue in {item.code for item in resolution.issues}


def test_binding_content_hash_mismatch_blocks() -> None:
    resolution = _resolve(
        _snapshot(_record()),
        bindings=(_binding(content_hash=OTHER_CONTENT),),
    )
    assert resolution.materialization_safe is False
    assert HHInventoryIssueCode.BINDING_CONTENT_HASH_MISMATCH in {
        item.code for item in resolution.issues
    }


def test_stale_snapshot_blocks_even_when_inventory_is_fully_bound() -> None:
    resolution = _resolve(
        _snapshot(_record()),
        bindings=(_binding(),),
        now="2026-09-11T10:00:01+00:00",
        max_age=3600,
    )
    assert resolution.materialization_safe is False
    assert HHInventoryIssueCode.SNAPSHOT_STALE in {item.code for item in resolution.issues}


def test_historical_unbound_version_does_not_block_current_complete_inventory() -> None:
    snapshot = _snapshot(
        _record(),
        _record(
            version="v0",
            content_hash=OTHER_CONTENT,
            current=False,
            observed_at="2026-09-10T08:00:00+00:00",
        ),
    )
    resolution = _resolve(snapshot, bindings=(_binding(),))
    assert resolution.materialization_safe is True
    assert resolution.current_record_count == 1
    assert resolution.mapped_current_count == 1


def test_snapshot_rejects_resume_history_without_a_current_version() -> None:
    with pytest.raises(HHInventoryError, match="CURRENT_VERSION_MISSING"):
        _snapshot(_record(version="v0", current=False))


def test_snapshot_rejects_duplicate_version_identity() -> None:
    with pytest.raises(HHInventoryError, match="DUPLICATE_VERSION_RECORD"):
        _snapshot(_record(), _record())


def test_snapshot_rejects_multiple_current_versions_for_same_resume() -> None:
    with pytest.raises(HHInventoryError, match="MULTIPLE_CURRENT_VERSIONS"):
        _snapshot(_record(version="v1"), _record(version="v2", content_hash=OTHER_CONTENT))


def test_snapshot_rejects_non_boolean_current_flag_without_coercion() -> None:
    bad = replace(_record(), is_current=1)
    with pytest.raises(HHInventoryError, match="BOOL_INVALID:is_current"):
        _snapshot(bad)


def test_snapshot_rejects_non_string_time_with_domain_error() -> None:
    bad = replace(_record(), observed_at=123)
    with pytest.raises(HHInventoryError, match="TEXT_INVALID:observed_at"):
        _snapshot(bad)


def test_snapshot_digest_tamper_fails_closed() -> None:
    snapshot = replace(_snapshot(_record()), snapshot_digest="sha256:" + "0" * 64)
    with pytest.raises(HHInventoryError, match="SNAPSHOT_DIGEST_MISMATCH"):
        _resolve(snapshot, bindings=(_binding(),))


def test_binding_account_scope_mismatch_fails_closed() -> None:
    with pytest.raises(HHInventoryError, match="BINDING_ACCOUNT_SCOPE_MISMATCH"):
        _resolve(_snapshot(_record()), bindings=(_binding(account=OTHER_ACCOUNT),))


def test_submitted_version_account_scope_mismatch_fails_closed() -> None:
    submitted = SubmittedHHResumeVersion(
        account_scope_hash=OTHER_ACCOUNT,
        hh_resume_id="resume-1",
        version_token="v1",
    )
    with pytest.raises(HHInventoryError, match="SUBMITTED_ACCOUNT_SCOPE_MISMATCH"):
        _resolve(_snapshot(_record()), bindings=(_binding(),), submitted=(submitted,))


def test_binding_cannot_claim_provenance_created_after_inventory_snapshot() -> None:
    future_binding = _binding(captured_at="2026-09-11T09:06:00+00:00")
    with pytest.raises(HHInventoryError, match="BINDING_AFTER_SNAPSHOT"):
        _resolve(_snapshot(_record()), bindings=(future_binding,))


def test_duplicate_trusted_binding_and_duplicate_submission_fail_closed() -> None:
    snapshot = _snapshot(_record())
    binding = _binding()
    with pytest.raises(HHInventoryError, match="DUPLICATE_TRUSTED_BINDING"):
        _resolve(snapshot, bindings=(binding, binding))

    submitted = SubmittedHHResumeVersion(
        account_scope_hash=ACCOUNT,
        hh_resume_id="resume-1",
        version_token="v1",
    )
    with pytest.raises(HHInventoryError, match="DUPLICATE_SUBMITTED_VERSION"):
        _resolve(snapshot, bindings=(binding,), submitted=(submitted, submitted))


def test_artifact_identity_cannot_alias_different_content_or_master() -> None:
    snapshot = _snapshot(
        _record(resume_id="resume-1", version="v1", content_hash=CONTENT),
        _record(resume_id="resume-2", version="v1", content_hash=OTHER_CONTENT),
    )
    one = _binding(resume_id="resume-1", content_hash=CONTENT)
    two = _binding(
        resume_id="resume-2",
        content_hash=OTHER_CONTENT,
        artifact_identity_key=ARTIFACT,
    )
    with pytest.raises(HHInventoryError, match="ARTIFACT_IDENTITY_CONFLICT"):
        _resolve(snapshot, bindings=(one, two))


def test_exact_duplicate_artifacts_remain_visible_for_m2_duplicate_guard() -> None:
    snapshot = _snapshot(
        _record(resume_id="resume-1", version="v1"),
        _record(resume_id="resume-2", version="v1"),
    )
    one = _binding(resume_id="resume-1", artifact_identity_key=ARTIFACT)
    two = _binding(resume_id="resume-2", artifact_identity_key=ARTIFACT)
    resolution = _resolve(snapshot, bindings=(one, two))
    assert resolution.materialization_safe is True
    assert len(resolution.mapped_inventory) == 2
    assert {item.artifact_identity_key for item in resolution.mapped_inventory} == {ARTIFACT}


def test_boolean_max_age_is_rejected_instead_of_becoming_one_second() -> None:
    with pytest.raises(HHInventoryError, match="MAX_AGE_INVALID"):
        _resolve(_snapshot(), max_age=True)


def test_display_title_is_not_an_inventory_identity_field() -> None:
    # Same-title collisions cannot influence identity because the sanitized contract
    # intentionally excludes human-readable resume titles from reusable identity.
    assert "title" not in HHObservedResumeVersion.__dataclass_fields__
