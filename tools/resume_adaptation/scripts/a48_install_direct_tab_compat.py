from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import a48_lifecycle_preflight_compat as preflight_compat

base_preflight = preflight_compat.base

_COMPAT_COMMIT = "a08690516232e707910afbb63498008cc9a89bde"
_COMPAT_PROFILE = "F0_DIRECT_TAB_A0869051"
_LEGACY_COMPAT_PROFILE = "F0_DIRECT_TAB_B86FFD57"
_SOURCE_PROFILE = "F0_HARDENED_40CFFEDC"
_ELIGIBLE_SOURCE_PROFILES = {_SOURCE_PROFILE, _LEGACY_COMPAT_PROFILE}
_EXTENSION_REL = Path("tools/hh_retrieval/browser_extension/phase15_native")
_MANIFEST_NAME = "manifest.json"
_WRAPPER_NAME = "service_worker_m48_compat.js"
_EXPECTED_MANIFEST_SHA = "1de9ead690b61cdbd6392ec9a1c2f2d0be21cd86"
_EXPECTED_WRAPPER_SHA = "fb865472f13ae7401d641fcf94899e1ca801d1f3"
_LEGACY_WRAPPER_SHA = "69d037f9ae4653e7b2606c99efdb4cfb12a62b8c"


class InstallError(RuntimeError):
    pass


def _git_blob_sha(raw: bytes) -> str:
    return hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()


def _git_object_bytes(repo_root: Path, relative: Path) -> bytes:
    object_name = f"{_COMPAT_COMMIT}:{relative.as_posix()}"
    completed = subprocess.run(
        ["git", "-C", str(repo_root), "show", object_name],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if completed.returncode != 0:
        raise InstallError(f"COMPAT_OBJECT_UNAVAILABLE:{relative.name}")
    return completed.stdout


def _atomic_write(path: Path, raw: bytes) -> None:
    temporary = path.with_name(path.name + ".a48-compat.tmp")
    temporary.write_bytes(raw)
    temporary.replace(path)


def _restore(path: Path, original: bytes | None) -> None:
    if original is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    _atomic_write(path, original)


def _print_zero_authority() -> None:
    print("A48_EXTENSION_COMPAT_HH_MUTATION_COUNT=0")
    print("A48_EXTENSION_COMPAT_MUTATION_AUTHORITY=FALSE")


def main() -> int:
    if os.name != "nt":
        print("A48_EXTENSION_COMPAT=STOPPED_SAFE")
        print("A48_EXTENSION_COMPAT_ERROR=WINDOWS_REQUIRED")
        _print_zero_authority()
        return 2
    local_raw = os.environ.get("LOCALAPPDATA")
    if not local_raw:
        print("A48_EXTENSION_COMPAT=STOPPED_SAFE")
        print("A48_EXTENSION_COMPAT_ERROR=LOCALAPPDATA_MISSING")
        _print_zero_authority()
        return 2

    repo_root = Path(__file__).resolve().parents[3]
    try:
        commit_check = subprocess.run(
            ["git", "-C", str(repo_root), "cat-file", "-e", f"{_COMPAT_COMMIT}^{{commit}}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if commit_check.returncode != 0:
            raise InstallError("COMPAT_COMMIT_UNAVAILABLE")

        local_app_data = Path(local_raw).resolve(strict=True)
        user_data_root = local_app_data.joinpath(*base_preflight._PROFILE_PARTS).resolve(strict=True)
        extension_id, profile_directory, source_profile, extension_root = (
            base_preflight._discover_attested_extension(user_data_root)
        )
        del extension_id

        if source_profile == _COMPAT_PROFILE:
            print("A48_EXTENSION_COMPAT=PASS")
            print("A48_EXTENSION_COMPAT_STATE=ALREADY_APPLIED")
            print(f"A48_EXTENSION_COMPAT_PROFILE={profile_directory}")
            print("A48_EXTENSION_COMPAT_LOCAL_FILE_WRITE_COUNT=0")
            _print_zero_authority()
            return 0
        if source_profile not in _ELIGIBLE_SOURCE_PROFILES:
            raise InstallError(f"SOURCE_PROFILE_NOT_ELIGIBLE:{source_profile}")

        manifest_path = extension_root / _MANIFEST_NAME
        wrapper_path = extension_root / _WRAPPER_NAME
        manifest_original = manifest_path.read_bytes()
        wrapper_original = wrapper_path.read_bytes() if wrapper_path.exists() else None

        manifest_raw = _git_object_bytes(repo_root, _EXTENSION_REL / _MANIFEST_NAME)
        wrapper_raw = _git_object_bytes(repo_root, _EXTENSION_REL / _WRAPPER_NAME)
        if _git_blob_sha(manifest_raw) != _EXPECTED_MANIFEST_SHA:
            raise InstallError("COMPAT_MANIFEST_OBJECT_HASH_MISMATCH")
        if _git_blob_sha(wrapper_raw) != _EXPECTED_WRAPPER_SHA:
            raise InstallError("COMPAT_WRAPPER_OBJECT_HASH_MISMATCH")
        if wrapper_original is not None:
            existing_wrapper_sha = _git_blob_sha(wrapper_original)
            if existing_wrapper_sha not in {_LEGACY_WRAPPER_SHA, _EXPECTED_WRAPPER_SHA}:
                raise InstallError("EXISTING_COMPAT_WRAPPER_CONFLICT")

        writes = 0
        try:
            if wrapper_original != wrapper_raw:
                _atomic_write(wrapper_path, wrapper_raw)
                writes += 1
            if manifest_original != manifest_raw:
                _atomic_write(manifest_path, manifest_raw)
                writes += 1
            if base_preflight._match_source_profile(extension_root) != _COMPAT_PROFILE:
                raise InstallError("POST_WRITE_ATTESTATION_FAILED")
        except BaseException:
            _restore(manifest_path, manifest_original)
            _restore(wrapper_path, wrapper_original)
            raise

        print("A48_EXTENSION_COMPAT=PASS")
        print("A48_EXTENSION_COMPAT_STATE=APPLIED")
        print(f"A48_EXTENSION_COMPAT_PROFILE={profile_directory}")
        print(f"A48_EXTENSION_COMPAT_COMMIT={_COMPAT_COMMIT}")
        print(f"A48_EXTENSION_COMPAT_LOCAL_FILE_WRITE_COUNT={writes}")
        _print_zero_authority()
        return 0
    except (OSError, InstallError, base_preflight.PreflightError) as exc:
        print("A48_EXTENSION_COMPAT=STOPPED_SAFE")
        print(f"A48_EXTENSION_COMPAT_ERROR={str(exc) or 'INSTALL_FAILED'}")
        _print_zero_authority()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
