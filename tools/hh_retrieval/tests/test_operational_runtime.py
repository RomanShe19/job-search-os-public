from __future__ import annotations

import hh_retrieval.operational_runtime as runtime


def partitions() -> tuple[runtime.CanonicalPartition, ...]:
    return (
        runtime.CanonicalPartition(
            query_id="q-a",
            partition_id="moscow",
            base_url=(
                "https://hh.ru/search/vacancy?text=project&area=1&"
                "order_by=publication_time&search_period=30&items_on_page=50"
            ),
            max_page=3,
        ),
        runtime.CanonicalPartition(
            query_id="q-b",
            partition_id="remote",
            base_url=(
                "https://hh.ru/search/vacancy?text=project&schedule=remote&"
                "order_by=publication_time&search_period=30&items_on_page=50"
            ),
            max_page=3,
        ),
    )


def test_operational_contract_hash_is_deterministic() -> None:
    first = runtime.operational_contract_ref(partitions())
    second = runtime.operational_contract_ref(partitions())

    assert first == second
    assert first.startswith("sha256:")
    assert len(first) == len("sha256:") + 64


def test_operational_contract_ref_changes_on_base_url_drift() -> None:
    original = partitions()
    changed = (
        runtime.CanonicalPartition(
            original[0].query_id,
            original[0].partition_id,
            original[0].base_url.replace("area=1", "area=2"),
            original[0].max_page,
        ),
        original[1],
    )

    assert runtime.operational_contract_ref(changed) != runtime.operational_contract_ref(original)


def test_operational_contract_ref_changes_on_partition_or_order_drift() -> None:
    original = partitions()
    max_page_changed = (
        runtime.CanonicalPartition(
            original[0].query_id,
            original[0].partition_id,
            original[0].base_url,
            original[0].max_page + 1,
        ),
        original[1],
    )

    assert runtime.operational_contract_ref(max_page_changed) != runtime.operational_contract_ref(
        original
    )
    assert runtime.operational_contract_ref(tuple(reversed(original))) != runtime.operational_contract_ref(
        original
    )


def test_operational_contract_ref_changes_on_sorting_contract_drift(monkeypatch) -> None:
    original = runtime.operational_contract_ref(partitions())
    monkeypatch.setattr(runtime, "PHASE18_SORTING", "relevance")

    assert runtime.operational_contract_ref(partitions()) != original
