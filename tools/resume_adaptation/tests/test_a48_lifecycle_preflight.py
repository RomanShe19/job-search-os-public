from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "a48_lifecycle_preflight.py"
_ROOT_CMD = Path(__file__).resolve().parents[3] / "hh-a48-lifecycle-preflight.cmd"


def _load_module():
    spec = importlib.util.spec_from_file_location("a48_lifecycle_preflight_tested", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_profile(module, root: Path, names: tuple[str, ...]) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(names):
        (root / name).write_text(f"approved-{index}\n", encoding="utf-8")
    return {name: module._normalized_git_blob_sha(root / name) for name in names}


def test_full_runtime_profiles_include_polling_content_scripts_and_compat_wrapper() -> None:
    module = _load_module()

    for profile_name in ("BASELINE_EXACT_HEAD", "F0_HARDENED_40CFFEDC"):
        assert "content.js" in module._APPROVED_PROFILES[profile_name]
        assert "e2e_content.js" in module._APPROVED_PROFILES[profile_name]
    compat = module._APPROVED_PROFILES["F0_DIRECT_TAB_B86FFD57"]
    assert "content.js" in compat
    assert "e2e_content.js" in compat
    assert "service_worker_m48_compat.js" in compat


def test_source_profile_rejects_content_script_drift(tmp_path: Path, monkeypatch) -> None:
    module = _load_module()
    root = tmp_path / "extension"
    names = ("manifest.json", "service_worker.js", "content.js")
    approved = _write_profile(module, root, names)
    monkeypatch.setattr(module, "_APPROVED_PROFILES", {"TEST": approved})

    assert module._match_source_profile(root) == "TEST"
    (root / "content.js").write_text("drift\n", encoding="utf-8")
    with pytest.raises(module.PreflightError, match="SOURCE_UNAPPROVED"):
        module._match_source_profile(root)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://hh.ru/applicant/profile/me", True),
        ("https://hh.ru/applicant/profile/me/", True),
        ("https://hh.ru/applicant/profile/me?from=test", True),
        ("https://foo.hh.ru/applicant/profile/me", True),
        ("http://hh.ru/applicant/profile/me", False),
        ("https://example.com/applicant/profile/me", False),
        ("https://hh.ru/resume/example", False),
    ],
)
def test_control_url_boundary(url: str, expected: bool) -> None:
    module = _load_module()
    assert module._is_control_url(url) is expected


def test_preflight_proves_wake_page_and_worker_readiness_before_pass() -> None:
    raw = _SCRIPT.read_text(encoding="utf-8")

    assert '"/m23-page-ready"' in raw
    assert '"/m23-worker-ready"' in raw
    assert '"/get-only-command"' in raw
    assert "WAKE_PAGE_NOT_READY" in raw
    assert "WORKER_NOT_READY" in raw
    assert "PAGE_READY_COUNT" in raw
    assert "WORKER_READY_COUNT" in raw
    assert "GET_ONLY_COMMAND_COUNT" in raw
    assert "HH_MUTATION_COUNT=0" in raw
    assert "MUTATION_AUTHORITY=FALSE" in raw


def test_preflight_is_bounded_browser_control_not_hh_mutation() -> None:
    raw = _SCRIPT.read_text(encoding="utf-8")

    assert '"https://hh.ru/applicant/profile/me"' in raw
    assert "requests." not in raw
    assert "urllib.request" not in raw
    assert "--load-extension" not in raw
    assert "--disable-extensions-except" not in raw
    assert "resume-e2e-write-editor" not in raw


def test_root_cmd_runs_only_short_preflight() -> None:
    raw = _ROOT_CMD.read_text(encoding="utf-8")

    assert "a48_lifecycle_preflight.py" in raw
    assert "run_m48_current_membership_preserve_identity" not in raw
    assert "verify_m48" not in raw
