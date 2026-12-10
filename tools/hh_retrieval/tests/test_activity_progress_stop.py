from __future__ import annotations

import threading

from hh_retrieval.activity_progress import activity_progress


def test_slow_status_reader_cannot_emit_after_progress_context_closes(capsys) -> None:
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow_reader() -> str:
        entered.set()
        release.wait(timeout=3.0)
        finished.set()
        return "late-status"

    with activity_progress(
        operation="process",
        label="Processing...",
        enabled=True,
        heartbeat_seconds=0.05,
        status_reader=slow_reader,
    ):
        assert entered.wait(timeout=1.0)

    print("Final")
    release.set()
    assert finished.wait(timeout=1.0)

    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "Processing..."
    assert lines[-1] == "Final"
    assert not any("late-status" in line for line in lines)
