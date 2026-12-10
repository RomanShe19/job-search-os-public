from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS = _REPO_ROOT / "tools/resume_adaptation/scripts"


def _read(name: str) -> str:
    return (_SCRIPTS / name).read_text(encoding="utf-8")


def test_atomic_launcher_uses_compatibility_aware_dispatcher() -> None:
    raw = _read("m48_atomic_dispatch_launcher.py")

    assert 'script_dir / "m48_python_dispatch_compat.py"' in raw
    assert 'script_dir / "m48_python_dispatch.py"' not in raw


def test_compat_dispatcher_attests_full_runtime_and_wrapper() -> None:
    raw = _read("m48_python_dispatch_compat.py")

    assert '"F0_DIRECT_TAB_A0869051"' in raw
    assert '"content.js"' in raw
    assert '"e2e_content.js"' in raw
    assert '"service_worker_m48_compat.js"' in raw
    assert '"fb865472f13ae7401d641fcf94899e1ca801d1f3"' in raw
    assert "M48_INSTALLED_EXTENSION_SOURCE_UNAPPROVED" in raw


def test_installer_is_exact_commit_bounded_and_migrates_legacy_profile() -> None:
    raw = _read("a48_install_direct_tab_compat.py")

    assert '"a08690516232e707910afbb63498008cc9a89bde"' in raw
    assert '"F0_HARDENED_40CFFEDC"' in raw
    assert '"F0_DIRECT_TAB_B86FFD57"' in raw
    assert '"F0_DIRECT_TAB_A0869051"' in raw
    assert "wrapper_original != wrapper_raw" in raw
    assert "_restore(manifest_path, manifest_original)" in raw
    assert "_restore(wrapper_path, wrapper_original)" in raw
    assert "A48_EXTENSION_COMPAT_HH_MUTATION_COUNT=0" in raw
    assert "A48_EXTENSION_COMPAT_MUTATION_AUTHORITY=FALSE" in raw
    assert "git checkout" not in raw.casefold()
    assert "reset --hard" not in raw.casefold()
    assert "clean -fd" not in raw.casefold()


def test_installer_changes_only_manifest_and_compat_wrapper() -> None:
    raw = _read("a48_install_direct_tab_compat.py")

    assert '_MANIFEST_NAME = "manifest.json"' in raw
    assert '_WRAPPER_NAME = "service_worker_m48_compat.js"' in raw
    assert "service_worker.js" not in raw


def test_compat_preflight_adds_final_profile_without_weakening_base_profiles() -> None:
    raw = _read("a48_lifecycle_preflight_compat.py")

    assert 'import a48_lifecycle_preflight as base' in raw
    assert '"F0_DIRECT_TAB_A0869051"' in raw
    assert '"fb865472f13ae7401d641fcf94899e1ca801d1f3"' in raw
    assert "base._APPROVED_PROFILES[_COMPAT_PROFILE_NAME]" in raw


def test_a48_runner_applies_compatibility_before_refresh_and_preflight() -> None:
    raw = _read("run_a48_a2_experience_evidence.ps1")

    assert '"a48_install_direct_tab_compat.py"' in raw
    assert '"a48_lifecycle_preflight_compat.py"' in raw
    assert raw.index("& $Python $CompatInstaller") < raw.index("& powershell.exe -NoProfile")
    assert raw.index("& powershell.exe -NoProfile") < raw.index("& $Python $LifecyclePreflight")
