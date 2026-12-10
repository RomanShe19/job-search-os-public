from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from hh_retrieval.contracts import PageCompletion, ParsedSearchPage, SearchRequest
from hh_retrieval.phase18 import (
    IncrementalPartitionExpectation,
    IncrementalRunState,
    Phase18IncrementalStore,
    Phase18InputError,
    Phase18IntegrityError,
    apply_incremental_window,
)
from hh_retrieval.phase5 import SQLiteRetrievalStore, compute_query_fingerprint
from hh_retrieval.operational_runtime import CanonicalPartition
from hh_retrieval.phase18 import PHASE18_SORTING

T0 = datetime(2026, 9, 1, tzinfo=UTC)
PARTITIONS = (IncrementalPartitionExpectation("q", "p", 0),)


def _store(tmp_path):
    return Phase18IncrementalStore(SQLiteRetrievalStore(tmp_path / "retrieval.sqlite"))


def _complete_phase5(store, run_id: str, at: datetime) -> None:
    retrieval = store.retrieval_store
    url = "https://hh.ru/search/vacancy?order_by=publication_time&search_period=30"
    fingerprint = compute_query_fingerprint(
        scope_revision="scope", query_id="q", partition_id="p", base_url=url,
        sorting=PHASE18_SORTING, max_page=0,
    )
    retrieval.register_snapshot(
        run_id=run_id, query_id="q", partition_id="p", scope_revision="scope",
        query_fingerprint=fingerprint, created_at=at,
    )
    page = ParsedSearchPage(
        request=SearchRequest(query_id="q", partition_id="p", url=url, page_index=0),
        cards=(), completion=PageCompletion.OK, failure=None,
    )
    retrieval.commit_page(
        run_id=run_id, scope_revision="scope", query_fingerprint=fingerprint,
        page=page, committed_at=at,
    )


def test_default_preserves_routine_window_and_explicit30_clamps_within_eligibility(tmp_path):
    default = _store(tmp_path / "default")
    first = default.begin_run(run_id="base-default", scope_revision="scope", started_at=T0)
    _complete_phase5(default, first.run_id, T0)
    default.finalize_run(run_id=first.run_id, expected_partitions=PARTITIONS, completed_at=T0)
    ordinary = default.begin_run(
        run_id="routine-default", scope_revision="scope", started_at=T0 + timedelta(days=23)
    )
    assert ordinary.lookback_days == 25

    explicit = _store(tmp_path / "explicit")
    first = explicit.begin_run(run_id="base-explicit", scope_revision="scope", started_at=T0)
    _complete_phase5(explicit, first.run_id, T0)
    explicit.finalize_run(run_id=first.run_id, expected_partitions=PARTITIONS, completed_at=T0)
    window = explicit.begin_run(
        run_id="routine-explicit",
        scope_revision="scope",
        started_at=T0 + timedelta(days=23),
        source_specific_search_period_days=30,
    )
    assert window.lookback_days == 30
    assert "search_period=30" in apply_incremental_window(
        "https://hh.ru/search/vacancy?order_by=publication_time&search_period=25", window
    )
    partition = CanonicalPartition(
        "q", "p", "https://hh.ru/search/vacancy?order_by=publication_time&search_period=25", 9
    )
    effective_url = apply_incremental_window(partition.base_url, window)
    assert compute_query_fingerprint(
        scope_revision="scope", query_id="q", partition_id="p", base_url=effective_url,
        sorting="publication_time", max_page=9,
    )


def test_optin_rejects_other_values_and_saved_window_drift(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(Phase18InputError):
        store.begin_run(
            run_id="bad", scope_revision="scope", started_at=T0,
            source_specific_search_period_days=29,
        )
    base = store.begin_run(run_id="pending", scope_revision="scope", started_at=T0)
    assert base.lookback_days == 30
    _complete_phase5(store, base.run_id, T0)
    store.finalize_run(run_id=base.run_id, expected_partitions=PARTITIONS, completed_at=T0)
    window = store.begin_run(
        run_id="pending-inc", scope_revision="scope", started_at=T0 + timedelta(days=1)
    )
    with pytest.raises(Phase18IntegrityError):
        store.begin_run(
            run_id="pending-inc", scope_revision="scope", started_at=T0 + timedelta(days=1),
            source_specific_search_period_days=30,
        )
    assert window.lookback_days == 3
    assert store.load_window("pending-inc").lookback_days == 3


def test_optin_does_not_bypass_recovery_boundary(tmp_path):
    store = _store(tmp_path)
    base = store.begin_run(run_id="base", scope_revision="scope", started_at=T0)
    _complete_phase5(store, base.run_id, T0)
    store.finalize_run(run_id=base.run_id, expected_partitions=PARTITIONS, completed_at=T0)
    late = store.begin_run(
        run_id="late", scope_revision="scope", started_at=T0 + timedelta(days=29),
        source_specific_search_period_days=30,
    )
    assert late.state is IncrementalRunState.FULL_RECOVERY_REQUIRED
    assert late.lookback_days == 30
