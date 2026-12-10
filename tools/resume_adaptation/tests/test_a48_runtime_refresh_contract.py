from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parents[3]
_REFRESH = _REPO_ROOT / "tools/resume_adaptation/scripts/a48_refresh_dedicated_chrome.ps1"
_WRAPPER = _REPO_ROOT / "tools/resume_adaptation/scripts/run_a48_a2_experience_evidence.ps1"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_refresh_is_graceful_same_profile_and_never_force_kills() -> None:
    raw = _read(_REFRESH)
    folded = raw.casefold()

    assert "JobSearchOS\\hh_phase15\\chrome-cdp-profile" in raw
    assert "CloseMainWindow()" in raw
    assert "--profile-directory=Default" in raw
    assert "about:blank" in raw
    assert "A48_RUNTIME_REFRESH_FORCE_KILL_COUNT=0" in raw
    assert "Stop-Process" not in raw
    assert "taskkill" not in folded
    assert ".Kill(" not in raw
    assert "--load-extension" not in raw
    assert "--disable-extensions-except" not in raw


def test_refresh_proves_full_stop_before_fresh_start() -> None:
    raw = _read(_REFRESH)

    assert raw.index("A48_RUNTIME_REFRESH=DEDICATED_CHROME_FULLY_STOPPED") < raw.index(
        "A48_RUNTIME_REFRESH=STARTING_FRESH_DEDICATED_CHROME"
    )
    assert raw.index("A48_RUNTIME_REFRESH=STARTING_FRESH_DEDICATED_CHROME") < raw.index(
        "A48_RUNTIME_REFRESH=PASS"
    )
    assert "A48_RUNTIME_REFRESH_STOPPED_SAFE:DEDICATED_CHROME_STILL_RUNNING" in raw
    assert "A48_RUNTIME_REFRESH_STOPPED_SAFE:FRESH_BROWSER_NOT_PROVEN" in raw


def test_a48_requires_refresh_then_short_preflight_before_m48() -> None:
    raw = _read(_WRAPPER)

    refresh_call = "& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $RuntimeRefresh"
    preflight_call = "& $Python $LifecyclePreflight"
    m48_call = (
        "& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $CanonicalRunner "
        "-TargetHead $AcceptedHead"
    )

    assert refresh_call in raw
    assert preflight_call in raw
    assert m48_call in raw
    assert raw.index(refresh_call) < raw.index(preflight_call) < raw.index(m48_call)
    assert "A48_RUNTIME_REFRESH_STOPPED_SAFE" in raw
    assert "A48_LIFECYCLE_PREFLIGHT_STOPPED_SAFE" in raw
    assert "A48_RUNTIME_AND_LIFECYCLE_PREFLIGHT=PASS" in raw


def test_a48_refresh_and_preflight_do_not_grant_mutation_authority() -> None:
    refresh = _read(_REFRESH)
    wrapper = _read(_WRAPPER)

    assert "A48_RUNTIME_REFRESH_HH_MUTATION_COUNT=0" in refresh
    assert "A48_RUNTIME_REFRESH_MUTATION_AUTHORITY=FALSE" in refresh
    assert "reset --hard" not in wrapper.casefold()
    assert "clean -fd" not in wrapper.casefold()
    assert "git checkout" not in wrapper.casefold()
