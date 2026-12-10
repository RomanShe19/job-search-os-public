from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

from hh_retrieval import process_cli
from hh_retrieval.process_pipeline_context import PipelineProcessMode
from hh_retrieval.process_service import ProcessResult


def _result() -> ProcessResult:
    return ProcessResult(
        state="COMPLETE",
        reason_code="NONE",
        retrieval_state=None,
        retrieval_operation_id=None,
        retrieval_new=0,
        retrieval_changed=0,
        cohorts=1,
        chunks=0,
        semantic_reviewed=0,
        semantic_pending=0,
        verification_resolved=0,
        verification_pending=0,
        history_duplicates=0,
        network_blocker=None,
    )


def test_process_cli_wires_canonical_status_reader(monkeypatch, capsys) -> None:
    captured: dict[str, object] = {}

    @contextmanager
    def fake_progress(**kwargs):
        captured.update(kwargs)
        reader = kwargs["status_reader"]
        assert callable(reader)
        assert reader() == "canonical snapshot"
        yield

    monkeypatch.setattr(
        process_cli,
        "inspect_pipeline_process_context",
        lambda **kwargs: SimpleNamespace(mode=PipelineProcessMode.FRESH_ONLINE_REQUIRED),
    )
    monkeypatch.setattr(process_cli, "_preflight_pipeline", lambda args, *, now: None)
    monkeypatch.setattr(process_cli, "activity_progress", fake_progress)
    monkeypatch.setattr(process_cli, "process_progress_status", lambda **kwargs: "canonical snapshot")
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", lambda: object())
    monkeypatch.setattr(process_cli, "process", lambda **kwargs: _result())

    assert process_cli.main([]) == 0
    assert captured["operation"] == "process"
    assert captured["enabled"] is True
    assert "HH process complete" in capsys.readouterr().out
