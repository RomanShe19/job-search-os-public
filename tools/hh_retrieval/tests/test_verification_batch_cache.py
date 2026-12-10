from __future__ import annotations

from pathlib import Path

from hh_retrieval import verification_qualification_binding as binding


def test_candidate_batch_cache_is_bounded_and_nested_scopes_reuse_validation(
    monkeypatch,
    tmp_path: Path,
) -> None:
    operator_root = tmp_path / "operator"
    operation_id = "op-cache-test"
    sentinel = object()
    calls: list[tuple[str | Path | None, str]] = []

    def fake_load(root, operation):
        calls.append((root, operation))
        return sentinel

    monkeypatch.setattr(binding, "load_candidate_batch_by_operation", fake_load)

    with binding.qualification_batch_cache():
        assert binding.load_cached_candidate_batch(operator_root, operation_id) is sentinel
        with binding.qualification_batch_cache():
            assert binding.load_cached_candidate_batch(operator_root, operation_id) is sentinel
        assert binding.load_cached_candidate_batch(operator_root, operation_id) is sentinel

    assert calls == [(operator_root, operation_id)]

    assert binding.load_cached_candidate_batch(operator_root, operation_id) is sentinel
    assert calls == [
        (operator_root, operation_id),
        (operator_root, operation_id),
    ]


def test_candidate_batch_cache_keeps_operations_distinct(monkeypatch, tmp_path: Path) -> None:
    operator_root = tmp_path / "operator"
    calls: list[str] = []

    def fake_load(_root, operation):
        calls.append(operation)
        return object()

    monkeypatch.setattr(binding, "load_candidate_batch_by_operation", fake_load)

    with binding.qualification_batch_cache():
        first = binding.load_cached_candidate_batch(operator_root, "op-1")
        second = binding.load_cached_candidate_batch(operator_root, "op-2")
        assert binding.load_cached_candidate_batch(operator_root, "op-1") is first
        assert binding.load_cached_candidate_batch(operator_root, "op-2") is second

    assert calls == ["op-1", "op-2"]
