"""Temporary exact-source deployment to the already installed HH Chromium extension.

Never replaces the user's checkout persistently. Originals are saved byte-for-byte,
including absent files, before any deployment. Recovery is explicit and idempotent.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import time

from hh_retrieval.browser_extension_get_only import _discover_m23_extension
from hh_retrieval.browser_search_transport import _DEFAULT_PROFILE_PARTS
from .runtime_paths import default_state_root
from .hh_application_surface import _application_source_digest, _extension_source_root

class ExtensionSyncError(RuntimeError):
    pass

def _files(root: Path) -> dict[str, Path]:
    if root.is_symlink() or not root.is_dir():
        raise ExtensionSyncError("EXTENSION_ROOT_INVALID")
    result = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ExtensionSyncError("EXTENSION_SYMLINK_FORBIDDEN")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = path
    return result

def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()

def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".jsos-issue135-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)

def _backup_root() -> Path:
    return default_state_root() / "issue135" / "extension-sync"

def restore() -> dict[str, object]:
    parent = _backup_root()
    manifest = parent / "backup-manifest.json"
    if not manifest.is_file():
        return {"state": "NO_PENDING_BACKUP"}
    data = json.loads(manifest.read_text(encoding="utf-8"))
    installed = Path(data["installed"])
    if not installed.is_dir() or installed.is_symlink():
        raise ExtensionSyncError("INSTALLED_EXTENSION_TARGET_CHANGED")
    for item in data["files"]:
        target = installed.joinpath(*item["name"].split("/"))
        before_path = parent / "originals" / item["name"]
        if item["exists"]:
            original = before_path.read_bytes()
            if _sha(original) != item["sha256"]:
                raise ExtensionSyncError("BACKUP_BYTES_MISMATCH:" + item["name"])
            _atomic_write(target, original)
        elif target.exists():
            if target.is_dir() or target.is_symlink():
                raise ExtensionSyncError("RESTORE_UNEXPECTED_PATH:" + item["name"])
            target.unlink()
    for item in data["files"]:
        target = installed.joinpath(*item["name"].split("/"))
        if item["exists"] and _sha(target.read_bytes()) != item["sha256"]:
            raise ExtensionSyncError("RESTORE_VERIFICATION_FAILED:" + item["name"])
        if not item["exists"] and target.exists():
            raise ExtensionSyncError("RESTORE_UNEXPECTED_FILE_REMAINS:" + item["name"])
    result = {"state": "RESTORED_VERIFIED", "original_file_count": sum(i["exists"] for i in data["files"]),
              "added_removed": sum(not i["exists"] for i in data["files"]),
              "installed_root": str(installed)}
    (parent / "last-restore.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    manifest.unlink()
    return result

@contextlib.contextmanager
def temporary_exact_extension(installed_root: Path):
    source = _extension_source_root().resolve(strict=True)
    installed = installed_root.resolve(strict=True)
    if installed == source or source.is_symlink() or installed.is_symlink():
        raise ExtensionSyncError("EXTENSION_SOURCE_ALIAS_OR_SYMLINK")
    profile = default_state_root().joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    # Prove the specified path is the active installed extension, not an arbitrary folder.
    observed = _discover_m23_extension(profile, expected_source_root=installed)
    if observed.root != installed:
        raise ExtensionSyncError("ACTIVE_EXTENSION_PATH_MISMATCH")
    if source.joinpath("manifest.json").is_file() is False:
        raise ExtensionSyncError("SOURCE_MANIFEST_MISSING")
    parent = _backup_root()
    parent.mkdir(parents=True, exist_ok=True)
    if (parent / "backup-manifest.json").exists():
        raise ExtensionSyncError("PRIOR_SYNC_NOT_RESTORED_RUN_RESTORE_FIRST")
    source_files = _files(source)
    installed_files = _files(installed)
    names = sorted(set(source_files) | set(installed_files))
    changes = sum(
        name not in installed_files or src.read_bytes() != installed_files[name].read_bytes()
        for name, src in source_files.items()
    ) + len(set(installed_files) - set(source_files))
    files = []
    for name in names:
        before = installed_files.get(name)
        item = {"name": name, "exists": before is not None,
                "sha256": _sha(before.read_bytes()) if before else None}
        files.append(item)
        if before:
            dest = parent / "originals" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(dest, before.read_bytes())
    manifest = {"schema_version": 1, "installed": str(installed), "source": str(source),
                "created": time.time(), "files": files}
    _atomic_write(parent / "backup-manifest.json",
                  json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    try:
        for name, src in source_files.items():
            _atomic_write(installed.joinpath(*name.split("/")), src.read_bytes())
        for name in sorted(set(installed_files) - set(source_files)):
            (installed / name).unlink()
        if _application_source_digest(installed) != _application_source_digest(source):
            raise ExtensionSyncError("DEPLOYED_SOURCE_HASH_MISMATCH")
        _discover_m23_extension(profile, expected_source_root=source)
        yield {"state": "MATCHED", "source_hash": _application_source_digest(source),
               "files_changed": changes}
    finally:
        restore()

def main() -> int:
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--restore", action="store_true")
    p.add_argument("--installed-root", type=Path)
    p.add_argument("--form-freshness", type=Path)
    p.add_argument("--form-output", type=Path)
    p.add_argument("--popup-read-only", action="store_true",
                   help="Observe the ordinary vacancy-page resume popup; no submit or binding")
    args = p.parse_args()
    if args.restore:
        print(json.dumps(restore()))
        return 0
    if not args.installed_root or not args.form_freshness or not args.form_output:
        p.error("installed-root, form-freshness, form-output are required")
    if args.popup_read_only:
        from .batch_popup_inspect import inspect_popups_from_freshness as inspect
    else:
        from .batch_form_inspect import inspect_from_freshness as inspect
    with temporary_exact_extension(args.installed_root) as proof:
        print("EXTENSION_SYNCED:" + json.dumps(proof), flush=True)
        report = inspect(args.form_freshness)
        args.form_output.parent.mkdir(parents=True, exist_ok=True)
        args.form_output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("FORM_REPORT:" + json.dumps({k:v for k,v in report.items() if k != "rows"}), flush=True)
        for row in report["rows"]:
            print(json.dumps({k:v for k,v in row.items() if k != "form"}, ensure_ascii=True), flush=True)
        code = 2 if report["stop_reason"] else 0
    print("EXTENSION_RESTORED", flush=True)
    return code

if __name__ == "__main__":
    raise SystemExit(main())
