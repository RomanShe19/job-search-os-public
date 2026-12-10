from __future__ import annotations

import pytest

from resume_adaptation.batch_live_scan import parse_scope, scan


def test_scope_exact_and_duplicates() -> None:
    assert parse_scope("OPP-0042:136958019,OPP-0043:137027770") == [
        ("OPP-0042", "136958019"), ("OPP-0043", "137027770")
    ]
    for bad in ("", "OPP-0042", "OPP-0042:abc", "OPP-0042:136958019,OPP-0042:136958020",
                "OPP-0042:136958019,OPP-0043:136958019", "OPP-0042:136958019,"):
        with pytest.raises(ValueError):
            parse_scope(bad)


def test_scope_bound_before_network() -> None:
    scope = parse_scope(",".join(f"OPP-{x:04}:1370{x:05}" for x in range(42, 56)))
    with pytest.raises(ValueError, match="BOUNDED_SCOPE_EXCEEDED"):
        scan(scope, 13)


def test_scan_item_local_continues(monkeypatch, tmp_path) -> None:
    from resume_adaptation import batch_live_scan as module
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(module, "_find_chrome_executable", lambda *_: "fake")
    monkeypatch.setattr(module, "_restart_dedicated_chrome_headless", lambda *_: None)

    class Result:
        failure = None
        terminal_observation = None
        evidence = None

    class Fetcher:
        def __init__(self, chrome_launcher): self.launcher = chrome_launcher
        def fetch(self, req): return Result()

    monkeypatch.setattr(module, "BrowserNativeExactFetcher", Fetcher)
    result = scan(parse_scope("OPP-0042:136958019,OPP-0043:137027770"), 13)
    assert result["checks"] == 2
    assert result["stop_reason"] is None
    assert result["application_submits"] == 0


def test_scan_systemic_stops(monkeypatch, tmp_path) -> None:
    from resume_adaptation import batch_live_scan as module
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(module, "_find_chrome_executable", lambda *_: "fake")
    monkeypatch.setattr(module, "_restart_dedicated_chrome_headless", lambda *_: None)

    class Fetcher:
        def __init__(self, chrome_launcher): pass
        def fetch(self, req): raise RuntimeError("SESSION_UNPROVEN")

    monkeypatch.setattr(module, "BrowserNativeExactFetcher", Fetcher)
    result = scan(parse_scope("OPP-0042:136958019,OPP-0043:137027770"), 13)
    assert result["checks"] == 1
    assert result["stop_reason"] == "SYSTEMIC_HH_TRANSPORT_UNPROVEN"
