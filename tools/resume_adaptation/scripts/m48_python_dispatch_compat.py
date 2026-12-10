from __future__ import annotations

from pathlib import Path

import m48_python_dispatch as base

_COMPAT_PROFILE_NAME = "F0_DIRECT_TAB_A0869051"
_COMPAT_PROFILE: dict[str, str] = {
    "manifest.json": "1de9ead690b61cdbd6392ec9a1c2f2d0be21cd86",
    "service_worker.js": "6a5ee314bf68d3f66a6082a1b01f31b153d78651",
    "m23_reload.html": "1c0bdd784fd6fdd69c097f723cd771e19080e689",
    "m23_reload.js": "6b1e24eec91072e70f742d3d368d16744f5fbdb1",
    "m23_wake.html": "196d52d74f734337d4f0ca24e3abf2dd4f302d36",
    "m23_wake.js": "7e87a9f1c9aa26b020d684cc08a483bb31dccb5c",
}
_COMMON_RUNTIME_FILES: dict[str, str] = {
    "content.js": "976ba9e8fd650a93d806345a8c8390156f04a970",
    "e2e_content.js": "2c5a31ff52bede898efbe662131ebafa0e223c55",
}
_COMPAT_WRAPPER_FILE = "service_worker_m48_compat.js"
_COMPAT_WRAPPER_SHA = "fb865472f13ae7401d641fcf94899e1ca801d1f3"

_original_approved_source_profiles = base._approved_source_profiles
_original_attest_source_profile = base._attest_source_profile


def _approved_source_profiles(baseline_root: Path) -> dict[str, dict[str, str]]:
    profiles = _original_approved_source_profiles(baseline_root)
    profiles[_COMPAT_PROFILE_NAME] = dict(_COMPAT_PROFILE)
    return profiles


def _attest_source_profile(
    root: Path,
    *,
    profiles: dict[str, dict[str, str]],
) -> str:
    profile_name = _original_attest_source_profile(root, profiles=profiles)
    for name, expected_sha in _COMMON_RUNTIME_FILES.items():
        if base._normalized_git_blob_sha(root / name) != expected_sha:
            raise RuntimeError("M48_INSTALLED_EXTENSION_SOURCE_UNAPPROVED")
    if profile_name == _COMPAT_PROFILE_NAME:
        if base._normalized_git_blob_sha(root / _COMPAT_WRAPPER_FILE) != _COMPAT_WRAPPER_SHA:
            raise RuntimeError("M48_INSTALLED_EXTENSION_SOURCE_UNAPPROVED")
    return profile_name


base._approved_source_profiles = _approved_source_profiles
base._attest_source_profile = _attest_source_profile


if __name__ == "__main__":
    raise SystemExit(base.main())
