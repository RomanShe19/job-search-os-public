from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = TOOLS_ROOT.parents[1]

CLI_HELP_NAMES = (
    "hh-session-validate",
    "hh-page-sanitize",
    "hh-transport-a-smoke",
    "hh-phase8-scope",
    "hh-phase9-corpus",
    "hh-phase10-ground-truth",
    "hh-phase11-control-audit",
    "hh-phase11-miss-attribution",
    "hh-phase11-remediate",
    "hh-phase11-remediate-v2",
    "hh-phase11-manual-remediate",
    "hh-phase11-manual-remediate-v2",
    "hh-phase11-manual-remediate-v3",
    "hh-phase14-sourcing-handoff",
    "hh-phase15-session-seal",
    "hh-phase15-bootstrap",
    "hh-phase15-live-verify",
    "hh-phase15-browser-spike",
)


def _run(
    label: str,
    command: list[str],
    *,
    cwd: Path,
    expected_codes: tuple[int, ...] = (0,),
) -> subprocess.CompletedProcess[str]:
    print(f"=== {label} ===", flush=True)
    completed = subprocess.run(
        command,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.stdout:
        print(completed.stdout.rstrip(), flush=True)
    if completed.stderr:
        print(completed.stderr.rstrip(), file=sys.stderr, flush=True)
    if completed.returncode not in expected_codes:
        raise RuntimeError(f"{label}: exit {completed.returncode}")
    return completed


def _console_script_path(name: str) -> Path:
    scripts_dir = Path(sysconfig.get_path("scripts"))
    suffix = ".exe" if os.name == "nt" else ""
    path = scripts_dir / f"{name}{suffix}"
    if not path.is_file():
        raise RuntimeError(f"console script missing: {path}")
    return path


def _verify_entry_points() -> None:
    eps = importlib.metadata.entry_points(group="console_scripts")
    available = {
        ep.name
        for ep in eps
        if ep.dist and ep.dist.name == "hh-retrieval-adapter"
    }
    missing = [
        name
        for name in (*CLI_HELP_NAMES, "hh-job-search")
        if name not in available
    ]
    if missing:
        raise RuntimeError("missing console entry points: " + ",".join(missing))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-head", required=True)
    args = parser.parse_args()
    checks: list[str] = []

    if sys.version_info[:2] != (3, 11):
        raise RuntimeError(
            f"Python 3.11 required, got {sys.version.split()[0]}"
        )

    head = _run(
        "Git HEAD",
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
    ).stdout.strip()
    if head != args.expected_head:
        raise RuntimeError(
            f"HEAD mismatch: expected {args.expected_head}, got {head}"
        )
    checks.append("exact_head")

    tracked_status = _run(
        "Tracked working tree",
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=REPO_ROOT,
    ).stdout.strip()
    if tracked_status:
        raise RuntimeError("tracked working tree is dirty")
    checks.append("tracked_tree_clean")

    _run("git diff --check", ["git", "diff", "--check"], cwd=REPO_ROOT)
    checks.append("git_diff_check")

    _run(
        "Install dev package",
        [sys.executable, "-m", "pip", "install", "-e", ".[dev]"],
        cwd=TOOLS_ROOT,
    )
    checks.append("install")

    _run(
        "Compile",
        [
            sys.executable,
            "-m",
            "compileall",
            "-q",
            "src",
            "tests",
            "scripts",
        ],
        cwd=TOOLS_ROOT,
    )
    checks.append("compileall")

    _verify_entry_points()
    for name in CLI_HELP_NAMES:
        _run(
            f"CLI help: {name}",
            [str(_console_script_path(name)), "--help"],
            cwd=TOOLS_ROOT,
        )
    checks.append("console_cli_help")

    _run(
        "Full pytest",
        [sys.executable, "-m", "pytest", "-q"],
        cwd=TOOLS_ROOT,
    )
    checks.append("full_pytest")

    _run(
        "Ruff",
        [sys.executable, "-m", "ruff", "check", "."],
        cwd=TOOLS_ROOT,
    )
    checks.append("ruff")

    _run(
        "MVP-B zero-delta smoke",
        [sys.executable, "scripts/mvpb-zero-delta-smoke.py"],
        cwd=TOOLS_ROOT,
    )
    checks.append("mvpb_zero_delta_smoke")

    with tempfile.TemporaryDirectory(prefix="hh-stage7-release-smoke-") as temp:
        operator = _run(
            "MVP-A operator status smoke",
            [
                str(_console_script_path("hh-job-search")),
                "status",
                "--runtime-root",
                temp,
                "--json",
            ],
            cwd=TOOLS_ROOT,
            expected_codes=(3,),
        )
        payload = json.loads(operator.stdout)
        if (
            payload.get("state") != "BOOTSTRAP_REQUIRED"
            or payload.get("reason_code") != "NO_ACTIVE_EPOCH"
        ):
            raise RuntimeError(
                "MVP-A operator status smoke returned unexpected payload"
            )
    checks.append("mvpa_status_smoke")

    result = {
        "LOCAL_RELEASE_GATE": "PASS",
        "head": head,
        "python": sys.version.split()[0],
        "checks": checks,
        "fresh_hh_retrieval": False,
        "production_runtime_root_touched": False,
    }
    print("=== LOCAL RELEASE GATE: FINAL READBACK ===")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(
            json.dumps(
                {
                    "LOCAL_RELEASE_GATE": "FAIL",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        raise SystemExit(2)
