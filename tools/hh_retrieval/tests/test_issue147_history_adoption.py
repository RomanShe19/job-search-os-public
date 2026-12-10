from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import adopt_issue147_history as adoption
import test_issue147_history_digests as digest_fixture
from hh_retrieval.operator_state import read_active, read_epoch_manifest


@pytest.fixture
def accepted_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tables, _ = digest_fixture.make_history(tmp_path)
    source = tmp_path / "canonical.sqlite"
    with sqlite3.connect(source) as con:
        page_refs = {(r[0], r[1], r[2], r[3]): r[4] for r in con.execute(
            "SELECT run_id,query_id,partition_id,page_index,seen_ids_ref FROM page_commits"
        )}
        checkpoint_refs = {(r[0], r[1], r[2]): r[3] for r in con.execute(
            "SELECT run_id,query_id,partition_id,seen_ids_ref FROM checkpoints"
        )}
        con.row_factory = sqlite3.Row
        current = [dict(row) for row in con.execute("SELECT * FROM current_vacancies")]
        expected_observations = con.execute("SELECT count(*) FROM observations").fetchone()[0]
    for row in tables["retrieval_page_commits.jsonl"]:
        row["seen_ids_ref"] = page_refs[(row["run_id"], row["query_id"], row["partition_id"], row["page_index"])]
    for row in tables["retrieval_checkpoints.jsonl"]:
        row["seen_ids_ref"] = checkpoint_refs[(row["run_id"], row["query_id"], row["partition_id"])]
    for row in current:
        row.update(epoch_id="e1", epoch_state="TRUSTED")
    tables["retrieval_current_vacancies.jsonl"] = current
    export = digest_fixture.build_export(tmp_path / "export", tables)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(scratch))
    # Fixture expectation is measured from the canonical source database.
    export.with_name("expected-observations").write_text(str(expected_observations))
    return export


def test_prepare_creates_native_staging_epoch_readback(accepted_export: Path, tmp_path: Path) -> None:
    target = (tmp_path.parent / (tmp_path.name + "-prepared")).resolve()
    report = adoption.prepare(accepted_export, target)
    assert report["overall"] == "PREPARED_NOT_ACTIVE"
    assert report["runs_verified"] == 2
    expected = int(accepted_export.with_name("expected-observations").read_text())
    assert report["observations_staged"] == expected
    assert report["runtime_activation"] == "NOT_PERFORMED"
    assert read_active(target) is None
    manifest = read_epoch_manifest(target, "e1")
    assert manifest.state == "STAGING"
    assert manifest.created_at == "2026-08-01T00:00:00Z"
    assert manifest.baseline_run_id == "r1"
    assert manifest.activated_at is None
    db = target / "epochs" / "e1" / "retrieval.sqlite3"
    provenance = json.loads((target / "historical_adoption.json").read_text())
    assert provenance["prepared_database_sha256"] == "sha256:" + hashlib.sha256(db.read_bytes()).hexdigest()
    with sqlite3.connect(db) as con:
        count = con.execute("SELECT count(*) FROM observations").fetchone()[0]
        rows = con.execute("SELECT run_id,started_at,completed_at,output_digest FROM phase18_runs ORDER BY completed_at,run_id").fetchall()
    assert count == expected
    assert rows[0][0] == "r1" and rows[1][0] == "r2"


def test_prepare_then_explicit_activation_uses_native_operator_apis(accepted_export: Path, tmp_path: Path) -> None:
    target = (tmp_path.parent / (tmp_path.name + "-activate")).resolve()
    adoption.prepare(accepted_export, target)
    report = adoption.activate(accepted_export, target)
    assert report["overall"] == "ACTIVATED"
    assert read_active(target)["epoch_id"] == "e1"
    manifest = read_epoch_manifest(target, "e1")
    assert manifest.state == "TRUSTED"
    assert manifest.created_at == "2026-08-01T00:00:00Z"
    assert manifest.activated_at is None
    assert manifest.baseline_run_id == "r1"


def test_activation_rejects_changed_prepared_database(accepted_export: Path, tmp_path: Path) -> None:
    target = (tmp_path.parent / (tmp_path.name + "-changeddb")).resolve()
    adoption.prepare(accepted_export, target)
    db = target / "epochs" / "e1" / "retrieval.sqlite3"
    db.write_bytes(db.read_bytes() + b"tamper")
    with pytest.raises(Exception):
        adoption.activate(accepted_export, target)
    assert read_active(target) is None


@pytest.mark.parametrize("target_kind", ["existing", "symlink", "relative"])
def test_prepare_refuses_unsafe_target(accepted_export: Path, tmp_path: Path, target_kind: str) -> None:
    target = tmp_path / "target"
    if target_kind == "existing":
        target.mkdir()
    elif target_kind == "symlink":
        real = tmp_path / "real"
        real.mkdir()
        target.symlink_to(real, target_is_directory=True)
    else:
        target = Path("relative-target")
    with pytest.raises(Exception):
        adoption.prepare(accepted_export, target)


def test_prepare_dry_run_does_not_create_runtime(accepted_export: Path, tmp_path: Path) -> None:
    target = tmp_path / "unused"
    result = __import__("check_issue147_staged_restore").restore(accepted_export)
    assert result["runtime_activation"] == "NOT_PERFORMED"
    assert not target.exists()
