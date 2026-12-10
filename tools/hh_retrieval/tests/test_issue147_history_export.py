from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import validate_issue147_history as validator


@pytest.fixture
def canonical(monkeypatch: pytest.MonkeyPatch) -> tuple[tuple[object, ...], str]:
    partitions = tuple(type("P", (), {"query_id": f"q{i}", "partition_id": f"p{i}", "max_page": 9})() for i in range(36))
    monkeypatch.setattr(validator, "load_canonical_partitions", lambda: partitions)
    monkeypatch.setattr(validator, "operational_contract_ref", lambda _: "sha256:" + "a" * 64)
    return partitions, "sha256:" + "a" * 64


def build_export(root: Path, tables: dict[str, list[dict[str, object]]]) -> Path:
    files = []
    for name, rows in tables.items():
        payload = b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        (root / name).write_bytes(payload)
        files.append({"path": name, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})
    manifest = {"schema_version": 1, "generated_at": "synthetic", "historical_only": True, "field_allowlist_export": [], "jsonl_counts": {}, "files": files}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def fixture_tables(contract: str, state: str = "INCREMENTAL_COMPLETE") -> dict[str, list[dict[str, object]]]:
    epoch = {"epoch_id": "e1", "state": "TRUSTED", "operational_contract_ref": contract, "created_at": "2026-01-01T00:00:00Z"}
    operation = {"operation_id": "o1", "epoch_id": "e1", "retrieval_run_id": "r1", "state": "COMPLETE", "mode": "ROUTINE", "operational_contract_ref": contract, "output_digest": "sha256:" + "b" * 64}
    run = {"epoch_id": "e1", "epoch_state": "TRUSTED", "run_id": "r1", "state": state, "scope_revision": "hh-operator-v1", "strategy": "routine", "completed_at": "2026-09-25T11:17:33.788736Z", "output_digest": "sha256:" + "b" * 64}
    snapshots, commits, checkpoints = [], [], []
    for i in range(36):
        q, p = f"q{i}", f"p{i}"
        snapshots.append({"epoch_id": "e1", "epoch_state": "TRUSTED", "created_at": "2026-01-01T00:00:00Z", "partition_id": p, "query_fingerprint": f"fp{i}", "query_id": q, "run_id": "r1", "scope_revision": "hh-operator-v1"})
        for page in range(10):
            commits.append({"epoch_id": "e1", "epoch_state": "TRUSTED", "run_id": "r1", "query_id": q, "partition_id": p, "page_index": page})
        checkpoints.append({"epoch_id": "e1", "epoch_state": "TRUSTED", "run_id": "r1", "query_id": q, "partition_id": p, "scope_revision": "hh-operator-v1", "query_fingerprint": f"fp{i}", "last_completed_page": 9})
    return {"epochs.jsonl": [epoch], "operations.jsonl": [operation], "retrieval_phase18_runs.jsonl": [run], "retrieval_snapshots.jsonl": snapshots, "retrieval_page_commits.jsonl": commits, "retrieval_checkpoints.jsonl": checkpoints}


def test_exact_contract_coverage_pass_but_not_acceptance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hh_retrieval.operational_runtime import load_canonical_partitions, operational_contract_ref
    monkeypatch.setattr(validator, "load_canonical_partitions", load_canonical_partitions)
    monkeypatch.setattr(validator, "operational_contract_ref", operational_contract_ref)
    partitions = load_canonical_partitions()
    tables = fixture_tables(operational_contract_ref(partitions))
    for i, partition in enumerate(partitions):
        tables["retrieval_snapshots.jsonl"][i]["query_id"] = partition.query_id
        tables["retrieval_snapshots.jsonl"][i]["partition_id"] = partition.partition_id
        tables["retrieval_checkpoints.jsonl"][i]["query_id"] = partition.query_id
        tables["retrieval_checkpoints.jsonl"][i]["partition_id"] = partition.partition_id
        for row in tables["retrieval_page_commits.jsonl"][i * 10:(i + 1) * 10]:
            row["query_id"], row["partition_id"] = partition.query_id, partition.partition_id
    result = validator.validate(build_export(tmp_path, tables))
    assert result["checks"]["partition_coverage"] == "PASS"
    assert result["checks"]["page_contiguity_0_through_9"] == "PASS"
    assert result["checks"]["checkpoint_9"] == "PASS"
    assert result["overall"] == "HOLD"


def test_fixture_contract_coverage_pass_but_not_acceptance(tmp_path: Path, canonical: object) -> None:
    _, contract = canonical
    result = validator.validate(build_export(tmp_path, fixture_tables(contract)))
    assert result["checks"]["partition_coverage"] == "PASS"
    assert result["checks"]["page_contiguity_0_through_9"] == "PASS"
    assert result["checks"]["checkpoint_9"] == "PASS"
    assert result["checks"]["phase18_output_digest"].startswith("NOT_VERIFIED")
    assert result["overall"] == "HOLD"


def test_same_count_changed_canonical_pair_fails(tmp_path: Path, canonical: object) -> None:
    _, contract = canonical
    tables = fixture_tables(contract)
    row = tables["retrieval_snapshots.jsonl"][0]
    row["query_id"] = "wrong-query"
    for commit in tables["retrieval_page_commits.jsonl"][:10]:
        commit["query_id"] = "wrong-query"
    tables["retrieval_checkpoints.jsonl"][0]["query_id"] = "wrong-query"
    result = validator.validate(build_export(tmp_path, tables))
    assert result["coverage"]["actual_pairs"] == 36
    assert result["coverage"]["missing_pairs"] == 1
    assert result["checks"]["partition_coverage"] == "FAIL"


def test_unrelated_tables_ignored_and_staging_run_not_selected(tmp_path: Path, canonical: object) -> None:
    _, contract = canonical
    tables = fixture_tables(contract, state="STAGING")
    tables["qualification_runs.jsonl"] = [{"run_id": "fake", "state": "COMPLETE", "title": "secret"}]
    result = validator.validate(build_export(tmp_path, tables))
    assert result["selection"]["available"] is False
    assert "secret" not in json.dumps(result)


def test_duplicate_page_and_checkpoint_rejected(tmp_path: Path, canonical: object) -> None:
    _, contract = canonical
    tables = fixture_tables(contract)
    tables["retrieval_page_commits.jsonl"].append(tables["retrieval_page_commits.jsonl"][0])
    with pytest.raises(validator.ValidationError, match="DUPLICATE_OR_INVALID_PAGE"):
        validator.validate(build_export(tmp_path, tables))
    tables = fixture_tables(contract)
    tables["retrieval_checkpoints.jsonl"].append(tables["retrieval_checkpoints.jsonl"][0])
    with pytest.raises(validator.ValidationError, match="DUPLICATE_OR_INVALID_CHECKPOINT"):
        validator.validate(build_export(tmp_path, tables))


def test_legitimate_operation_digest_omissions_are_optional(tmp_path: Path, canonical: object) -> None:
    _, contract = canonical
    tables = fixture_tables(contract)
    del tables["operations.jsonl"][0]["output_digest"]
    tables["operations.jsonl"].append({"operation_id": "o2", "epoch_id": "e1", "retrieval_run_id": "r2", "state": "STOPPED_SAFE", "mode": "ROUTINE", "operational_contract_ref": contract})
    result = validator.validate(build_export(tmp_path, tables))
    assert result["selection"]["available"] is True
    assert result["checks"]["linkage"] == "PASS"


def test_orphan_fingerprint_and_out_of_range_page_rejected(tmp_path: Path, canonical: object) -> None:
    _, contract = canonical
    tables = fixture_tables(contract)
    tables["retrieval_page_commits.jsonl"][0]["partition_id"] = "orphan"
    with pytest.raises(validator.ValidationError, match="ORPHAN_PARTITION_RECORD"):
        validator.validate(build_export(tmp_path, tables))
    tables = fixture_tables(contract)
    tables["retrieval_checkpoints.jsonl"][0]["query_fingerprint"] = "wrong"
    with pytest.raises(validator.ValidationError, match="SNAPSHOT_CHECKPOINT_MISMATCH"):
        validator.validate(build_export(tmp_path, tables))
    tables = fixture_tables(contract)
    tables["retrieval_page_commits.jsonl"][0]["page_index"] = 10
    with pytest.raises(validator.ValidationError, match="INVALID_PAGE_INDEX"):
        validator.validate(build_export(tmp_path, tables))


def test_symlink_and_malformed_manifest_metadata_fail_closed(tmp_path: Path, canonical: object) -> None:
    _, contract = canonical
    root = build_export(tmp_path, fixture_tables(contract))
    (root / "link.jsonl").symlink_to(root / "epochs.jsonl")
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["files"].append({"path": ["secret"], "bytes": 1, "sha256": "0" * 64})
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(validator.ValidationError):
        validator.validate(root)


def test_cli_error_redacts_path_and_raw_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "manifest.json").write_text('{"secret":"private"}')
    monkeypatch.setattr(sys, "argv", ["validate", "--export-dir", str(tmp_path)])
    assert validator.main() == 2
    output = capsys.readouterr().out
    assert "private" not in output and str(tmp_path) not in output


def test_wrong_alias_schema_is_rejected(tmp_path: Path, canonical: object) -> None:
    _, contract = canonical
    tables = fixture_tables(contract)
    tables["epochs.jsonl"] = [{"epoch_id": "e1", "epoch_state": "TRUSTED", "operational_contract_ref": contract, "created_at": "2026-01-01T00:00:00Z"}]
    with pytest.raises(validator.ValidationError, match="MALFORMED_RECORD"):
        validator.validate(build_export(tmp_path, tables))
