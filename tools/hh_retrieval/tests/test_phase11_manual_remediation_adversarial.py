from __future__ import annotations

from dataclasses import replace

import pytest

from hh_retrieval.phase11_manual_remediation import (
    ManualPageEvidence,
    SweepName,
    new_manual_capture_state,
    validate_manual_state_history,
    validate_source_url,
)
from hh_retrieval.phase11_remediation import CandidatePartition


def _state():
    return new_manual_capture_state(
        candidate_manifest_fingerprint="sha256:" + "a" * 64,
        sample_digest="sha256:" + "b" * 64,
        relevant_miss_digest="sha256:" + "c" * 64,
    )


def _page(
    *,
    sweep: SweepName,
    page_index: int,
    ids: tuple[str, ...],
    lane: str = "project-manager",
    geography: str = "russia_remote",
) -> ManualPageEvidence:
    return ManualPageEvidence(
        lane_id=lane,
        geography_lane_id=geography,
        sweep=sweep,
        page_index=page_index,
        vacancy_ids=ids,
        publication_keys=tuple("2026-08-24T08:00:00+00:00" for _ in ids),
    )


def _schedule() -> tuple[CandidatePartition, ...]:
    return (
        CandidatePartition(
            lane_id="project-manager",
            geography_lane_id="russia_remote",
            query_id="p11r-project-manager",
            partition_id="russia_remote",
            base_url=(
                "https://hh.ru/search/vacancy?text=Project+Manager&area=113&"
                "work_format=REMOTE&search_period=30&items_on_page=50&"
                "order_by=publication_time&no_magic=true"
            ),
            max_page=9,
        ),
    )


def test_tampered_state_rejects_nonsequential_page_history() -> None:
    state = replace(
        _state(),
        pages=(
            _page(sweep=SweepName.A, page_index=0, ids=("101",)),
            _page(sweep=SweepName.A, page_index=2, ids=()),
        ),
    )
    with pytest.raises(ValueError, match="sequential"):
        validate_manual_state_history(state=state, schedule=_schedule())


def test_tampered_state_rejects_cross_page_duplicate() -> None:
    state = replace(
        _state(),
        pages=(
            _page(sweep=SweepName.A, page_index=0, ids=("101",)),
            _page(sweep=SweepName.A, page_index=1, ids=("101",)),
        ),
    )
    with pytest.raises(ValueError, match="duplicate"):
        validate_manual_state_history(state=state, schedule=_schedule())


def test_tampered_state_rejects_sweep_b_before_a_terminal_empty() -> None:
    state = replace(
        _state(),
        pages=(
            _page(sweep=SweepName.A, page_index=0, ids=("101",)),
            _page(sweep=SweepName.B, page_index=0, ids=("101",)),
        ),
    )
    with pytest.raises(ValueError, match="sweep B"):
        validate_manual_state_history(state=state, schedule=_schedule())


def test_tampered_state_rejects_unknown_partition() -> None:
    state = replace(
        _state(),
        pages=(
            _page(
                sweep=SweepName.A,
                page_index=0,
                ids=("101",),
                lane="not-scheduled",
            ),
        ),
    )
    with pytest.raises(ValueError, match="scheduled partition"):
        validate_manual_state_history(state=state, schedule=_schedule())


def test_tampered_complete_double_sweep_rejects_sequence_drift() -> None:
    state = replace(
        _state(),
        pages=(
            _page(sweep=SweepName.A, page_index=0, ids=("101", "102")),
            _page(sweep=SweepName.A, page_index=1, ids=()),
            _page(sweep=SweepName.B, page_index=0, ids=("102", "101")),
            _page(sweep=SweepName.B, page_index=1, ids=()),
        ),
    )
    with pytest.raises(ValueError, match="PAGE_SEQUENCE_DRIFT"):
        validate_manual_state_history(state=state, schedule=_schedule())


def test_no_empty_boundary_poison_preserves_valid_max_page_evidence() -> None:
    pages = tuple(
        _page(sweep=SweepName.A, page_index=index, ids=(str(1000 + index),))
        for index in range(10)
    )
    state = replace(
        _state(),
        pages=pages,
        poison_reason="NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE",
    )
    validate_manual_state_history(state=state, schedule=_schedule())


def test_unpoisoned_nonempty_max_page_is_rejected() -> None:
    pages = tuple(
        _page(sweep=SweepName.A, page_index=index, ids=(str(2000 + index),))
        for index in range(10)
    )
    state = replace(_state(), pages=pages)
    with pytest.raises(ValueError, match="non-empty max page"):
        validate_manual_state_history(state=state, schedule=_schedule())


@pytest.mark.parametrize(
    "actual",
    [
        "https://hh.ru.evil.example/search/vacancy?text=Project+Manager",
        "https://user@hh.ru/search/vacancy?text=Project+Manager",
        "https://hh.ru:444/search/vacancy?text=Project+Manager",
        "https://hh.ru/search/vacancy?text=Project+Manager#fragment",
    ],
)
def test_source_url_rejects_boundary_tricks(actual: str) -> None:
    expected = "https://hh.ru/search/vacancy?text=Project+Manager"
    with pytest.raises(ValueError, match="source URL"):
        validate_source_url(expected=expected, actual=actual)
