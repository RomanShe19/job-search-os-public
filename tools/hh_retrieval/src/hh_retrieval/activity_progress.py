from __future__ import annotations

import sys
import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator

_DEFAULT_HEARTBEAT_SECONDS = 10.0
StatusReader = Callable[[], str | None]


@contextmanager
def activity_progress(
    *,
    operation: str,
    label: str,
    enabled: bool,
    heartbeat_seconds: float = _DEFAULT_HEARTBEAT_SECONDS,
    status_reader: StatusReader | None = None,
) -> Iterator[None]:
    """Human-only heartbeat for long operations.

    Observability is deliberately side-effect free: reporter failures fall back to a
    generic ``working`` heartbeat, JSON/machine mode disables it completely, and the
    worker is stopped before callers print their final success/failure result. The entry
    console stream is retained so a caller may buffer its final result without swallowing
    heartbeat output.
    """
    if not enabled:
        yield
        return
    if not operation or not label or not 0.05 <= heartbeat_seconds <= 60.0:
        raise ValueError("Invalid bounded activity-progress configuration.")

    stream = sys.stdout
    print(label, file=stream, flush=True)
    stop = threading.Event()
    started = time.monotonic()

    def report() -> None:
        while not stop.wait(heartbeat_seconds):
            elapsed = max(0, int(time.monotonic() - started))
            minutes, seconds = divmod(elapsed, 60)
            status = "working"
            if status_reader is not None:
                try:
                    observed = status_reader()
                except Exception:
                    observed = None
                if observed:
                    status = observed
            if stop.is_set():
                return
            try:
                print(
                    f"[HH {operation}] | {status} | elapsed {minutes:02d}:{seconds:02d}",
                    file=stream,
                    flush=True,
                )
            except Exception:
                # Progress output must never alter job-search execution semantics.
                continue

    thread = threading.Thread(target=report, name=f"hh-{operation}-progress", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=min(heartbeat_seconds + 0.5, 2.0))