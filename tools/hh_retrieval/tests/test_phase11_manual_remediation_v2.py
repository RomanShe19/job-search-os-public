from __future__ import annotations

from dataclasses import replace

import pytest

from hh_retrieval.phase11_manual_remediation import ManualPageEvidence, SweepName
from hh_retrieval.phase11_manual_remediation_v2 import (
    MANUAL_CAPTURE_POLICY_VERSION_V2,
    MANUAL_REMEDIATION_REVISION_V2,
    compare_partition_sweeps_v2,
    new_manual_capture_state_v2,
    record_manual_page_v2,
    should_consume_raw_capture,
    validate_manual_state_history_v2,
)
from hh_retrieval.phase11_remediation import CandidatePartition


def _page(
    *,
    sweep: SweepName,
    page_index: int,
    ids: tuple[str, ...],
    keys: tuple[str, ...] | None = None,
) -> ManualPageEvidence:
    if keys is None:
        keys = tuple(f"2026-08-24T08:{index:02d}:00+00:00" for index, _ in enumerate(ids))
    return ManualPageEvidence(
        lane_id="implementation-manager",
        geography_lane_id="russia_remote",
        sweep=sweep,
        page_index=page_index,
        vacancy_ids=ids,
        publication_keys=keys,
    )


def _state():
    return new_manual_capture_state_v2(
        candidate_manifest_fingerprint="sha256:" + "a" * 64,
        sample_digest="sha256:" + "b" * 64,
        relevant_miss_digest="sha256:" + "c" * 64,
    )


def _schedule() -> tuple[CandidatePartition, ...]:
    return (
        CandidatePartition(
            lane_id="implementation-manager",
            geography_lane_id="russia_remote",
            query_id="p11r-implementation-manager",
            partition_id="russia_remote",
            base_url="https://hh.ru/search/vacancy?text=Implementation+Manager&area=113",
            max_page=9,
        ),
    )


def test_manual_v2_is_separate_versioned_contract() -> None:
    assert MANUAL_REMEDIATION_REVISION_V2 == "phase11-remediation-manual-v2"
    assert MANUAL_CAPTURE_POLICY_VERSION_V2 == "phase11-manual-browser-set-stable-double-sweep-v2"


def test_v2_accepts_reordering_and_page_redistribution_when_global_evidence_matches() -> None:
    a = (
        _page(
            sweep=SweepName.A,
            page_index=0,
            ids=("101", "102"),
            keys=("2026-08-24T08:01:00+00:00", "2026-08-24T08:02:00+00:00"),
        ),
        _page(sweep=SweepName.A, page_index=1, ids=()),
    )
    b = (
        _page(
            sweep=SweepName.B,
            page_index=0,
            ids=("102",),
            keys=("2026-08-24T08:02:00+00:00",),
        ),
        _page(
            sweep=SweepName.B,
            page_index=1,
            ids=("101",),
            keys=("2026-08-24T08:01:00+00:00",),
        ),
        _page(sweep=SweepName.B, page_index=2, ids=()),
    )
    assert compare_partition_sweeps_v2(a, b) is None

    state = replace(_state(), pages=(*a, *b))
    validate_manual_state_history_v2(state=state, schedule=_schedule())


def test_v2_poison_on_vacancy_set_drift_only_after_b_terminal_boundary() -> None:
    state = _state()
    for page in (
        _page(sweep=SweepName.A, page_index=0, ids=("101", "102")),
        _page(sweep=SweepName.A, page_index=1, ids=()),
        _page(sweep=SweepName.B, page_index=0, ids=("102", "103")),
    ):
        state = record_manual_page_v2(state=state, page=page, max_page=9)
        assert state.poison_reason is None

    state = record_manual_page_v2(
        state=state,
        page=_page(sweep=SweepName.B, page_index=1, ids=()),
        max_page=9,
    )
    assert state.poison_reason == "VACANCY_SET_DRIFT"
    validate_manual_state_history_v2(state=state, schedule=_schedule())


def test_v2_poison_on_publication_key_drift_for_same_vacancy_set() -> None:
    state = _state()
    a0 = _page(
        sweep=SweepName.A,
        page_index=0,
        ids=("101",),
        keys=("2026-08-24T08:01:00+00:00",),
    )
    for page in (a0, _page(sweep=SweepName.A, page_index=1, ids=())):
        state = record_manual_page_v2(state=state, page=page, max_page=9)

    state = record_manual_page_v2(
        state=state,
        page=replace(
            a0,
            sweep=SweepName.B,
            publication_keys=("2026-08-24T08:05:00+00:00",),
        ),
        max_page=9,
    )
    assert state.poison_reason is None
    state = record_manual_page_v2(
        state=state,
        page=_page(sweep=SweepName.B, page_index=1, ids=()),
        max_page=9,
    )
    assert state.poison_reason == "PUBLICATION_KEY_DRIFT"
    validate_manual_state_history_v2(state=state, schedule=_schedule())


def test_v2_replay_rejects_clean_state_that_hides_set_drift() -> None:
    pages = (
        _page(sweep=SweepName.A, page_index=0, ids=("101",)),
        _page(sweep=SweepName.A, page_index=1, ids=()),
        _page(sweep=SweepName.B, page_index=0, ids=("102",)),
        _page(sweep=SweepName.B, page_index=1, ids=()),
    )
    forged_clean = replace(_state(), pages=pages)
    with pytest.raises(ValueError, match="omits"):
        validate_manual_state_history_v2(state=forged_clean, schedule=_schedule())


def test_v2_replay_rejects_forged_poison_without_supporting_evidence() -> None:
    pages = (
        _page(sweep=SweepName.A, page_index=0, ids=("101",)),
        _page(sweep=SweepName.A, page_index=1, ids=()),
        _page(sweep=SweepName.B, page_index=0, ids=("101",)),
        _page(sweep=SweepName.B, page_index=1, ids=()),
    )
    forged_poison = replace(_state(), pages=pages, poison_reason="VACANCY_SET_DRIFT")
    with pytest.raises(ValueError, match="lacks supporting evidence"):
        validate_manual_state_history_v2(state=forged_poison, schedule=_schedule())


def test_v2_rejects_v1_state_revision_instead_of_silently_migrating() -> None:
    wrong_revision = replace(_state(), remediation_revision="phase11-remediation-manual-v1")
    with pytest.raises(ValueError, match="revision drifted"):
        validate_manual_state_history_v2(state=wrong_revision, schedule=_schedule())


def test_v2_no_empty_boundary_poison_is_durable_and_replay_valid() -> None:
    state = _state()
    for page_index in range(10):
        state = record_manual_page_v2(
            state=state,
            page=_page(
                sweep=SweepName.A,
                page_index=page_index,
                ids=(str(1000 + page_index),),
            ),
            max_page=9,
        )
    assert state.poison_reason == "NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE"
    validate_manual_state_history_v2(state=state, schedule=_schedule())


def test_v2_still_rejects_duplicates_within_a_sweep() -> None:
    state = _state()
    state = record_manual_page_v2(
        state=state,
        page=_page(sweep=SweepName.A, page_index=0, ids=("101",)),
        max_page=9,
    )
    with pytest.raises(ValueError, match="duplicate"):
        record_manual_page_v2(
            state=state,
            page=_page(sweep=SweepName.A, page_index=1, ids=("101",)),
            max_page=9,
        )


def test_v2_still_requires_sweep_a_terminal_empty_before_b() -> None:
    state = _state()
    state = record_manual_page_v2(
        state=state,
        page=_page(sweep=SweepName.A, page_index=0, ids=("101",)),
        max_page=9,
    )
    with pytest.raises(ValueError, match="sweep B"):
        record_manual_page_v2(
            state=state,
            page=_page(sweep=SweepName.B, page_index=0, ids=("101",)),
            max_page=9,
        )


def test_v2_poisoned_capture_never_consumes_raw_evidence() -> None:
    clean = _state()
    poisoned = replace(clean, poison_reason="VACANCY_SET_DRIFT")
    assert should_consume_raw_capture(requested=True, state=clean) is True
    assert should_consume_raw_capture(requested=True, state=poisoned) is False
