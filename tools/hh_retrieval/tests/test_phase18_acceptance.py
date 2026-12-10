from __future__ import annotations

from datetime import UTC, datetime

from hh_retrieval.phase18_acceptance import (
    _safe_phase19,
    expected_partitions,
    load_canonical_partitions,
)
from hh_retrieval.phase19 import Phase19Result, ReconciliationState


def test_canonical_g2_partitions_are_fixed_and_share_the_accepted_bound() -> None:
    partitions = load_canonical_partitions()

    assert len(partitions) == 36
    assert len({(item.query_id, item.partition_id) for item in partitions}) == 36
    assert {item.max_page for item in partitions} == {9}
    assert all("order_by=publication_time" in item.base_url for item in partitions)
    assert all("search_period=30" in item.base_url for item in partitions)

    expected = expected_partitions(partitions)
    assert [(item.query_id, item.partition_id, item.max_page) for item in expected] == [
        (item.query_id, item.partition_id, item.max_page) for item in partitions
    ]


def test_safe_phase19_projection_exposes_only_aggregate_reconciliation_data() -> None:
    now = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    result = Phase19Result(
        state=ReconciliationState.PASS,
        incremental_run_id="inc-001",
        full_reference_run_id="full-001",
        incremental_completed_at=now,
        full_reference_started_at=now,
        incremental_unique_id_count=10,
        full_reference_unique_id_count=11,
        overlap_id_count=10,
        missing_from_incremental_count=1,
        outside_window_count=1,
        known_expected_limitation_count=0,
        unexplained_material_miss_count=0,
        extra_incremental_count=0,
        newly_published_reference_count=3,
        newly_published_missing_count=0,
        missing_records=(),
        output_digest="sha256:" + "a" * 64,
    )

    safe = _safe_phase19(result)

    assert safe["state"] == "PHASE19_RECONCILIATION_PASS"
    assert safe["unexplained_material_miss_count"] == 0
    assert "missing_records" not in safe
    assert "exact_url" not in safe
    assert "title" not in safe
    assert "cookie" not in safe
