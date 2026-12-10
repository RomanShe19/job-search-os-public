from __future__ import annotations

from dataclasses import replace

import pytest

from hh_retrieval.phase11_manual_remediation import (
    MANUAL_CAPTURE_POLICY_VERSION,
    ManualCaptureState,
    ManualPageEvidence,
    SweepName,
    compare_partition_sweeps,
    new_manual_capture_state,
    record_manual_page,
    should_consume_raw_capture,
    validate_source_url,
)


def _page(*, sweep: SweepName, page_index: int, ids: tuple[str, ...]) -> ManualPageEvidence:
    return ManualPageEvidence(
        lane_id="project-manager",
        geography_lane_id="russia_remote",
        sweep=sweep,
        page_index=page_index,
        vacancy_ids=ids,
        publication_keys=tuple("2026-08-24T08:00:00+00:00" for _ in ids),
    )


def test_manual_policy_is_separate_versioned_contract() -> None:
    assert MANUAL_CAPTURE_POLICY_VERSION == "phase11-manual-browser-double-sweep-v1"


def test_validate_source_url_accepts_query_reordering_but_rejects_extra_semantics() -> None:
    expected = (
        "https://hh.ru/search/vacancy?text=Project+Manager&area=113&"
        "work_format=REMOTE&search_period=30&items_on_page=50&"
        "order_by=publication_time&no_magic=true&page=1"
    )
    reordered = (
        "https://hh.ru/search/vacancy?page=1&no_magic=true&order_by=publication_time&"
        "items_on_page=50&search_period=30&work_format=REMOTE&area=113&text=Project+Manager"
    )
    validate_source_url(expected=expected, actual=reordered)

    with pytest.raises(ValueError, match="source URL"):
        validate_source_url(expected=expected, actual=reordered + "&excluded_text=sales")


def test_record_manual_page_requires_sequential_pages_and_terminal_empty_boundary() -> None:
    state = new_manual_capture_state(
        candidate_manifest_fingerprint="sha256:" + "a" * 64,
        sample_digest="sha256:" + "b" * 64,
        relevant_miss_digest="sha256:" + "c" * 64,
    )
    first = _page(sweep=SweepName.A, page_index=0, ids=("101", "102"))
    state = record_manual_page(state=state, page=first, max_page=9)
    assert state.pages == (first,)

    with pytest.raises(ValueError, match="sequential"):
        record_manual_page(
            state=state,
            page=_page(sweep=SweepName.A, page_index=2, ids=()),
            max_page=9,
        )

    state = record_manual_page(
        state=state,
        page=_page(sweep=SweepName.A, page_index=1, ids=()),
        max_page=9,
    )
    with pytest.raises(ValueError, match="terminal empty"):
        record_manual_page(
            state=state,
            page=_page(sweep=SweepName.A, page_index=2, ids=()),
            max_page=9,
        )


def test_record_manual_page_rejects_duplicates_and_missing_publication_key() -> None:
    state = new_manual_capture_state(
        candidate_manifest_fingerprint="sha256:" + "a" * 64,
        sample_digest="sha256:" + "b" * 64,
        relevant_miss_digest="sha256:" + "c" * 64,
    )
    duplicate = replace(
        _page(sweep=SweepName.A, page_index=0, ids=("101", "101")),
        publication_keys=("2026-08-24T08:00:00+00:00",) * 2,
    )
    with pytest.raises(ValueError, match="duplicate"):
        record_manual_page(state=state, page=duplicate, max_page=9)

    missing = replace(
        _page(sweep=SweepName.A, page_index=0, ids=("101",)),
        publication_keys=(None,),
    )
    with pytest.raises(ValueError, match="publication"):
        record_manual_page(state=state, page=missing, max_page=9)


def test_compare_partition_sweeps_requires_exact_page_id_and_publication_sequences() -> None:
    sweep_a = (
        _page(sweep=SweepName.A, page_index=0, ids=("101", "102")),
        _page(sweep=SweepName.A, page_index=1, ids=()),
    )
    sweep_b = tuple(replace(page, sweep=SweepName.B) for page in sweep_a)
    assert compare_partition_sweeps(sweep_a, sweep_b) is None

    reordered = (
        replace(sweep_b[0], vacancy_ids=("102", "101")),
        sweep_b[1],
    )
    assert compare_partition_sweeps(sweep_a, reordered) == "PAGE_SEQUENCE_DRIFT"


def test_poisoned_capture_never_consumes_raw_evidence() -> None:
    clean = new_manual_capture_state(
        candidate_manifest_fingerprint="sha256:" + "a" * 64,
        sample_digest="sha256:" + "b" * 64,
        relevant_miss_digest="sha256:" + "c" * 64,
    )
    poisoned = replace(clean, poison_reason="PAGE_SEQUENCE_DRIFT")

    assert should_consume_raw_capture(requested=False, state=clean) is False
    assert should_consume_raw_capture(requested=True, state=clean) is True
    assert should_consume_raw_capture(requested=True, state=poisoned) is False


def test_manual_state_does_not_claim_network_or_automatic_transport() -> None:
    state = ManualCaptureState(
        schema_version=1,
        remediation_revision="phase11-remediation-manual-v1",
        capture_policy_version=MANUAL_CAPTURE_POLICY_VERSION,
        candidate_manifest_fingerprint="sha256:" + "a" * 64,
        sample_digest="sha256:" + "b" * 64,
        relevant_miss_digest="sha256:" + "c" * 64,
        pages=(),
        poison_reason=None,
    )
    payload = state.as_dict()
    serialized = str(payload).lower()
    assert "cookie" not in serialized
    assert "authorization" not in serialized
    assert "session" not in serialized
