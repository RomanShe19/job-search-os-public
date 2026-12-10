from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from hh_retrieval.operational_runtime import load_canonical_partitions, operational_contract_ref

MAX_FILE_BYTES = 100_000_000
MAX_LINE_BYTES = 2_000_000
TABLE_FIELDS = {
    "epochs.jsonl": {"epoch_id", "state", "operational_contract_ref", "created_at"},
    "operations.jsonl": {"operation_id", "epoch_id", "retrieval_run_id", "state", "mode", "operational_contract_ref"},
    "retrieval_phase18_runs.jsonl": {"epoch_id", "epoch_state", "run_id", "state", "scope_revision", "strategy", "completed_at", "output_digest"},
    "retrieval_snapshots.jsonl": {"epoch_id", "epoch_state", "run_id", "query_id", "partition_id", "scope_revision", "query_fingerprint"},
    "retrieval_page_commits.jsonl": {"epoch_id", "epoch_state", "run_id", "query_id", "partition_id", "page_index"},
    "retrieval_checkpoints.jsonl": {"epoch_id", "epoch_state", "run_id", "query_id", "partition_id", "last_completed_page", "query_fingerprint"},
}


class ValidationError(Exception):
    """Safe fixed-message validation failure."""


def _safe_path(root: Path, name: Any) -> Path:
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValidationError("UNSAFE_PATH")
    rel = PurePosixPath(name)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise ValidationError("UNSAFE_PATH")
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise ValidationError("UNSAFE_PATH")
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise ValidationError("UNSAFE_PATH") from exc
    if not path.is_file():
        raise ValidationError("MISSING_FILE")
    return path


def _manifest(root: Path) -> tuple[dict[str, Any], dict[str, Path]]:
    if root.is_symlink() or not root.is_dir():
        raise ValidationError("UNSAFE_ROOT")
    path = _safe_path(root, "manifest.json")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValidationError("INVALID_MANIFEST") from exc
    required = {"schema_version", "generated_at", "historical_only", "field_allowlist_export", "jsonl_counts", "files"}
    if not isinstance(value, dict) or not required <= value.keys() or value["historical_only"] is not True or not isinstance(value["files"], list):
        raise ValidationError("INVALID_MANIFEST")
    paths: dict[str, Path] = {}
    for entry in value["files"]:
        if not isinstance(entry, dict) or not {"path", "bytes", "sha256"} <= entry.keys():
            raise ValidationError("INVALID_MANIFEST_ENTRY")
        name, size, expected = entry["path"], entry["bytes"], entry["sha256"]
        if not isinstance(name, str) or name in paths:
            raise ValidationError("INVALID_MANIFEST_ENTRY")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0 or size > MAX_FILE_BYTES:
            raise ValidationError("INVALID_MANIFEST_ENTRY")
        if not isinstance(expected, str) or len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
            raise ValidationError("INVALID_MANIFEST_ENTRY")
        target = _safe_path(root, name)
        digest, actual_size = hashlib.sha256(), 0
        with target.open("rb") as stream:
            while chunk := stream.read(65536):
                actual_size += len(chunk)
                if actual_size > MAX_FILE_BYTES:
                    raise ValidationError("FILE_TOO_LARGE")
                digest.update(chunk)
        if actual_size != size or digest.hexdigest() != expected:
            raise ValidationError("INTEGRITY_MISMATCH")
        paths[name] = target
    for filename in TABLE_FIELDS:
        if filename not in paths:
            raise ValidationError("REQUIRED_FILE_MISSING")
    return value, paths


def _records(path: Path, fields: set[str]) -> list[dict[str, Any]]:
    result = []
    with path.open("rb") as stream:
        for raw in stream:
            if len(raw) > MAX_LINE_BYTES:
                raise ValidationError("RECORD_TOO_LARGE")
            try:
                row = json.loads(raw)
            except (UnicodeError, ValueError) as exc:
                raise ValidationError("MALFORMED_JSONL") from exc
            if not isinstance(row, dict) or not fields <= row.keys():
                raise ValidationError("MALFORMED_RECORD")
            result.append(row)
    return result


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValidationError("INVALID_TIMESTAMP")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValidationError("INVALID_TIMESTAMP") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationError("INVALID_TIMESTAMP")
    return parsed


def validate(root: Path) -> dict[str, Any]:
    manifest, paths = _manifest(root)
    tables = {name: _records(paths[name], fields) for name, fields in TABLE_FIELDS.items()}
    partitions = load_canonical_partitions()
    expected = {(p.query_id, p.partition_id) for p in partitions}
    contract = operational_contract_ref(partitions)
    epochs = tables["epochs.jsonl"]
    operations = tables["operations.jsonl"]
    runs = tables["retrieval_phase18_runs.jsonl"]
    snapshots = tables["retrieval_snapshots.jsonl"]
    commits = tables["retrieval_page_commits.jsonl"]
    checkpoints = tables["retrieval_checkpoints.jsonl"]

    def unique(rows: list[dict[str, Any]], key: str) -> dict[Any, dict[str, Any]]:
        result = {}
        for row in rows:
            value = row[key]
            if not isinstance(value, str) or not value or value in result:
                raise ValidationError("DUPLICATE_OR_INVALID_KEY")
            result[value] = row
        return result

    epoch_map = unique(epochs, "epoch_id")
    unique(runs, "run_id")
    operation_map = unique(operations, "operation_id")
    operations_by_run: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for operation in operations:
        if operation["state"] not in {"RUNNING", "COMPLETE", "STOPPED_SAFE"}:
            raise ValidationError("INVALID_OPERATION_STATE")
        operations_by_run.setdefault((operation["epoch_id"], operation["retrieval_run_id"]), []).append(operation)
    candidates = []
    for run in runs:
        epoch = epoch_map.get(run["epoch_id"])
        if epoch is None or epoch["state"] != "TRUSTED" or run["epoch_state"] != "TRUSTED":
            continue
        if run["state"] != "INCREMENTAL_COMPLETE" or epoch["operational_contract_ref"] != contract:
            continue
        linked = [op for op in operations_by_run.get((run["epoch_id"], run["run_id"]), []) if op["state"] == "COMPLETE" and op["operational_contract_ref"] == contract]
        if len(linked) == 1:
            completed = _time(run["completed_at"])
            candidates.append((completed, run, epoch, linked[0]))
    candidates.sort(key=lambda item: item[0])
    chosen = candidates[-1] if candidates else None
    selected_id = chosen[1]["run_id"] if chosen else None
    selected_epoch = chosen[1]["epoch_id"] if chosen else None
    def selected(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if chosen is None:
            return []
        return [r for r in rows if r["run_id"] == selected_id and r["epoch_id"] == selected_epoch]

    snap, page, check = selected(snapshots), selected(commits), selected(checkpoints)
    snap_pairs = [(r["query_id"], r["partition_id"]) for r in snap]
    if any(not isinstance(q, str) or not isinstance(p, str) for q, p in snap_pairs):
        raise ValidationError("MALFORMED_PARTITION_KEY")
    if len(set(snap_pairs)) != len(snap_pairs):
        raise ValidationError("DUPLICATE_SNAPSHOT")
    actual = set(snap_pairs)
    missing_pairs = expected - actual
    extra_pairs = actual - expected
    page_keys = set()
    page_counts: Counter[tuple[str, str]] = Counter()
    for row in page:
        key = (row["query_id"], row["partition_id"], row["page_index"])
        if not isinstance(key[2], int) or isinstance(key[2], bool) or key in page_keys:
            raise ValidationError("DUPLICATE_OR_INVALID_PAGE")
        page_keys.add(key)
        page_counts[key[:2]] += 1
    check_map = {}
    for row in check:
        key = (row["query_id"], row["partition_id"])
        if key in check_map or not isinstance(row["last_completed_page"], int) or isinstance(row["last_completed_page"], bool):
            raise ValidationError("DUPLICATE_OR_INVALID_CHECKPOINT")
        check_map[key] = row
    snapshot_map = {(r["query_id"], r["partition_id"]): r for r in snap}
    if set(page_counts) - set(snapshot_map) or set(check_map) - set(snapshot_map):
        raise ValidationError("ORPHAN_PARTITION_RECORD")
    for pair, row in check_map.items():
        snapshot = snapshot_map[pair]
        if row["scope_revision"] != snapshot["scope_revision"] or row["query_fingerprint"] != snapshot["query_fingerprint"]:
            raise ValidationError("SNAPSHOT_CHECKPOINT_MISMATCH")
    for row in page:
        if (row["query_id"], row["partition_id"]) not in snapshot_map:
            raise ValidationError("ORPHAN_PARTITION_RECORD")
        if row["page_index"] < 0 or row["page_index"] > 9:
            raise ValidationError("INVALID_PAGE_INDEX")
    missing_pages = sum(len(set(range(10)) - {page for q, p, page in page_keys if (q, p) == pair}) for pair in expected & actual)
    bad_checkpoints = sum(pair not in check_map or check_map[pair]["last_completed_page"] != 9 for pair in expected & actual)
    linkage_ok = all(r["epoch_id"] in epoch_map and r["epoch_state"] == epoch_map[r["epoch_id"]]["state"] for group in (runs, snapshots, commits, checkpoints) for r in group)
    if chosen is not None:
        linkage_ok = linkage_ok and all(r["run_id"] == selected_id and r["epoch_id"] == selected_epoch for group in (snap, page, check) for r in group)
    coverage_pass = chosen is not None and not missing_pairs and not extra_pairs and not missing_pages and not bad_checkpoints and actual == expected
    linkage_pass = chosen is not None and linkage_ok and len(operation_map) == len(operations)
    return {
        "historical_only": True,
        "manifest_verified": True,
        "manifest_schema_version": manifest["schema_version"],
        "checks": {
            "schema": "PASS",
            "current_contract": "PASS" if chosen else "NOT_VERIFIED",
            "partition_coverage": "PASS" if coverage_pass else ("FAIL" if chosen else "NOT_VERIFIED"),
            "page_contiguity_0_through_9": "PASS" if chosen and missing_pages == 0 else ("FAIL" if chosen else "NOT_VERIFIED"),
            "checkpoint_9": "PASS" if chosen and bad_checkpoints == 0 else ("FAIL" if chosen else "NOT_VERIFIED"),
            "linkage": "PASS" if linkage_pass else ("FAIL" if chosen else "NOT_VERIFIED"),
            "query_fingerprints": "NOT_VERIFIED: requires run-specific materialized selector fingerprints",
            "phase18_output_digest": "NOT_VERIFIED: requires complete canonical observations and expectations",
            "activation_or_freshness": "NOT_VERIFIED",
        },
        "selection": {"available": chosen is not None, "trusted_matching_complete_run": chosen is not None},
        "coverage": {"snapshots": len(snap), "expected_pairs": len(expected), "actual_pairs": len(actual), "missing_pairs": len(missing_pairs), "extra_pairs": len(extra_pairs), "missing_pages": missing_pages, "invalid_checkpoints": bad_checkpoints},
        "overall": "HOLD",
        "historical_ids_are_provenance_only": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only offline historical HH export validation")
    parser.add_argument("--export-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = validate(args.export_dir)
    except Exception:
        report = {"overall": "HOLD", "error": "VALIDATION_FAILED", "historical_only": True}
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 2 if report["overall"] == "HOLD" else 0


if __name__ == "__main__":
    sys.exit(main())
