from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from hh_retrieval.phase8 import load_manifest, manifest_fingerprint
from hh_retrieval.phase11 import DEFAULT_PHASE11_CONTRACT
from hh_retrieval.phase11_miss_attribution import (
    AttributionClass,
    AttributionDecision,
    AttributionState,
    RelevantMiss,
    build_attribution_summary,
    load_local_attribution_state,
    write_local_attribution_state,
    write_safe_attribution_report,
)


MANIFEST_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")
MISS_DIGEST = "sha256:" + "a" * 64


def _state() -> AttributionState:
    manifest = load_manifest(MANIFEST_PATH)
    return AttributionState(
        schema_version=1,
        scope_revision=DEFAULT_PHASE11_CONTRACT.scope_revision,
        phase8_manifest_fingerprint=manifest_fingerprint(manifest),
        sample_digest=DEFAULT_PHASE11_CONTRACT.expected_sample_digest,
        relevant_miss_digest=MISS_DIGEST,
        decisions=(),
    )


def _miss(vacancy_id: str = "201") -> RelevantMiss:
    return RelevantMiss(
        vacancy_id=vacancy_id,
        evidence_digest="sha256:" + "b" * 64,
        reason_code="phase11-project",
    )


def test_incomplete_attribution_blocks_completion() -> None:
    manifest = load_manifest(MANIFEST_PATH)

    summary = build_attribution_summary(
        state=_state(),
        misses=(_miss(),),
        manifest=manifest,
        sample_digest=DEFAULT_PHASE11_CONTRACT.expected_sample_digest,
        relevant_miss_digest=MISS_DIGEST,
    )

    assert summary.state == "PHASE11_MISS_ATTRIBUTION_INCOMPLETE"
    assert summary.remaining_count == 1
    assert summary.blocking_reasons == ("PENDING_MISS_ATTRIBUTION",)


def test_existing_lane_miss_still_requires_versioned_matrix_remediation() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    miss = _miss()
    state = replace(
        _state(),
        decisions=(
            AttributionDecision(
                vacancy_id=miss.vacancy_id,
                evidence_digest=miss.evidence_digest,
                reason_code=miss.reason_code,
                lane_id="project-manager",
                attribution_class=AttributionClass.EXISTING_LANE_NOT_EXECUTED,
            ),
        ),
    )

    summary = build_attribution_summary(
        state=state,
        misses=(miss,),
        manifest=manifest,
        sample_digest=DEFAULT_PHASE11_CONTRACT.expected_sample_digest,
        relevant_miss_digest=MISS_DIGEST,
    )

    assert summary.matrix_revision_required is True
    assert summary.new_semantic_lane_required is False
    assert summary.existing_lane_rerun_required is True


def test_sample_digest_drift_fails_closed() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    state = replace(_state(), sample_digest="sha256:" + "c" * 64)

    with pytest.raises(ValueError, match="frozen sample digest"):
        build_attribution_summary(
            state=state,
            misses=(_miss(),),
            manifest=manifest,
            sample_digest=DEFAULT_PHASE11_CONTRACT.expected_sample_digest,
            relevant_miss_digest=MISS_DIGEST,
        )


def test_tampered_attribution_class_fails_closed() -> None:
    manifest = load_manifest(MANIFEST_PATH)
    miss = _miss()
    state = replace(
        _state(),
        decisions=(
            AttributionDecision(
                vacancy_id=miss.vacancy_id,
                evidence_digest=miss.evidence_digest,
                reason_code=miss.reason_code,
                lane_id="project-manager",
                attribution_class=AttributionClass.EXISTING_LANE_EXECUTED_BUT_MISSED,
            ),
        ),
    )

    with pytest.raises(ValueError, match="does not match the selected lane"):
        build_attribution_summary(
            state=state,
            misses=(miss,),
            manifest=manifest,
            sample_digest=DEFAULT_PHASE11_CONTRACT.expected_sample_digest,
            relevant_miss_digest=MISS_DIGEST,
        )


def test_runtime_path_cannot_escape_with_dotdot(tmp_path: Path) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    escaped = runtime / ".." / "escaped-state.json"

    with pytest.raises(ValueError, match=r"escape|runtime|\.runtime"):
        write_local_attribution_state(escaped, _state())

    assert not (tmp_path / "escaped-state.json").exists()


def test_runtime_path_rejects_symlink_ancestor(tmp_path: Path) -> None:
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = runtime / "linked"
    try:
        linked.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is not available")
    nested = linked / "child"
    nested.mkdir()
    state_path = nested / "state.json"

    with pytest.raises(ValueError, match="symbolic link"):
        write_local_attribution_state(state_path, _state())

    assert not state_path.exists()


def test_safe_report_refuses_overwrite_and_symlink(tmp_path: Path) -> None:
    manifest = load_manifest(MANIFEST_PATH)
    miss = _miss()
    state = replace(
        _state(),
        decisions=(
            AttributionDecision(
                vacancy_id=miss.vacancy_id,
                evidence_digest=miss.evidence_digest,
                reason_code=miss.reason_code,
                lane_id="project-manager",
                attribution_class=AttributionClass.EXISTING_LANE_NOT_EXECUTED,
            ),
        ),
    )
    summary = build_attribution_summary(
        state=state,
        misses=(miss,),
        manifest=manifest,
        sample_digest=DEFAULT_PHASE11_CONTRACT.expected_sample_digest,
        relevant_miss_digest=MISS_DIGEST,
    )
    report = tmp_path / "safe.json"
    write_safe_attribution_report(report, summary)

    with pytest.raises(ValueError, match="overwrite"):
        write_safe_attribution_report(report, summary)

    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "safe-link.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation is not available")
    with pytest.raises(ValueError, match="symbolic link"):
        write_safe_attribution_report(link, summary)


def test_loading_state_outside_runtime_fails_before_read(tmp_path: Path) -> None:
    outside = tmp_path / "state.json"
    outside.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match=r"\.runtime"):
        load_local_attribution_state(outside)
