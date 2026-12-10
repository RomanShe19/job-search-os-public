from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from hh_retrieval import process_cli
from hh_retrieval.browser_exact_transport import BrowserNativeExactFetcher
from hh_retrieval.pipeline_refresh import PipelineRefreshError
from hh_retrieval.process_pipeline_context import PipelineProcessMode
from hh_retrieval.process_service import ProcessResult, ProcessServiceError


@pytest.fixture(autouse=True)
def _stub_pipeline_context(monkeypatch) -> None:
    monkeypatch.setattr(process_cli, "_preflight_pipeline", lambda args, *, now: None)
    monkeypatch.setattr(
        process_cli,
        "inspect_pipeline_process_context",
        lambda **kwargs: SimpleNamespace(mode=PipelineProcessMode.FRESH_ONLINE_REQUIRED),
    )
    # Unit tests must never touch the caller's real %LOCALAPPDATA% HH runtime.
    # Failure-receipt refresh is covered through an explicit stubbed invocation below.
    monkeypatch.setattr(process_cli, "_refresh_failure_receipts", lambda args: None)


def _result(**overrides) -> ProcessResult:
    payload = {
        "state": "COMPLETE",
        "reason_code": "NONE",
        "retrieval_state": None,
        "retrieval_operation_id": None,
        "retrieval_new": 0,
        "retrieval_changed": 0,
        "cohorts": 1,
        "chunks": 2,
        "semantic_reviewed": 21,
        "semantic_pending": 0,
        "verification_resolved": 2,
        "verification_pending": 0,
        "history_duplicates": 0,
        "network_blocker": None,
    }
    payload.update(overrides)
    return ProcessResult(**payload)


def test_process_cli_json_success_is_machine_clean(monkeypatch, capsys) -> None:
    def run_process(**kwargs):
        assert isinstance(kwargs["fetcher"], BrowserNativeExactFetcher)
        return _result()

    monkeypatch.setattr(process_cli, "process", run_process)

    assert process_cli.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["state"] == "COMPLETE"
    assert payload["semantic_reviewed"] == 21
    assert payload["semantic_pending"] == 0
    assert payload["verification_pending"] == 0


def test_process_cli_preflights_before_fetcher_and_process_without_pinning_live_clock(monkeypatch) -> None:
    events: list[str] = []
    captured: dict[str, object] = {}

    def preflight(args, *, now) -> None:
        del args
        captured["now"] = now
        events.append("pipeline")

    def fetcher():
        events.append("fetcher")
        return object()

    def run_process(**kwargs):
        events.append("process")
        assert kwargs["now"] is None
        return _result()

    monkeypatch.setattr(process_cli, "_preflight_pipeline", preflight)
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", fetcher)
    monkeypatch.setattr(process_cli, "process", run_process)

    assert process_cli.main(["--json"]) == 0
    assert events == ["pipeline", "fetcher", "process"]
    assert isinstance(captured["now"], datetime)
    assert captured["now"].tzinfo is not None


def test_process_cli_verification_only_replay_skips_fresh_pipeline_preflight(
    monkeypatch,
) -> None:
    events: list[str] = []

    monkeypatch.setattr(
        process_cli,
        "inspect_pipeline_process_context",
        lambda **kwargs: SimpleNamespace(mode=PipelineProcessMode.QUALIFICATION_BOUND_REPLAY),
    )

    def forbidden_preflight(args, *, now) -> None:
        del args, now
        raise AssertionError("verification-only replay must not require current Pipeline freshness")

    def replay_context():
        events.append("replay-enter")
        return nullcontext()

    monkeypatch.setattr(process_cli, "_preflight_pipeline", forbidden_preflight)
    monkeypatch.setattr(process_cli, "qualification_bound_pipeline_replay", replay_context)
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", lambda: object())
    monkeypatch.setattr(process_cli, "process", lambda **kwargs: _result())

    assert process_cli.main(["--json"]) == 0
    assert events == ["replay-enter"]


def test_process_cli_non_pipeline_stop_is_not_masked_by_freshness(monkeypatch) -> None:
    monkeypatch.setattr(
        process_cli,
        "inspect_pipeline_process_context",
        lambda **kwargs: SimpleNamespace(mode=PipelineProcessMode.NO_PIPELINE_REQUIRED),
    )

    def forbidden_preflight(args, *, now) -> None:
        del args, now
        raise AssertionError("known lifecycle stop must not be masked by Pipeline freshness")

    monkeypatch.setattr(process_cli, "_preflight_pipeline", forbidden_preflight)
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", lambda: object())
    monkeypatch.setattr(
        process_cli,
        "process",
        lambda **kwargs: _result(state="STOPPED_SAFE", reason_code="ACTIVE_EPOCH_DRIFT"),
    )

    assert process_cli.main(["--json"]) == 2


def test_process_cli_stale_pipeline_stops_before_live_fetcher(monkeypatch, capsys) -> None:
    def fail_preflight(args, *, now) -> None:
        del args, now
        raise PipelineRefreshError("private/local/pipeline/export/path")

    def forbidden_fetcher():
        raise AssertionError("live fetcher must not be constructed after failed Pipeline preflight")

    monkeypatch.setattr(process_cli, "_preflight_pipeline", fail_preflight)
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", forbidden_fetcher)

    assert process_cli.main(["--json"]) == 2
    output = capsys.readouterr().out
    assert json.loads(output) == {
        "reason_code": "PIPELINE_REFRESH_REQUIRED",
        "state": "STOPPED_SAFE",
    }
    assert "private/local" not in output


def test_process_cli_human_blocker_summary_uses_two_progress_counters(monkeypatch, capsys) -> None:
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", lambda: object())
    monkeypatch.setattr(
        process_cli,
        "process",
        lambda **kwargs: _result(
            state="STOPPED_SAFE",
            reason_code="SESSION_CHALLENGED",
            semantic_reviewed=41,
            semantic_pending=0,
            verification_resolved=0,
            verification_pending=3,
            network_blocker="SESSION_CHALLENGED",
        ),
    )

    assert process_cli.main([]) == 2
    output = capsys.readouterr().out

    assert "Разобрано в этом запуске: 41" in output
    assert "Осталось разобрать: 0" in output
    assert "Ждут точной проверки: 3" in output
    assert "SESSION_CHALLENGED" in output
    assert "qualification_id" not in output
    assert "CandidateBatch" not in output


def test_process_cli_failure_suppresses_internal_exception_text(monkeypatch, capsys) -> None:
    refresh_calls: list[object] = []
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", lambda: object())
    monkeypatch.setattr(
        process_cli,
        "_refresh_failure_receipts",
        lambda args: refresh_calls.append(args),
    )

    def fail(**kwargs):
        del kwargs
        raise ProcessServiceError("private/local/master-fact/path")

    monkeypatch.setattr(process_cli, "process", fail)

    assert process_cli.main(["--json"]) == 2
    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload == {
        "reason_code": "PROCESS_FAILED_CLOSED",
        "state": "STOPPED_SAFE",
    }
    assert len(refresh_calls) == 1
    assert "private/local" not in output


def test_root_powershell_routes_process_without_embedding_orchestration_policy() -> None:
    script = Path(__file__).resolve().parents[3] / "hh.ps1"
    text = script.read_text(encoding="utf-8")

    assert 'delegateArgs[0] -eq "process"' in text
    assert 'hh_retrieval.process_cli' in text
    assert 'delegateArgs[0] -eq "pipeline-sync"' in text
    assert 'hh_retrieval.pipeline_connector_sync' in text
    for forbidden in (
        "ACTIONABLE",
        "HOLD_VERIFY",
        "SKIP_SCOPE",
        "semantic_pending",
        "verification_pending",
        "full_jd",
    ):
        assert forbidden not in text
