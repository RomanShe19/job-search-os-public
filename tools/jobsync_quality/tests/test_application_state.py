from __future__ import annotations

import pytest

from jobsync_quality.application_state import (
    SubmissionRow,
    assert_no_false_submission,
    assert_sent_payload_immutable,
    validate_application_log,
)
from jobsync_quality.contracts import QualityContractError
from jobsync_quality.submission_snapshot import DirectorySubmissionSnapshotStore


def frozen_resume(
    store,
    *,
    submission_id="SUB-0001",
    opportunity_id="OPP-001",
    content=None,
):
    return store.freeze(
        opportunity_id=opportunity_id,
        submission_id=submission_id,
        source_resume_id="master-doc",
        source_revision_id="master-rev-1",
        content=content or f"resume bytes for {submission_id}".encode(),
        frozen_at="2026-10-02T09:30:00Z",
    )


def row(resume_version: str, **overrides: str) -> SubmissionRow:
    data = {
        "submission_id": "SUB-0001",
        "opportunity_id": "OPP-001",
        "submitted_at": "2026-09-17T12:30+03:00",
        "channel": "corporate",
        "resume_version": resume_version,
        "cover_payload": "N/A",
        "extra_payload": "N/A",
        "capture_basis": "CONFIRMED_EXACT",
        "supersedes_submission_id": "",
    }
    data.update(overrides)
    return SubmissionRow(**data)


def test_valid_log_and_forward_correction_preserve_prior_snapshot(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    first_snapshot = frozen_resume(store)
    correction_snapshot = frozen_resume(
        store,
        submission_id="SUB-0002",
        content=b"corrected exact submitted resume bytes",
    )
    first = row(first_snapshot.resume_version)
    correction = row(
        correction_snapshot.resume_version,
        submission_id="SUB-0002",
        cover_payload="corrected historical capture",
        supersedes_submission_id="SUB-0001",
    )

    validate_application_log([first, correction], resume_version_resolver=store)
    prior = store.resolve(
        first.resume_version,
        expected_opportunity_id="OPP-001",
        expected_submission_id="SUB-0001",
    )
    assert prior.content == b"resume bytes for SUB-0001"


def test_correction_cannot_cross_opportunity(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    first_snapshot = frozen_resume(store)
    correction_snapshot = frozen_resume(
        store,
        submission_id="SUB-0002",
        opportunity_id="OPP-002",
    )
    first = row(first_snapshot.resume_version)
    correction = row(
        correction_snapshot.resume_version,
        submission_id="SUB-0002",
        opportunity_id="OPP-002",
        supersedes_submission_id="SUB-0001",
    )
    with pytest.raises(QualityContractError, match="cross opportunity"):
        validate_application_log([first, correction], resume_version_resolver=store)


def test_pre_send_snapshot_does_not_create_false_submission(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen_resume(store)
    with pytest.raises(QualityContractError, match="false submission"):
        assert_no_false_submission("PRE_SEND_SNAPSHOT", row_created=True)


def test_actual_attempt_requires_resolvable_resume_reference(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    snapshot = frozen_resume(store)
    actual = row(snapshot.resume_version)

    assert_no_false_submission("ACTUAL_SUBMISSION_ATTEMPT", row_created=True)
    with pytest.raises(QualityContractError, match="resolver is required"):
        validate_application_log([actual])
    validate_application_log([actual], resume_version_resolver=store)


def test_legacy_vague_resume_version_is_not_silently_exact(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    with pytest.raises(QualityContractError, match="not an exact snapshot reference"):
        validate_application_log(
            [row("master-derived-v1")],
            resume_version_resolver=store,
        )


def test_broken_resume_reference_fails_application_log_closed(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    snapshot = frozen_resume(store)
    (tmp_path / snapshot.resolver_locator).unlink()

    with pytest.raises(QualityContractError, match="resolution failed.*SNAPSHOT_MISSING"):
        validate_application_log([row(snapshot.resume_version)], resume_version_resolver=store)


def test_sent_payload_is_immutable(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    snapshot = frozen_resume(store)
    before = row(snapshot.resume_version)
    after = row(snapshot.resume_version, cover_payload="rewritten after send")
    with pytest.raises(QualityContractError, match="immutable"):
        assert_sent_payload_immutable(before, after)


def test_date_only_precision_is_valid_but_naive_datetime_is_not(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    snapshot = frozen_resume(store)
    validate_application_log(
        [row(snapshot.resume_version, submitted_at="2026-09-17")],
        resume_version_resolver=store,
    )
    with pytest.raises(QualityContractError, match="submitted_at"):
        validate_application_log(
            [row(snapshot.resume_version, submitted_at="2026-09-17T12:30:00")],
            resume_version_resolver=store,
        )
