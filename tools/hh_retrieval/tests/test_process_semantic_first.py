from __future__ import annotations

import json
from pathlib import Path

from hh_retrieval.process_service import process

from tests.qualification_helpers import NOW
from tests.test_process_service import (
    _AcceptedHoldEvaluator,
    _BlockFirstFetcher,
    _ClosedFetcher,
    _RoutineSpy,
    _zero_delta_result,
)
from tests.test_qualification_process import _setup_structured


class _EventEvaluator(_AcceptedHoldEvaluator):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self._events = events

    def evaluate(self, *, candidates, policy, profile):
        self._events.append("semantic")
        return super().evaluate(candidates=candidates, policy=policy, profile=profile)


class _EventFetcher(_ClosedFetcher):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self._events = events

    def fetch(self, request):
        self._events.append("verify")
        return super().fetch(request)


def _set_workers_six(config: Path) -> None:
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["semantic_workers"] = 6
    config.write_text(json.dumps(payload), encoding="utf-8")


def test_existing_backlog_completes_all_semantic_work_before_any_exact_verification(
    tmp_path: Path,
) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 121)
    _set_workers_six(config)
    events: list[str] = []
    evaluator = _EventEvaluator(events)
    fetcher = _EventFetcher(events)
    routine = _RoutineSpy(_zero_delta_result())

    result = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=fetcher,
        sleeper=lambda _: None,
        routine_runner=routine,
    )

    assert result.state == "COMPLETE"
    assert result.semantic_pending == 0
    assert result.verification_pending == 0
    assert routine.calls == 0
    assert "verify" in events
    first_verify = events.index("verify")
    assert all(event == "semantic" for event in events[:first_verify])
    assert "semantic" not in events[first_verify:]


def test_verification_only_recovery_progresses_without_restarting_semantic(
    tmp_path: Path,
) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 41)
    _set_workers_six(config)
    evaluator = _AcceptedHoldEvaluator()

    blocked = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_BlockFirstFetcher(),
        sleeper=lambda _: None,
        routine_runner=_RoutineSpy(_zero_delta_result()),
    )
    assert blocked.state == "STOPPED_SAFE"
    assert blocked.semantic_pending == 0
    assert blocked.verification_pending > 0
    semantic_calls_after_block = list(evaluator.calls)

    resumed = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=_RoutineSpy(_zero_delta_result()),
    )

    assert resumed.state == "COMPLETE"
    assert resumed.semantic_pending == 0
    assert resumed.verification_pending == 0
    assert evaluator.calls == semantic_calls_after_block
