from __future__ import annotations

from types import SimpleNamespace

from hh_retrieval import phase15, phase15_runner


def _raise_secret_failure(*args, **kwargs):
    raise phase15.Phase15IntegrityError("cookie=SUPER_SECRET")


def _raise_known_identity_failure(*args, **kwargs):
    raise phase15.Phase15IntegrityError(
        "Phase 10 exact evidence identity disagrees with Phase 14."
    )


def test_phase15_runner_emits_only_safe_failure_metadata(monkeypatch, capsys) -> None:
    monkeypatch.setattr(phase15, "load_config", lambda: object())
    monkeypatch.setattr(phase15, "run_live", _raise_secret_failure)

    assert phase15_runner.main() == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "PHASE15_SAFE_FAILURE_STAGE=RUN_LIVE" in captured.err
    assert "PHASE15_SAFE_FAILURE_KIND=Phase15IntegrityError" in captured.err
    assert "PHASE15_SAFE_FAILURE_SITE=_raise_secret_failure" in captured.err
    assert "PHASE15_SAFE_FAILURE_REASON=UNKNOWN" in captured.err
    assert "SUPER_SECRET" not in captured.err
    assert "cookie=" not in captured.err


def test_phase15_runner_maps_only_known_integrity_messages_to_safe_reason_codes(
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(phase15, "load_config", lambda: object())
    monkeypatch.setattr(phase15, "run_live", _raise_known_identity_failure)

    assert phase15_runner.main() == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "PHASE15_SAFE_FAILURE_REASON=IDENTITY_MISMATCH" in captured.err
    assert "exact evidence identity disagrees" not in captured.err


def test_phase15_runner_preserves_noncomplete_safe_report_exit(monkeypatch, capsys) -> None:
    report = phase15.Phase15SafeReport(
        state=phase15.PHASE15_STATE_STOPPED,
        revision=phase15.PHASE15_REVISION,
        input_digest="sha256:" + "a" * 64,
        input_candidate_count=2,
        excluded_count=0,
        target_count=2,
        terminal_count=0,
        live_count=0,
        closed_count=0,
        archived_count=0,
        unresolved_count=1,
        remaining_unattempted_count=1,
        reused_count=0,
        network_requests_performed=1,
        session_state="READY",
        circuit_open=True,
        circuit_failure="SESSION_CHALLENGED",
        failure_counts={"SESSION_CHALLENGED": 1},
    )
    monkeypatch.setattr(phase15, "load_config", lambda: SimpleNamespace())
    monkeypatch.setattr(phase15, "run_live", lambda *args, **kwargs: report)
    monkeypatch.setattr(phase15, "write_safe_report", lambda *args, **kwargs: None)

    assert phase15_runner.main() == 3

    captured = capsys.readouterr()
    assert '"state": "PHASE15_VERIFICATION_STOPPED"' in captured.out
    assert captured.err == ""
