from __future__ import annotations

import json

import pytest

from jobsync_quality.submission_snapshot import (
    DirectorySubmissionSnapshotStore,
    SubmissionSnapshotError,
    parse_resume_version_reference,
)

CONTENT = b"exact submitted resume bytes\nversion one\n"


def freeze(store: DirectorySubmissionSnapshotStore, **overrides):
    data = {
        "opportunity_id": "OPP-0042",
        "submission_id": "SUB-0042",
        "source_resume_id": "master-doc-1",
        "source_revision_id": "master-rev-7",
        "content": CONTENT,
        "frozen_at": "2026-10-02T09:30:00Z",
    }
    data.update(overrides)
    return store.freeze(**data)


def test_freeze_reference_resolves_exact_snapshot_and_hash(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)

    parsed = parse_resume_version_reference(frozen.resume_version)
    resolved = store.resolve(
        frozen.resume_version,
        expected_opportunity_id="OPP-0042",
        expected_submission_id="SUB-0042",
    )

    assert parsed.snapshot_id == frozen.snapshot_id
    assert parsed.content_sha256 == frozen.content_sha256
    assert resolved == frozen
    assert resolved.content == CONTENT
    assert resolved.source_resume_id == "master-doc-1"
    assert resolved.source_revision_id == "master-rev-7"


def test_same_input_retry_reuses_snapshot_identity_and_original_freeze_time(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    first = freeze(store)
    second = freeze(store, frozen_at="2026-10-02T10:30:00Z")

    assert second == first
    assert len(list(tmp_path.glob("RSNAP-*.json"))) == 1
    assert second.frozen_at == "2026-10-02T09:30:00Z"


def test_later_working_or_master_edits_cannot_change_historical_resolution(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)
    working_copy = bytearray(CONTENT)
    working_copy[:] = b"later edited master/resume bytes"

    resolved = store.resolve(
        frozen.resume_version,
        expected_opportunity_id="OPP-0042",
        expected_submission_id="SUB-0042",
    )

    assert bytes(working_copy) != resolved.content
    assert resolved.content == CONTENT
    assert resolved.content_sha256 == frozen.content_sha256


def test_wrong_opportunity_id_fails_closed(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)

    with pytest.raises(SubmissionSnapshotError, match="OPPORTUNITY_MISMATCH"):
        store.resolve(
            frozen.resume_version,
            expected_opportunity_id="OPP-9999",
            expected_submission_id="SUB-0042",
        )


def test_missing_snapshot_fails_closed(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)
    (tmp_path / frozen.resolver_locator).unlink()

    with pytest.raises(SubmissionSnapshotError, match="SNAPSHOT_MISSING"):
        store.resolve(
            frozen.resume_version,
            expected_opportunity_id="OPP-0042",
            expected_submission_id="SUB-0042",
        )


def test_reference_hash_mismatch_fails_closed(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)
    bad_reference = frozen.resume_version[:-64] + ("0" * 64)

    with pytest.raises(SubmissionSnapshotError, match="REFERENCE_HASH_MISMATCH"):
        store.resolve(
            bad_reference,
            expected_opportunity_id="OPP-0042",
            expected_submission_id="SUB-0042",
        )


def test_stored_content_hash_mismatch_fails_closed(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)
    path = tmp_path / frozen.resolver_locator
    record = json.loads(path.read_text(encoding="utf-8"))
    record["content_b64"] = "dGFtcGVyZWQ="
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(SubmissionSnapshotError, match="CONTENT_(SIZE|HASH)_MISMATCH"):
        store.resolve(
            frozen.resume_version,
            expected_opportunity_id="OPP-0042",
            expected_submission_id="SUB-0042",
        )


def test_broken_snapshot_record_fails_closed(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)
    (tmp_path / frozen.resolver_locator).write_text("{broken", encoding="utf-8")

    with pytest.raises(SubmissionSnapshotError, match="BROKEN_RECORD"):
        store.resolve(
            frozen.resume_version,
            expected_opportunity_id="OPP-0042",
            expected_submission_id="SUB-0042",
        )


def test_conflicting_duplicate_submission_identity_fails_without_overwrite(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)

    with pytest.raises(SubmissionSnapshotError, match="IDENTITY_CONFLICT"):
        freeze(store, content=b"different bytes for same submission identity")

    resolved = store.resolve(
        frozen.resume_version,
        expected_opportunity_id="OPP-0042",
        expected_submission_id="SUB-0042",
    )
    assert resolved.content == CONTENT


def test_same_snapshot_reference_cannot_bind_to_different_submission(tmp_path) -> None:
    store = DirectorySubmissionSnapshotStore(tmp_path)
    frozen = freeze(store)

    with pytest.raises(SubmissionSnapshotError, match="SUBMISSION_MISMATCH"):
        store.resolve(
            frozen.resume_version,
            expected_opportunity_id="OPP-0042",
            expected_submission_id="SUB-9999",
        )
