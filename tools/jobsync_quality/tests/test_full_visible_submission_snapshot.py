from __future__ import annotations

import json

import pytest

from jobsync_quality.full_visible_submission_snapshot import (
    FullVisibleSubmissionSnapshotStore,
)
from jobsync_quality.submission_snapshot import (
    DirectorySubmissionSnapshotStore,
    SubmissionSnapshotError,
    is_resume_version_reference,
    parse_resume_version_reference,
)


def _fp(char: str) -> str:
    return "sha256:" + char * 64


def _payload() -> dict[str, object]:
    return {
        "schema_version": 2,
        "identity": ["Candidate Name"],
        "contacts": ["candidate@example.invalid"],
        "target_title": "Technical Project Manager",
        "profile": ["Master-backed sentence."],
        "portfolio": ["https://example.invalid/portfolio"],
        "skills": ["Delivery Management", "Jira"],
        "experience": [
            {
                "company": f"Company {index}",
                "location_url": None,
                "start_date": f"202{index}-01-01",
                "end_date": None if index == 4 else f"202{index}-12-01",
                "historical_title": f"Historical role {index}",
                "blocks": [f"Full description {index}.", f"Metric {index}: {index + 1}x."],
            }
            for index in range(5)
        ],
        "education": [{"blocks": ["University", "Degree"]}],
        "courses": [{"blocks": [f"Course {index}"]} for index in range(4)],
        "languages": [
            {"blocks": ["Russian", "Native"]},
            {"blocks": ["English", "Intermediate"]},
        ],
    }


def _payload_hash(payload: dict[str, object]) -> str:
    import hashlib

    raw = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _freeze(store: FullVisibleSubmissionSnapshotStore, **overrides):
    payload = _payload()
    data = {
        "opportunity_id": "OPP-0119",
        "submission_id": "SUB-1119",
        "vacancy_id": "123456789",
        "source_fork_fingerprint": _fp("1"),
        "master_revision": "master-revision-v2",
        "master_hash": _fp("2"),
        "canonical_base_fingerprint": _fp("3"),
        "adaptation_spec_id": "RAS-OPP-0119-test",
        "adaptation_spec_hash": _fp("4"),
        "full_visible_payload": payload,
        "full_visible_hash": _payload_hash(payload),
        "frozen_at": "2026-10-06T10:30:00Z",
    }
    data.update(overrides)
    return store.freeze(**data)


def test_v2_freeze_resolves_complete_candidate_facing_fork(tmp_path) -> None:
    store = FullVisibleSubmissionSnapshotStore(tmp_path)
    frozen = _freeze(store)

    parsed = parse_resume_version_reference(frozen.resume_version)
    assert parsed.schema_version == 2
    assert frozen.resume_version.startswith("resume-snapshot:v2:OPP-0119:RSNAP2-")
    assert is_resume_version_reference(frozen.resume_version)

    resolved = store.resolve(
        frozen.resume_version,
        expected_opportunity_id="OPP-0119",
        expected_submission_id="SUB-1119",
    )
    payload = json.loads(resolved.content.decode("utf-8"))
    assert len(payload["experience"]) == 5
    assert payload["experience"][0]["blocks"][0] == "Full description 0."
    assert resolved.full_visible_hash == _payload_hash(payload)
    assert resolved.source_fork_fingerprint == _fp("1")


def test_v1_store_remains_backward_compatible_and_rejects_v2_reference(tmp_path) -> None:
    v1 = DirectorySubmissionSnapshotStore(tmp_path / "v1")
    frozen = v1.freeze(
        opportunity_id="OPP-0042",
        submission_id="SUB-0042",
        source_resume_id="legacy-resume",
        source_revision_id=None,
        content=b"historical exact bytes",
        frozen_at="2026-10-02T09:30:00Z",
    )
    assert parse_resume_version_reference(frozen.resume_version).schema_version == 1

    v2 = _freeze(FullVisibleSubmissionSnapshotStore(tmp_path / "v2"))
    with pytest.raises(SubmissionSnapshotError, match="SCHEMA_UNSUPPORTED"):
        v1.resolve(
            v2.resume_version,
            expected_opportunity_id="OPP-0119",
            expected_submission_id="SUB-1119",
        )


def test_short_experience_or_missing_full_description_cannot_be_snapshotted(tmp_path) -> None:
    store = FullVisibleSubmissionSnapshotStore(tmp_path)
    payload = _payload()
    payload["shortExperience"] = [{"company": "Company 0"}]
    with pytest.raises(
        SubmissionSnapshotError,
        match="FULL_VISIBLE_SHORTEXPERIENCE_INSUFFICIENT",
    ):
        _freeze(
            store,
            full_visible_payload=payload,
            full_visible_hash=_payload_hash(payload),
        )

    payload = _payload()
    payload["experience"][0]["blocks"] = []
    with pytest.raises(
        SubmissionSnapshotError,
        match="EXPERIENCE_DESCRIPTION_MISSING",
    ):
        _freeze(
            store,
            full_visible_payload=payload,
            full_visible_hash=_payload_hash(payload),
        )


def test_snapshot_hash_must_equal_complete_full_visible_payload(tmp_path) -> None:
    store = FullVisibleSubmissionSnapshotStore(tmp_path)
    with pytest.raises(SubmissionSnapshotError, match="FULL_VISIBLE_SNAPSHOT_HASH_MISMATCH"):
        _freeze(store, full_visible_hash=_fp("9"))


def test_canonical_base_identity_cannot_be_frozen_as_submitted_fork(tmp_path) -> None:
    store = FullVisibleSubmissionSnapshotStore(tmp_path)
    with pytest.raises(
        SubmissionSnapshotError,
        match="CANONICAL_BASE_NOT_SUBMITTABLE",
    ):
        _freeze(
            store,
            source_fork_fingerprint=_fp("3"),
            canonical_base_fingerprint=_fp("3"),
        )


def test_v2_snapshot_is_immutable_and_tamper_evident(tmp_path) -> None:
    store = FullVisibleSubmissionSnapshotStore(tmp_path)
    frozen = _freeze(store)
    path = tmp_path / frozen.resolver_locator
    record = json.loads(path.read_text(encoding="utf-8"))
    record["content_b64"] = "dGFtcGVyZWQ="
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(
        SubmissionSnapshotError,
        match="CONTENT_(SIZE|HASH)_MISMATCH",
    ):
        store.resolve(
            frozen.resume_version,
            expected_opportunity_id="OPP-0119",
            expected_submission_id="SUB-1119",
        )
