from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    import check_issue147_staged_restore as staged
    import validate_issue147_history as structure
except ModuleNotFoundError:
    from tools.hh_retrieval.scripts import check_issue147_staged_restore as staged
    from tools.hh_retrieval.scripts import validate_issue147_history as structure
from hh_retrieval.operator_models import EpochManifest
from hh_retrieval.operator_state import (
    OperatorLock,
    create_epoch,
    epoch_store_path,
    read_active,
    read_epoch_manifest,
    validate_id,
    write_active,
    write_epoch_manifest,
)


def _safe_target(target: Path, export: Path, *, allow_existing: bool = False) -> Path:
    raw = target.expanduser()
    if not raw.is_absolute():
        raise structure.ValidationError("UNSAFE_TARGET_PATH")
    cursor = Path(raw.anchor)
    for part in raw.parts[1:]:
        cursor /= part
        if cursor.is_symlink():
            raise structure.ValidationError("UNSAFE_TARGET_PATH")
    resolved = raw.resolve(strict=False)
    if resolved == export or resolved in export.parents or export in resolved.parents:
        raise structure.ValidationError("TARGET_EXPORT_OVERLAP")
    existing = resolved
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    git = subprocess.run(["git", "-C", str(existing), "rev-parse", "--show-toplevel"], capture_output=True, check=False)
    if git.returncode == 0:
        raise structure.ValidationError("TARGET_INSIDE_GIT_CHECKOUT")
    if resolved.exists() and not allow_existing:
        raise structure.ValidationError("TARGET_ALREADY_EXISTS")
    return resolved


def _native_manifest(metadata: dict[str, Any], *, state: str) -> EpochManifest:
    epoch = metadata["epoch"]
    epoch_id = validate_id(epoch["epoch_id"], "epoch_id")
    return EpochManifest(
        schema_version=1,
        epoch_id=epoch_id,
        state=state,
        operational_contract_ref=metadata["contract_ref"],
        created_at=epoch["created_at"],
        activated_at=epoch.get("activated_at"),
        baseline_run_id=epoch["baseline_run_id"],
        baseline_output_digest=epoch["baseline_output_digest"],
    )


def _db_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _check_db(path: Path, metadata: dict[str, Any]) -> None:
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as con:
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise structure.ValidationError("PREPARED_DATABASE_INTEGRITY_FAILED")
        rows = con.execute("SELECT run_id,started_at,completed_at,output_digest FROM phase18_runs ORDER BY completed_at,run_id").fetchall()
        expected = [(r["run_id"], r["started_at"], r["completed_at"], r["output_digest"]) for r in metadata["runs"]]
        if rows != expected:
            raise structure.ValidationError("PREPARED_DATABASE_RUN_READBACK_MISMATCH")
        if con.execute("SELECT count(*) FROM observations").fetchone()[0] <= 0:
            raise structure.ValidationError("PREPARED_DATABASE_OBSERVATION_READBACK_MISMATCH")


def prepare(export: Path, target: Path) -> dict[str, Any]:
    source = export.resolve(strict=True)
    dest = _safe_target(target, source)
    manifest_sha = "sha256:" + hashlib.sha256((source / "manifest.json").read_bytes()).hexdigest()
    created = False

    def copy_verified(db: Path, metadata: dict[str, Any]) -> None:
        nonlocal created
        eid = validate_id(metadata["epoch"]["epoch_id"], "epoch_id")
        dest.mkdir(mode=0o700, parents=True, exist_ok=False)
        created = True
        os.chmod(dest, 0o700)
        create_epoch(dest, eid)
        target_db = epoch_store_path(dest, eid)
        shutil.copyfile(db, target_db)
        os.chmod(target_db, 0o600)
        with target_db.open("rb") as handle:
            os.fsync(handle.fileno())
        _check_db(target_db, metadata)
        native = _native_manifest(metadata, state="STAGING")
        write_epoch_manifest(dest, native)
        provenance = {
            "source_kind": "HISTORICAL",
            "source_manifest_sha256": manifest_sha,
            "prepared_database_sha256": _db_hash(target_db),
            "epoch_id": eid,
            "run_ids": [r["run_id"] for r in metadata["runs"]],
            "excluded_runs": metadata.get("excluded_runs", 0),
            "contract_ref": metadata["contract_ref"],
            "activation": "NOT_PERFORMED",
        }
        encoded = (json.dumps(provenance, sort_keys=True, separators=(",", ":")) + "\n").encode()
        with (dest / "historical_adoption.json").open("xb") as out:
            os.chmod(dest / "historical_adoption.json", 0o600)
            out.write(encoded)
            out.flush()
            os.fsync(out.fileno())
        if json.loads((dest / "historical_adoption.json").read_text()) != provenance:
            raise structure.ValidationError("PREPARED_READBACK_FAILED")
        if read_active(dest) is not None:
            raise structure.ValidationError("UNEXPECTED_ACTIVE_STATE")

    report = staged.restore(source, verified_copy=copy_verified)
    if not created:
        raise structure.ValidationError("PREPARED_COPY_NOT_CREATED")
    return {
        "overall": "PREPARED_NOT_ACTIVE", "runs_verified": report["runs_verified"],
        "observations_staged": report["observations_staged"], "excluded_runs": report["excluded_runs"],
        "excluded_runs_disposition": "PRESERVED_IN_IMMUTABLE_SOURCE_EXPORT_NOT_ADOPTED",
        "source_manifest_sha256": manifest_sha,
        "prepared_database_sha256": json.loads((dest / "historical_adoption.json").read_text())["prepared_database_sha256"],
        "target": str(dest), "runtime_activation": "NOT_PERFORMED",
        "window_gap": "30-day requirement versus routine calculated 25-day window remains unresolved; no timestamps or policy changed.",
    }


def activate(export: Path, target: Path) -> dict[str, Any]:
    source = export.resolve(strict=True)
    root = _safe_target(target, source, allow_existing=True)
    if not root.is_dir() or root.is_symlink():
        raise structure.ValidationError("PREPARED_ROOT_INVALID")
    manifest_file = root / "historical_adoption.json"
    if not manifest_file.is_file() or manifest_file.is_symlink():
        raise structure.ValidationError("PREPARED_PROVENANCE_MISSING")
    provenance = json.loads(manifest_file.read_text(encoding="utf-8"))
    if provenance.get("activation") != "NOT_PERFORMED" or provenance.get("source_kind") != "HISTORICAL":
        raise structure.ValidationError("PREPARED_PROVENANCE_INVALID")
    fresh_manifest_sha = "sha256:" + hashlib.sha256((source / "manifest.json").read_bytes()).hexdigest()
    if provenance.get("source_manifest_sha256") != fresh_manifest_sha:
        raise structure.ValidationError("SOURCE_MANIFEST_BINDING_MISMATCH")
    fresh: dict[str, Any] = {}
    def capture(db: Path, metadata: dict[str, Any]) -> None:
        fresh.update(metadata)
    validation = staged.restore(source, verified_copy=capture)
    eid = validate_id(str(provenance.get("epoch_id")), "epoch_id")
    db_path = epoch_store_path(root, eid)
    if not db_path.is_file() or db_path.is_symlink():
        raise structure.ValidationError("PREPARED_DATABASE_MISSING")
    if _db_hash(db_path) != provenance.get("prepared_database_sha256"):
        raise structure.ValidationError("PREPARED_DATABASE_BINDING_MISMATCH")
    _check_db(db_path, fresh)
    with OperatorLock(root):
        if read_active(root) is not None:
            raise structure.ValidationError("ACTIVE_EPOCH_ALREADY_EXISTS")
        pending = list((root / "operations").glob("*/operation.json")) if (root / "operations").exists() else []
        if pending:
            raise structure.ValidationError("PENDING_OPERATIONS_EXIST")
        epoch = read_epoch_manifest(root, eid)
        if epoch.state != "STAGING" or epoch.operational_contract_ref != fresh["contract_ref"]:
            raise structure.ValidationError("PREPARED_EPOCH_MANIFEST_MISMATCH")
        trusted = _native_manifest(fresh, state="TRUSTED")
        write_epoch_manifest(root, trusted)
        if read_epoch_manifest(root, eid) != trusted:
            raise structure.ValidationError("EPOCH_READBACK_FAILED")
        write_active(root, epoch_id=eid, operational_contract_ref=trusted.operational_contract_ref)
        active = read_active(root)
        if active != {"schema_version": 1, "epoch_id": eid, "operational_contract_ref": trusted.operational_contract_ref}:
            raise structure.ValidationError("ACTIVE_READBACK_FAILED")
    return {"overall": "ACTIVATED", "runtime_activation": "PERFORMED_EXPLICITLY", "runs_verified": validation["runs_verified"], "epoch_id": eid}


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate, prepare, or explicitly activate verified historical HH data")
    parser.add_argument("--export-dir", type=Path, required=True)
    parser.add_argument("--target-root", type=Path, required=True)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--activate", action="store_true")
    args = parser.parse_args()
    try:
        if args.prepare and args.activate:
            raise structure.ValidationError("PREPARE_AND_ACTIVATE_ARE_MUTUALLY_EXCLUSIVE")
        result = prepare(args.export_dir, args.target_root) if args.prepare else activate(args.export_dir, args.target_root) if args.activate else staged.restore(args.export_dir)
        if not args.prepare and not args.activate:
            result["mode"] = "DRY_RUN"
    except Exception as exc:
        report = {"overall": "HOLD", "error": str(exc) if isinstance(exc, structure.ValidationError) else "ADOPTION_FAILED"}
        print(json.dumps(report, sort_keys=True, separators=(",", ":")))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
