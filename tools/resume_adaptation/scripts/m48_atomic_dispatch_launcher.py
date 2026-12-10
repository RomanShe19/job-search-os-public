from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

_TARGET_MODULE = "resume_adaptation.current_membership_preserve_identity_probe_cli"
_LOOPBACK_HOST = "127.0.0.1"
_LOOPBACK_PORT = 9233
_LOOPBACK_WAIT_SECONDS = 20.0
_LOOPBACK_POLL_SECONDS = 0.1
_CHILD_STOP_SECONDS = 5.0


def _is_target_invocation(args: list[str]) -> bool:
    return len(args) >= 2 and args[0] == "-m" and args[1] == _TARGET_MODULE


def _loopback_listening(host: str = _LOOPBACK_HOST, port: int = _LOOPBACK_PORT) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.2)
        return sock.connect_ex((host, port)) == 0
    finally:
        sock.close()


def _stop_child(child: subprocess.Popen[bytes]) -> None:
    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=_CHILD_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=_CHILD_STOP_SECONDS)


def _run_passthrough(real_python: str, args: list[str]) -> int:
    completed = subprocess.run([real_python, *args], check=False)
    return int(completed.returncode)


def _run_target(real_python: str, args: list[str]) -> int:
    script_dir = Path(__file__).resolve().parent
    lifecycle_dispatcher = script_dir / "m48_python_dispatch_compat.py"
    control_bootstrap = script_dir / "a48_control_page_bootstrap.py"
    for required in (lifecycle_dispatcher, control_bootstrap):
        if not required.is_file() or required.is_symlink():
            print(f"M48_ATOMIC_LAUNCH_STOPPED_SAFE:REQUIRED_FILE_MISSING:{required.name}")
            return 2

    if _loopback_listening():
        print("M48_ATOMIC_LAUNCH_STOPPED_SAFE:LOOPBACK_PORT_PREOCCUPIED")
        return 2

    child = subprocess.Popen([real_python, str(lifecycle_dispatcher), *args])
    try:
        deadline = time.monotonic() + _LOOPBACK_WAIT_SECONDS
        while time.monotonic() < deadline:
            exit_code = child.poll()
            if exit_code is not None:
                print(
                    "M48_ATOMIC_LAUNCH_STOPPED_SAFE:"
                    f"TARGET_EXITED_BEFORE_LOOPBACK:{int(exit_code)}"
                )
                return int(exit_code) if int(exit_code) != 0 else 2
            if _loopback_listening():
                break
            time.sleep(_LOOPBACK_POLL_SECONDS)
        else:
            print("M48_ATOMIC_LAUNCH_STOPPED_SAFE:LOOPBACK_NOT_LISTENING")
            _stop_child(child)
            return 2

        print("M48_ATOMIC_LAUNCH_PHASE=LOOPBACK_LISTENING")
        completed = subprocess.run([real_python, str(control_bootstrap)], check=False)
        if completed.returncode != 0:
            print(
                "M48_ATOMIC_LAUNCH_STOPPED_SAFE:CONTROL_BOOTSTRAP_FAILED:"
                + str(completed.returncode)
            )
            _stop_child(child)
            return 2

        print("M48_ATOMIC_LAUNCH_PHASE=CONTROL_PAGE_OPENED_AFTER_LOOPBACK")
        return int(child.wait())
    except BaseException:
        _stop_child(child)
        raise


def main() -> int:
    real_python = os.environ.get("JOB_SEARCH_OS_M48_REAL_PYTHON", "").strip()
    if not real_python:
        raise RuntimeError("M48_REAL_PYTHON_MISSING")

    args = sys.argv[1:]
    if _is_target_invocation(args):
        return _run_target(real_python, args)
    return _run_passthrough(real_python, args)


if __name__ == "__main__":
    raise SystemExit(main())
