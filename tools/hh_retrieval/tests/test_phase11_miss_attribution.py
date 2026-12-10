from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from hh_retrieval.phase8 import load_manifest, manifest_fingerprint
from hh_retrieval.phase11 import DEFAULT_PHASE11_CONTRACT
from hh_retrieval.phase11_miss_attribution import (
    AttributionClass,
    AttributionState,
    RelevantMiss,
    build_attribution_summary,
    classify_lane_choice,
    load_local_attribution_state,
    record_attribution,
    write_local_attribution_state,
)


MANIFEST_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")
SAMPLE_DIGEST = DEFAULT_PHASE11_CONTRACT.expected_sample_digest
MISS_DIGEST = "sha256:" + "1" * 64


def _state() -> AttributionState:
    manifest = load_manifest(MANIFEST_PATH)
    return AttributionState(
        schema_version=1,
        scope_revision=DEFAULT_PHASE11_CONTRACT.scope_revision,
        phase8_manifest_fingerprint=manifest_fingerprint(manifest),
        sample_digest=SAMPLE_DIGEST,
        relevant_miss_digest=MISS_DIGEST,
        decisions=(),
    )


def _miss(vacancy_id: str, reason_code: str = "phase11-project") -> RelevantMiss:
    return RelevantMiss(
        vacancy_id=vacancy_id,
        evidence_digest="sha256:" + vacancy_id.zfill(64)[-64:],
        reason_code=reason_code,
    )


def _string_values(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, dict):
        return tuple(item for child in value.values() for item in _string_values(child))
    if isinstance(value, list):
        return tuple(item for child in value for item in _string_values(child))
    return ()


def test_classifies_existing_unexecuted_lane_without_changing_matrix() -> None:
    manifest = load_manifest(MANIFEST_PATH)

    result = classify_lane_choice(lane_id="project-manager", manifest=manifest)

    assert result is AttributionClass.EXISTING_LANE_NOT_EXECUTED


def test_classifies_existing_executed_lane_as_rerun_required() -> None:
    manifest = load_manifest(MANIFEST_PATH)

    result = classify_lane_choice(lane_id="it-project-manager", manifest=manifest)

    assert result is AttributionClass.EXISTING_LANE_EXECUTED_BUT_MISSED


def test_none_choice_means_new_lane_required() -> None:
    manifest = load_manifest(MANIFEST_PATH)

    result = classify_lane_choice(lane_id=None, manifest=manifest)

    assert result is AttributionClass.NEW_LANE_REQUIRED


def test_unknown_lane_fails_closed() -> None:
    manifest = load_manifest(MANIFEST_PATH)

    with pytest.raises(ValueError, match="unknown Phase 8 precision lane"):
        classify_lane_choice(lane_id="invented-lane", manifest=manifest)


def test_recording_binds_decision_to_exact_evidence_digest() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    miss = _miss("101")

    updated = record_attribution(
        state=_state(),
        miss=miss,
        lane_id="project-manager",
        manifest=manifest,
    )

    assert len(updated.decisions) == 1
    decision = updated.decisions[0]
    assert decision.vacancy_id == "101"
    assert decision.evidence_digest == miss.evidence_digest
    assert decision.lane_id == "project-manager"
    assert decision.attribution_class is AttributionClass.EXISTING_LANE_NOT_EXECUTED


def test_duplicate_or_changed_evidence_decision_fails_closed() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    miss = _miss("101")
    first = record_attribution(
        state=_state(),
        miss=miss,
        lane_id="project-manager",
        manifest=manifest,
    )

    changed = replace(miss, evidence_digest="sha256:" + "f" * 64)
    with pytest.raises(ValueError, match="already attributed"):
        record_attribution(
            state=first,
            miss=changed,
            lane_id="project-manager",
            manifest=manifest,
        )


def test_safe_summary_contains_only_aggregates_and_lane_counts() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    misses = (
        _miss("101", "phase11-project"),
        _miss("102", "phase11-delivery"),
        _miss("103", "phase11-implementation"),
    )
    state = _state()
    state = record_attribution(
        state=state,
        miss=misses[0],
        lane_id="project-manager",
        manifest=manifest,
    )
    state = record_attribution(
        state=state,
        miss=misses[1],
        lane_id="delivery-manager",
        manifest=manifest,
    )
    state = record_attribution(state=state, miss=misses[2], lane_id=None, manifest=manifest)

    summary = build_attribution_summary(
        state=state,
        misses=misses,
        manifest=manifest,
        sample_digest=SAMPLE_DIGEST,
        relevant_miss_digest=MISS_DIGEST,
    )
    payload = summary.as_dict()
    serialized = json.dumps(payload, sort_keys=True)
    string_values = set(_string_values(payload))

    assert payload["state"] == "PHASE11_MISS_ATTRIBUTION_COMPLETE"
    assert payload["relevant_miss_count"] == 3
    assert payload["attributed_count"] == 3
    assert payload["remaining_count"] == 0
    assert payload["existing_lane_not_executed_count"] == 1
    assert payload["existing_lane_executed_but_missed_count"] == 1
    assert payload["new_lane_required_count"] == 1
    assert payload["lane_counts"] == {"delivery-manager": 1, "project-manager": 1}
    assert payload["new_lane_required_by_track"] == {
        "implementation": 1,
        "project": 0,
        "delivery": 0,
    }
    assert "vacancy_id" not in serialized
    assert "evidence_digest" not in serialized
    for miss in misses:
        assert miss.vacancy_id not in string_values
        assert miss.evidence_digest not in string_values


def test_summary_rejects_state_provenance_drift() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    state = replace(_state(), relevant_miss_digest="sha256:" + "2" * 64)

    with pytest.raises(ValueError, match="relevant miss digest"):
        build_attribution_summary(
            state=state,
            misses=(_miss("101"),),
            manifest=manifest,
            sample_digest=SAMPLE_DIGEST,
            relevant_miss_digest=MISS_DIGEST,
        )


def test_local_state_must_live_under_runtime_and_round_trips(tmp_path: Path) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    path = runtime / "phase11-miss-attribution-local.json"
    state = _state()

    write_local_attribution_state(path, state)
    loaded = load_local_attribution_state(path)

    assert loaded == state

    with pytest.raises(ValueError, match=r"\.runtime"):
        write_local_attribution_state(tmp_path / "unsafe.json", state)


def test_state_file_refuses_symlink(tmp_path: Path) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    target = runtime / "target.json"
    target.write_text("{}", encoding="utf-8")
    link = runtime / "link.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation is not available")

    with pytest.raises(ValueError, match="symbolic link"):
        load_local_attribution_state(link)
