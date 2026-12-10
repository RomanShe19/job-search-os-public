from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parents[3]
_ACCEPTED_HEAD = "31fabaa0eff85a49fc769d3afe6c6941cacdc39f"


def _read(relative: str) -> str:
    return (_REPO_ROOT / relative).read_text(encoding="utf-8")


def test_a48_launcher_is_pinned_to_accepted_head_and_canonical_m48_runner() -> None:
    script = _read("tools/resume_adaptation/scripts/run_a48_a2_experience_evidence.ps1")

    assert _ACCEPTED_HEAD in script
    assert "run_m48_current_membership_preserve_identity.ps1" in script
    assert "-TargetHead $AcceptedHead" in script
    assert "reset --hard" not in script.casefold()
    assert "clean -fd" not in script.casefold()
    assert "git checkout" not in script.casefold()


def test_a48_outer_wrapper_does_not_bootstrap_control_page_early() -> None:
    script = _read("tools/resume_adaptation/scripts/run_a48_a2_experience_evidence.ps1")
    canonical = _read(
        "tools/resume_adaptation/scripts/run_m48_current_membership_preserve_identity.ps1"
    )

    assert "a48_control_page_bootstrap.py" not in script
    assert "m48_atomic_dispatch_launcher.py" in canonical
    assert "JOB_SEARCH_OS_M48_EXTENSION_RUNTIME_MODE" in script


def test_root_entry_point_exposes_only_a48_observation_route() -> None:
    script = _read("hh-resume-observe.ps1")

    assert '[ValidateSet("a48")]' in script
    assert "run_a48_a2_experience_evidence.ps1" in script
    assert "powershell.exe -NoProfile -ExecutionPolicy Bypass" in script


def test_cmd_entry_point_bypasses_execution_policy_only_for_child_process() -> None:
    cmd = _read("hh-resume-observe.cmd")

    assert "powershell.exe -NoProfile -ExecutionPolicy Bypass" in cmd
    assert '"%~dp0hh-resume-observe.ps1" %*' in cmd
    assert "Set-ExecutionPolicy" not in cmd


def test_operator_record_contains_short_command_and_read_only_guards() -> None:
    record = _read("research/process/HH_A48_A2_LOCAL_EXTENSION_OPERATOR_2026-09-19.md")

    assert ".\\hh-resume-observe.cmd a48" in record
    assert _ACCEPTED_HEAD in record
    assert "USER-LOCAL ONLY" in record
    assert "GET" in record
    assert "No POST/PUT/PATCH/DELETE to HH" in record
    assert "do not ask the user to `checkout`, `reset`" in record
    assert "M48_ATOMIC_LAUNCH_PHASE=LOOPBACK_LISTENING" in record
    assert "A48_CONTROL_PAGE_BOOTSTRAP_NAVIGATION_COUNT=1" in record
    assert "Historical M48 `hh_page_navigation_count=0`" in record
    assert "same dedicated browser profile" in record
