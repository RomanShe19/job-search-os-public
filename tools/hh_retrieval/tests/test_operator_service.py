from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import hh_retrieval.operator_service as service
from hh_retrieval.contracts import PageCompletion, ParsedSearchPage, RawVacancyCard, SearchRequest
from hh_retrieval.operational_runtime import CanonicalPartition, operational_contract_ref
from hh_retrieval.operator_models import OperationState, ReasonCode
from hh_retrieval.operator_state import (
    epoch_store_path,
    read_active,
    read_candidate_batch_bytes,
    read_operation,
    validate_runtime_root,
)
from hh_retrieval.phase5 import SQLiteRetrievalStore, compute_query_fingerprint
from hh_retrieval.phase18 import PHASE18_SORTING, apply_incremental_window

BASE_URL = (
    "https://hh.ru/search/vacancy?text=project&area=1&"
    "order_by=publication_time&search_period=30&items_on_page=50"
)
PARTITIONS = (CanonicalPartition("q-a", "moscow", BASE_URL, 0),)
CONTRACT_REF = operational_contract_ref(PARTITIONS)
T0 = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)


def card(
    vacancy_id: str,
    *,
    observed_at: datetime,
    title: str = "Project Manager",
) -> RawVacancyCard:
    return RawVacancyCard(
        vacancy_id=vacancy_id,
        title=title,
        company_name="Example",
        area="Москва",
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        retrieved_at=observed_at,
        source_query_ids=("q-a",),
        transport="transport_a",
        company_id="77",
        work_format="REMOTE",
        salary=None,
        published_at=T0 - timedelta(hours=2),
        updated_at=None,
    )


def install_contract(monkeypatch, clock: dict[str, datetime]) -> None:
    monkeypatch.setattr(service, "_current_contract", lambda: (PARTITIONS, CONTRACT_REF))
    monkeypatch.setattr(service, "_now", lambda: clock["now"])


def install_retrieval_sequence(monkeypatch, datasets: list[tuple[RawVacancyCard, ...]]):
    calls: list[str] = []
    pending = list(datasets)

    def fake_run_retrieval(
        retrieval: SQLiteRetrievalStore,
        partitions,
        *,
        run_id: str,
        scope_revision: str,
        window,
    ) -> None:
        calls.append(run_id)
        if not pending:
            raise AssertionError("Unexpected network retrieval call")
        cards = pending.pop(0)
        partition = partitions[0]
        effective_url = apply_incremental_window(partition.base_url, window)
        fingerprint = compute_query_fingerprint(
            scope_revision=scope_revision,
            query_id=partition.query_id,
            partition_id=partition.partition_id,
            base_url=effective_url,
            sorting=PHASE18_SORTING,
            max_page=partition.max_page,
        )
        retrieval.register_snapshot(
            run_id=run_id,
            query_id=partition.query_id,
            partition_id=partition.partition_id,
            scope_revision=scope_revision,
            query_fingerprint=fingerprint,
            created_at=window.started_at,
        )
        page = ParsedSearchPage(
            request=SearchRequest(
                query_id=partition.query_id,
                partition_id=partition.partition_id,
                url=effective_url,
                page_index=0,
            ),
            cards=cards,
            completion=PageCompletion.OK,
            failure=None,
        )
        retrieval.commit_page(
            run_id=run_id,
            scope_revision=scope_revision,
            query_fingerprint=fingerprint,
            page=page,
            committed_at=window.started_at,
        )

    monkeypatch.setattr(service, "run_retrieval", fake_run_retrieval)
    return calls


def establish_baseline(
    monkeypatch,
    tmp_path: Path,
    clock: dict[str, datetime],
    baseline_cards: tuple[RawVacancyCard, ...],
):
    install_contract(monkeypatch, clock)
    calls = install_retrieval_sequence(monkeypatch, [baseline_cards])
    result = service.recover(tmp_path)
    assert result.state is OperationState.BASELINE_ESTABLISHED
    assert result.candidate_batch_ref is None
    assert len(calls) == 1
    return result


def test_bootstrap_requires_explicit_recovery_without_network(monkeypatch, tmp_path: Path) -> None:
    clock = {"now": T0}
    install_contract(monkeypatch, clock)
    monkeypatch.setattr(
        service,
        "run_retrieval",
        lambda *_args, **_kwargs: pytest.fail("Network must not run before explicit recovery"),
    )

    plan = service.plan(tmp_path)
    result = service.run(tmp_path)

    assert plan.state is OperationState.BOOTSTRAP_REQUIRED
    assert plan.reason_code is ReasonCode.NO_ACTIVE_EPOCH
    assert result.state is OperationState.BOOTSTRAP_REQUIRED
    assert read_active(validate_runtime_root(tmp_path)) is None


def test_recovery_establishes_baseline_without_all_new_candidate_wave(
    monkeypatch,
    tmp_path: Path,
) -> None:
    clock = {"now": T0}
    result = establish_baseline(
        monkeypatch,
        tmp_path,
        clock,
        (card("101", observed_at=T0), card("102", observed_at=T0)),
    )
    root = validate_runtime_root(tmp_path)
    operation = read_operation(root, result.operation_id or "")

    assert result.counts == {"baseline_unique": 2}
    assert operation["state"] == "COMPLETE"
    assert "candidate_batch_ref" not in operation
    assert not (root / "operations" / str(result.operation_id) / "candidate_batch.jsonl").exists()
    assert read_active(root) == {
        "schema_version": 1,
        "epoch_id": result.active_epoch_id,
        "operational_contract_ref": CONTRACT_REF,
    }


def test_routine_emits_exact_phase18_new_changed_set_using_phase14(
    monkeypatch,
    tmp_path: Path,
) -> None:
    clock = {"now": T0}
    establish_baseline(
        monkeypatch,
        tmp_path,
        clock,
        (card("101", observed_at=T0), card("102", observed_at=T0)),
    )
    clock["now"] = T0 + timedelta(days=1)
    calls = install_retrieval_sequence(
        monkeypatch,
        [
            (
                card("101", observed_at=clock["now"]),
                card("102", observed_at=clock["now"], title="Senior Project Manager"),
                card("103", observed_at=clock["now"]),
            )
        ],
    )

    result = service.run(tmp_path)
    root = validate_runtime_root(tmp_path)
    raw = read_candidate_batch_bytes(root, result.operation_id or "")
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines()]

    assert len(calls) == 1
    assert result.state is OperationState.RESULTS_READY
    assert result.counts == {"new": 1, "changed": 1, "unchanged": 1, "ready": 2}
    assert [row["candidate"]["vacancy_id"] for row in rows] == ["102", "103"]
    assert [row["disposition"] for row in rows] == ["CHANGED", "NEW"]
    assert all(row["retrieval_run_id"] == result.retrieval_run_id for row in rows)
    assert all(row["operation_id"] == result.operation_id for row in rows)
    assert all(row["operational_contract_ref"] == CONTRACT_REF for row in rows)
    assert rows[0]["previous_fingerprint"] is not None
    assert rows[1]["previous_fingerprint"] is None
    assert all(row["candidate"]["full_jd"] is None for row in rows)
    assert all(row["candidate"]["full_jd_source_kind"] is None for row in rows)


@pytest.mark.parametrize(
    ("baseline_ids", "routine_titles", "expected"),
    [
        (("101",), {"101": "Project Manager", "102": "Project Manager"}, (1, 0, 1)),
        (("101",), {"101": "Senior Project Manager"}, (0, 1, 1)),
        (("101",), {"101": "Project Manager"}, (0, 0, 0)),
    ],
)
def test_routine_new_changed_and_zero_delta_cases(
    monkeypatch,
    tmp_path: Path,
    baseline_ids,
    routine_titles,
    expected,
) -> None:
    clock = {"now": T0}
    establish_baseline(
        monkeypatch,
        tmp_path,
        clock,
        tuple(card(vacancy_id, observed_at=T0) for vacancy_id in baseline_ids),
    )
    clock["now"] = T0 + timedelta(days=1)
    install_retrieval_sequence(
        monkeypatch,
        [
            tuple(
                card(vacancy_id, observed_at=clock["now"], title=title)
                for vacancy_id, title in routine_titles.items()
            )
        ],
    )

    result = service.run(tmp_path)

    assert (
        result.counts.get("new"),
        result.counts.get("changed"),
        result.counts.get("ready"),
    ) == expected
    assert result.state is (
        OperationState.RESULTS_READY if expected[2] else OperationState.NO_CHANGES
    )


def test_completed_phase18_crash_window_resumes_same_run_without_second_network(
    monkeypatch,
    tmp_path: Path,
) -> None:
    clock = {"now": T0}
    establish_baseline(monkeypatch, tmp_path, clock, (card("101", observed_at=T0),))
    clock["now"] = T0 + timedelta(days=1)
    network_calls = install_retrieval_sequence(
        monkeypatch,
        [(card("101", observed_at=clock["now"]), card("102", observed_at=clock["now"]))],
    )
    original_write = service.write_operation
    failed = {"done": False}

    def fail_completion_once(root, operation_id, payload):
        if (
            payload.get("mode") == "ROUTINE"
            and payload.get("state") == "COMPLETE"
            and not failed["done"]
        ):
            failed["done"] = True
            raise OSError("injected post-batch failure")
        return original_write(root, operation_id, payload)

    monkeypatch.setattr(service, "write_operation", fail_completion_once)
    with pytest.raises(OSError, match="injected"):
        service.run(tmp_path)
    root = validate_runtime_root(tmp_path)
    incomplete = [
        child.name for child in (root / "operations").iterdir() if child.name.startswith("op-hh-inc-")
    ]
    assert len(incomplete) == 1
    operation_id = incomplete[0]
    before = read_candidate_batch_bytes(root, operation_id)
    run_id = operation_id.removeprefix("op-")

    result = service.run(tmp_path)
    after = read_candidate_batch_bytes(root, operation_id)

    assert result.retrieval_run_id == run_id
    assert result.operation_id == operation_id
    assert before == after
    assert len(network_calls) == 1
    assert read_operation(root, operation_id)["state"] == "COMPLETE"


def test_running_interruption_resumes_same_run_id(monkeypatch, tmp_path: Path) -> None:
    clock = {"now": T0}
    establish_baseline(monkeypatch, tmp_path, clock, (card("101", observed_at=T0),))
    clock["now"] = T0 + timedelta(days=1)
    seen: list[str] = []
    successful = install_retrieval_sequence(
        monkeypatch,
        [(card("101", observed_at=clock["now"]), card("102", observed_at=clock["now"]))],
    )
    success_impl = service.run_retrieval
    first = {"value": True}

    def interrupt_once(*args, run_id: str, **kwargs):
        seen.append(run_id)
        if first["value"]:
            first["value"] = False
            raise OSError("injected interruption before completion")
        return success_impl(*args, run_id=run_id, **kwargs)

    monkeypatch.setattr(service, "run_retrieval", interrupt_once)
    with pytest.raises(OSError, match="injected"):
        service.run(tmp_path)
    result = service.run(tmp_path)

    assert len(seen) == 2
    assert seen[0] == seen[1] == result.retrieval_run_id
    assert len(successful) == 1


def test_contract_drift_requires_recovery_before_network(monkeypatch, tmp_path: Path) -> None:
    clock = {"now": T0}
    baseline = establish_baseline(monkeypatch, tmp_path, clock, (card("101", observed_at=T0),))
    changed_partitions = (
        CanonicalPartition("q-a", "moscow", BASE_URL.replace("area=1", "area=2"), 0),
    )
    changed_ref = operational_contract_ref(changed_partitions)
    monkeypatch.setattr(service, "_current_contract", lambda: (changed_partitions, changed_ref))
    monkeypatch.setattr(
        service,
        "run_retrieval",
        lambda *_args, **_kwargs: pytest.fail("Contract drift must fail before network"),
    )

    result = service.run(tmp_path)

    assert result.state is OperationState.RECOVERY_REQUIRED
    assert result.reason_code is ReasonCode.CONTRACT_DRIFT
    assert result.active_epoch_id == baseline.active_epoch_id


def test_exact_30_day_boundary_is_allowed_then_31_requires_recovery(
    monkeypatch,
    tmp_path: Path,
) -> None:
    clock = {"now": T0}
    establish_baseline(monkeypatch, tmp_path, clock, (card("101", observed_at=T0),))

    clock["now"] = T0 + timedelta(days=28)
    assert service.plan(tmp_path).lookback_days == 30
    assert service.plan(tmp_path).state is OperationState.READY

    clock["now"] = T0 + timedelta(days=29)
    late = service.plan(tmp_path)
    assert late.lookback_days == 31
    assert late.state is OperationState.RECOVERY_REQUIRED
    assert late.reason_code is ReasonCode.LOOKBACK_EXCEEDED


def test_corrupt_active_manifest_and_missing_epoch_fail_closed(monkeypatch, tmp_path: Path) -> None:
    clock = {"now": T0}
    install_contract(monkeypatch, clock)
    root = validate_runtime_root(tmp_path)
    (root / "active.json").write_text("not-json", encoding="utf-8")
    assert service.plan(tmp_path).state is OperationState.STOPPED_SAFE

    (root / "active.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "epoch_id": "missing-epoch",
                "operational_contract_ref": CONTRACT_REF,
            }
        ),
        encoding="utf-8",
    )
    missing = service.plan(tmp_path)
    assert missing.state is OperationState.STOPPED_SAFE
    assert missing.reason_code is ReasonCode.LOCAL_STATE_INVALID


def test_multiple_recoverable_runs_are_state_anomaly(monkeypatch, tmp_path: Path) -> None:
    clock = {"now": T0}
    baseline = establish_baseline(monkeypatch, tmp_path, clock, (card("101", observed_at=T0),))
    monkeypatch.setattr(
        service,
        "_recoverable_routine_runs",
        lambda *_args, **_kwargs: [("run-a", 3), ("run-b", 3)],
    )

    plan = service.plan(tmp_path)

    assert plan.state is OperationState.STOPPED_SAFE
    assert plan.reason_code is ReasonCode.LOCAL_STATE_INVALID
    assert plan.active_epoch_id == baseline.active_epoch_id


def test_recovery_failure_before_activation_preserves_previous_active(
    monkeypatch,
    tmp_path: Path,
) -> None:
    clock = {"now": T0}
    first = establish_baseline(monkeypatch, tmp_path, clock, (card("101", observed_at=T0),))
    root = validate_runtime_root(tmp_path)
    previous = read_active(root)
    clock["now"] = T0 + timedelta(days=1)

    def fail_retrieval(*_args, **_kwargs):
        raise OSError("injected recovery failure")

    monkeypatch.setattr(service, "run_retrieval", fail_retrieval)
    with pytest.raises(OSError, match="injected recovery"):
        service.recover(tmp_path)

    assert read_active(root) == previous
    assert read_active(root)["epoch_id"] == first.active_epoch_id


def test_candidate_set_mismatch_fails_closed_before_artifact(monkeypatch, tmp_path: Path) -> None:
    clock = {"now": T0}
    establish_baseline(monkeypatch, tmp_path, clock, (card("101", observed_at=T0),))
    clock["now"] = T0 + timedelta(days=1)
    install_retrieval_sequence(
        monkeypatch,
        [(card("101", observed_at=clock["now"]), card("102", observed_at=clock["now"]))],
    )
    monkeypatch.setattr(service, "build_handoff_candidates", lambda **_kwargs: ())

    with pytest.raises(service.OperatorServiceError) as exc_info:
        service.run(tmp_path)

    assert exc_info.value.reason_code is ReasonCode.CANDIDATE_SET_MISMATCH
    root = validate_runtime_root(tmp_path)
    routine_ops = [child for child in (root / "operations").iterdir() if "op-hh-inc-" in child.name]
    assert len(routine_ops) == 1
    assert not (routine_ops[0] / "candidate_batch.jsonl").exists()


def test_missing_active_epoch_store_is_fail_closed(monkeypatch, tmp_path: Path) -> None:
    import gc

    clock = {"now": T0}
    result = establish_baseline(monkeypatch, tmp_path, clock, (card("101", observed_at=T0),))
    root = validate_runtime_root(tmp_path)
    store = epoch_store_path(root, result.active_epoch_id or "")
    # SQLite context managers finish transactions; collect fixture handles before
    # simulating an externally missing file on Windows, which denies open-file unlink.
    gc.collect()
    store.unlink()

    plan = service.plan(tmp_path)

    assert plan.state is OperationState.STOPPED_SAFE
    assert plan.reason_code is ReasonCode.ACTIVE_EPOCH_MISSING
