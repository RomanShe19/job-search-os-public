from __future__ import annotations

from dataclasses import replace

import pytest

from hh_retrieval.phase11_manual_remediation import ManualPageEvidence, SweepName
from hh_retrieval.phase11_manual_remediation_v2 import new_manual_capture_state_v2
from hh_retrieval.phase11_manual_remediation_v3 import (
    MANUAL_CAPTURE_POLICY_VERSION_V3,
    MANUAL_REMEDIATION_REVISION_V3,
    compare_partition_sweeps_v3,
    migrate_manual_capture_state_v2_to_v3,
    new_manual_capture_state_v3,
    record_manual_page_v3,
    validate_manual_state_history_v3,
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
        lane_id="it-project-manager",
        geography_lane_id="russia_remote",
        sweep=sweep,
        page_index=page_index,
        vacancy_ids=ids,
        publication_keys=keys,
    )


def _state_v3():
    return new_manual_capture_state_v3(
        candidate_manifest_fingerprint="sha256:" + "a" * 64,
        sample_digest="sha256:" + "b" * 64,
        relevant_miss_digest="sha256:" + "c" * 64,
    )


def _state_v2():
    return new_manual_capture_state_v2(
        candidate_manifest_fingerprint="sha256:" + "a" * 64,
        sample_digest="sha256:" + "b" * 64,
        relevant_miss_digest="sha256:" + "c" * 64,
    )


def _schedule() -> tuple[CandidatePartition, ...]:
    return (
        CandidatePartition(
            lane_id="it-project-manager",
            geography_lane_id="russia_remote",
            query_id="p11r-it-project-manager",
            partition_id="russia_remote",
            base_url="https://hh.ru/search/vacancy?text=IT+Project+Manager&area=113",
            max_page=9,
        ),
    )


def test_manual_v3_is_a_separate_versioned_contract() -> None:
    assert MANUAL_REMEDIATION_REVISION_V3 == "phase11-remediation-manual-v3"
    assert MANUAL_CAPTURE_POLICY_VERSION_V3 == (
        "phase11-manual-browser-canonical-set-stable-double-sweep-v3"
    )


def test_v3_accepts_same_identity_and_publication_key_across_pages_in_one_sweep() -> None:
    key = "2026-08-22T07:17:45.873000+00:00"
    state = record_manual_page_v3(
        state=_state_v3(),
        page=_page(sweep=SweepName.A, page_index=0, ids=("136391282",), keys=(key,)),
        max_page=9,
    )
    state = record_manual_page_v3(
        state=state,
        page=_page(
            sweep=SweepName.A,
            page_index=1,
            ids=("136391282", "200"),
            keys=(key, "2026-08-22T08:00:00+00:00"),
        ),
        max_page=9,
    )

    assert len(state.pages) == 2
    validate_manual_state_history_v3(state=state, schedule=_schedule())


def test_v3_rejects_conflicting_publication_key_for_duplicate_identity() -> None:
    state = record_manual_page_v3(
        state=_state_v3(),
        page=_page(
            sweep=SweepName.A,
            page_index=0,
            ids=("136391282",),
            keys=("2026-08-22T07:17:45.873000+00:00",),
        ),
        max_page=9,
    )

    with pytest.raises(ValueError, match="conflicting publication evidence"):
        record_manual_page_v3(
            state=state,
            page=_page(
                sweep=SweepName.A,
                page_index=1,
                ids=("136391282",),
                keys=("2026-08-22T07:18:00+00:00",),
            ),
            max_page=9,
        )


def test_v3_replay_rejects_forged_conflicting_duplicate_history() -> None:
    forged = replace(
        _state_v3(),
        pages=(
            _page(
                sweep=SweepName.A,
                page_index=0,
                ids=("136391282",),
                keys=("2026-08-22T07:17:45.873000+00:00",),
            ),
            _page(
                sweep=SweepName.A,
                page_index=1,
                ids=("136391282",),
                keys=("2026-08-22T07:18:00+00:00",),
            ),
        ),
    )

    with pytest.raises(ValueError, match="conflicting publication evidence"):
        validate_manual_state_history_v3(state=forged, schedule=_schedule())


def test_v3_cross_sweep_comparison_uses_canonical_identity_map() -> None:
    key_101 = "2026-08-24T08:01:00+00:00"
    key_102 = "2026-08-24T08:02:00+00:00"
    sweep_a = (
        _page(sweep=SweepName.A, page_index=0, ids=("101",), keys=(key_101,)),
        _page(
            sweep=SweepName.A,
            page_index=1,
            ids=("101", "102"),
            keys=(key_101, key_102),
        ),
        _page(sweep=SweepName.A, page_index=2, ids=()),
    )
    sweep_b = (
        _page(
            sweep=SweepName.B,
            page_index=0,
            ids=("102", "101"),
            keys=(key_102, key_101),
        ),
        _page(sweep=SweepName.B, page_index=1, ids=()),
    )

    assert compare_partition_sweeps_v3(sweep_a, sweep_b) is None


def test_v3_migrates_only_clean_replay_valid_v2_state() -> None:
    v2 = replace(
        _state_v2(),
        pages=(
            _page(sweep=SweepName.A, page_index=0, ids=("101",)),
            _page(sweep=SweepName.A, page_index=1, ids=()),
        ),
    )
    migrated = migrate_manual_capture_state_v2_to_v3(state=v2, schedule=_schedule())

    assert migrated.remediation_revision == MANUAL_REMEDIATION_REVISION_V3
    assert migrated.capture_policy_version == MANUAL_CAPTURE_POLICY_VERSION_V3
    assert migrated.pages == v2.pages
    validate_manual_state_history_v3(state=migrated, schedule=_schedule())

    poisoned = replace(v2, poison_reason="NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE")
    with pytest.raises(ValueError, match="poisoned"):
        migrate_manual_capture_state_v2_to_v3(state=poisoned, schedule=_schedule())


def test_v3_still_requires_sweep_a_terminal_empty_before_b() -> None:
    state = record_manual_page_v3(
        state=_state_v3(),
        page=_page(sweep=SweepName.A, page_index=0, ids=("101",)),
        max_page=9,
    )

    with pytest.raises(ValueError, match="sweep B"):
        record_manual_page_v3(
            state=state,
            page=_page(sweep=SweepName.B, page_index=0, ids=("101",)),
            max_page=9,
        )
