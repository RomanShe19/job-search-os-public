from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace


_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "m48_atomic_dispatch_launcher.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("m48_atomic_dispatch_launcher_tested", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeChild:
    def __init__(self, events: list[str], *, wait_code: int = 0) -> None:
        self.events = events
        self.wait_code = wait_code
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        self.events.append("child_wait")
        if self.returncode is None:
            self.returncode = self.wait_code
        return self.returncode

    def terminate(self) -> None:
        self.events.append("child_terminate")
        self.terminated = True
        self.returncode = 143

    def kill(self) -> None:
        self.events.append("child_kill")
        self.killed = True
        self.returncode = 137


def test_target_invocation_detection() -> None:
    module = _load_module()

    assert module._is_target_invocation(
        ["-m", module._TARGET_MODULE, "--safe-output", "safe.json"]
    )
    assert not module._is_target_invocation(["-m", "compileall", "src"])
    assert not module._is_target_invocation(["-c", "print('x')"])


def test_non_target_python_is_passthrough(monkeypatch) -> None:
    module = _load_module()
    calls: list[list[str]] = []

    def fake_run(args, check=False):
        assert check is False
        calls.append(list(args))
        return SimpleNamespace(returncode=7)

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    assert module._run_passthrough("python.exe", ["-m", "compileall", "src"]) == 7
    assert calls == [["python.exe", "-m", "compileall", "src"]]


def test_target_fails_closed_if_loopback_port_is_preoccupied(monkeypatch) -> None:
    module = _load_module()
    monkeypatch.setattr(module, "_loopback_listening", lambda: True)

    def forbidden_popen(*_args, **_kwargs):
        raise AssertionError("target child must not start on a preoccupied loopback port")

    monkeypatch.setattr(module.subprocess, "Popen", forbidden_popen)

    assert module._run_target("python.exe", ["-m", module._TARGET_MODULE]) == 2


def test_control_bootstrap_runs_only_after_target_loopback_is_listening(monkeypatch) -> None:
    module = _load_module()
    events: list[str] = []
    child = _FakeChild(events)
    states = iter((False, False, True))

    def fake_listening() -> bool:
        value = next(states)
        events.append("loopback_listening" if value else "loopback_not_listening")
        return value

    def fake_popen(args, **_kwargs):
        events.append("child_started")
        assert args[0] == "python.exe"
        assert Path(args[1]).name == "m48_python_dispatch_compat.py"
        return child

    def fake_run(args, check=False):
        assert check is False
        events.append("bootstrap_started")
        assert args[0] == "python.exe"
        assert Path(args[1]).name == "a48_control_page_bootstrap.py"
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module, "_loopback_listening", fake_listening)
    monkeypatch.setattr(module.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)

    assert module._run_target("python.exe", ["-m", module._TARGET_MODULE]) == 0
    assert events.index("child_started") < events.index("loopback_listening")
    assert events.index("loopback_listening") < events.index("bootstrap_started")
    assert events.index("bootstrap_started") < events.index("child_wait")


def test_target_exit_before_loopback_is_fail_closed(monkeypatch) -> None:
    module = _load_module()
    events: list[str] = []
    child = _FakeChild(events)
    child.returncode = 6
    states = iter((False,))

    monkeypatch.setattr(module, "_loopback_listening", lambda: next(states))
    monkeypatch.setattr(module.subprocess, "Popen", lambda *_args, **_kwargs: child)

    assert module._run_target("python.exe", ["-m", module._TARGET_MODULE]) == 6


def test_bootstrap_failure_stops_target_child(monkeypatch) -> None:
    module = _load_module()
    events: list[str] = []
    child = _FakeChild(events)
    states = iter((False, True))

    monkeypatch.setattr(module, "_loopback_listening", lambda: next(states))
    monkeypatch.setattr(module.subprocess, "Popen", lambda *_args, **_kwargs: child)
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=9),
    )

    assert module._run_target("python.exe", ["-m", module._TARGET_MODULE]) == 2
    assert child.terminated is True
    assert "child_terminate" in events


def test_atomic_launcher_has_no_hh_write_or_extension_mutation_surface() -> None:
    raw = _SCRIPT.read_text(encoding="utf-8")

    assert "hh.ru" not in raw
    assert "--load-extension" not in raw
    assert "--disable-extensions-except" not in raw
    assert "chrome-extension://" not in raw
    assert 'method="POST"' not in raw
    assert 'method="PUT"' not in raw
    assert 'method="PATCH"' not in raw
    assert 'method="DELETE"' not in raw
    assert "git checkout" not in raw.casefold()
    assert "reset --hard" not in raw.casefold()
