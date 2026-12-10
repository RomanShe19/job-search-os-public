from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile

from pathlib import Path
from typing import Any

try:
    import prove_issue147_history_digests as proof
    import validate_issue147_history as structure
except ModuleNotFoundError:
    from tools.hh_retrieval.scripts import prove_issue147_history_digests as proof
    from tools.hh_retrieval.scripts import validate_issue147_history as structure
from hh_retrieval.operational_runtime import load_canonical_partitions
from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase18 import (
    IncrementalPartitionExpectation,
    Phase18IncrementalStore,
)

_EXTRA_FIELDS = {
    "retrieval_page_commits.jsonl": {
        "epoch_id", "epoch_state", "run_id", "query_id", "partition_id",
        "page_index", "card_count", "committed_at",
    },
    "retrieval_checkpoints.jsonl": {
        "epoch_id", "epoch_state", "run_id", "query_id", "partition_id",
        "scope_revision", "query_fingerprint", "last_completed_page", "updated_at",
    },
    "retrieval_current_vacancies.jsonl": {
        "epoch_id", "epoch_state", "vacancy_id", "source_run_id", "source_query_id",
        "source_partition_id", "observed_at", "title", "company_name", "company_id",
        "area", "exact_url", "work_format", "salary", "published_at", "updated_at",
        "source_query_ids", "transport",
    },
}


def _read(path: Path, fields: set[str]) -> list[dict[str, Any]]:
    return structure._records(path, fields)


def restore(
    export: Path,
    *,
    temp_parent: Path | None = None,
    verified_copy: Any | None = None,
) -> dict[str, Any]:
    proof_report = proof.safe_report(export)
    if proof_report.get("overall") != "SAFE_FOR_OFFLINE_REVIEW_ONLY":
        raise structure.ValidationError("OFFLINE_PROOF_NOT_PASS")
    manifest, paths = structure._manifest(export)
    base = structure.validate(export)
    required = ("schema", "current_contract", "partition_coverage", "page_contiguity_0_through_9", "checkpoint_9", "linkage")
    if any(base["checks"].get(item) != "PASS" for item in required):
        raise structure.ValidationError("STRUCTURE_PROOF_NOT_PASS")
    configured = os.environ.get("TMPDIR") if temp_parent is None else None
    parent_arg = Path(configured) if configured else temp_parent
    if parent_arg is None:
        raise structure.ValidationError("TMPDIR_REQUIRED")
    if parent_arg.is_symlink() or not parent_arg.is_dir():
        raise structure.ValidationError("UNSAFE_TMPDIR")
    parent = parent_arg.resolve(strict=True)
    export_path = export.resolve(strict=True)
    if parent == export_path or parent in export_path.parents or export_path in parent.parents:
        raise structure.ValidationError("TMPDIR_EXPORT_OVERLAP")
    git = __import__("subprocess").run(["git", "-C", str(parent), "rev-parse", "--show-toplevel"], capture_output=True, check=False)
    if git.returncode == 0:
        raise structure.ValidationError("TMPDIR_INSIDE_GIT_CHECKOUT")
    try:
        tables = {name: proof.load_rows(export, name, paths) for name in proof.FIELDS}
        extras = {name: _read(paths[name], fields) for name, fields in _EXTRA_FIELDS.items() if name in paths}
        for name in ("retrieval_page_commits.jsonl", "retrieval_checkpoints.jsonl"):
            if name not in extras:
                raise structure.ValidationError("REQUIRED_CANONICAL_LEDGER_MISSING")
        runs = tables[proof.RUNS]
        epochs = tables["epochs.jsonl"]
        operations = tables["operations.jsonl"]

        partitions = load_canonical_partitions()
        from hh_retrieval.operational_runtime import operational_contract_ref
        contract = operational_contract_ref(partitions)
        epoch_map = {e["epoch_id"]: e for e in epochs}
        operations = tables["operations.jsonl"]
        eligible = [r for r in runs if r["state"] == "INCREMENTAL_COMPLETE"
                    and r["epoch_state"] == "TRUSTED"
                    and epoch_map.get(r["epoch_id"], {}).get("state") == "TRUSTED"
                    and epoch_map.get(r["epoch_id"], {}).get("operational_contract_ref") == contract
                    and len([o for o in operations if o.get("epoch_id") == r["epoch_id"]
                             and o.get("retrieval_run_id") == r["run_id"] and o.get("state") == "COMPLETE"
                             and o.get("operational_contract_ref") == contract]) == 1]
        selected_epochs = {r["epoch_id"] for r in eligible}
        if len(selected_epochs) != 1:
            raise structure.ValidationError("AMBIGUOUS_MATCHING_EPOCHS")
        epoch_id = next(iter(selected_epochs))
        chain = [r for r in eligible if r["epoch_id"] == epoch_id]
        if len(chain) != len([r for r in runs if r["epoch_id"] == epoch_id]):
            raise structure.ValidationError("PARTIAL_EPOCH_OR_UNSUPPORTED_RUN")
        chain.sort(key=lambda r: (proof.parse_time(r["completed_at"]), r["run_id"]))
        epoch = next(e for e in epochs if e["epoch_id"] == epoch_id)
        if chain[0]["run_id"] != epoch.get("baseline_run_id") or chain[0]["output_digest"] != epoch.get("baseline_output_digest"):
            raise structure.ValidationError("BASELINE_LINK_MISMATCH")
        op_for = {}
        for run in chain:
            matching = [o for o in operations if o["epoch_id"] == epoch_id and o["retrieval_run_id"] == run["run_id"] and o["state"] == "COMPLETE"]
            if len(matching) != 1:
                raise structure.ValidationError("OPERATION_LINK_MISMATCH")
            op_for[run["run_id"]] = matching[0]
        expected = tuple(IncrementalPartitionExpectation(p.query_id, p.partition_id, p.max_page) for p in partitions)
        pairs = {(p.query_id, p.partition_id) for p in partitions}
        snapshots, observations = tables["retrieval_snapshots.jsonl"], tables[proof.OBS]
        commits, checkpoints = extras["retrieval_page_commits.jsonl"], extras["retrieval_checkpoints.jsonl"]
        selected_ids = {r["run_id"] for r in chain}
        if any("seen_ids_ref" not in c for c in commits if c["epoch_id"] == epoch_id and c["run_id"] in selected_ids):
            raise structure.ValidationError("MISSING_HISTORICAL_PAGE_SEEN_IDS_REF")
        stage = Path(tempfile.mkdtemp(prefix="issue147-stage-", dir=parent))
        os.chmod(stage, 0o700)
        db_path = stage / "canonical.sqlite"
        db_path.touch(mode=0o600, exist_ok=False)
        os.chmod(db_path, 0o600)
        retrieval = SQLiteRetrievalStore(db_path)
        phase18 = Phase18IncrementalStore(retrieval)
        with sqlite3.connect(db_path) as con:
            con.execute("PRAGMA foreign_keys=ON")
            for run in chain:
                rid = run["run_id"]
                rs = [s for s in snapshots if s["epoch_id"] == epoch_id and s["run_id"] == rid]
                if len(rs) != len(pairs) or {(s["query_id"],s["partition_id"]) for s in rs} != pairs:
                    raise structure.ValidationError("SNAPSHOT_SET_MISMATCH")
                for s in rs:
                    if "created_at" not in s:
                        raise structure.ValidationError("SNAPSHOT_CREATED_AT_MISSING")
                    con.execute("INSERT INTO snapshots VALUES (?,?,?,?,?,?)", (rid,s["query_id"],s["partition_id"],s["scope_revision"],s["query_fingerprint"],s["created_at"]))
                ro = [o for o in observations if o["epoch_id"] == epoch_id and o["run_id"] == rid]
                for o in ro:
                    if not isinstance(o["source_query_ids"], str):
                        raise structure.ValidationError("SOURCE_QUERY_IDS_NOT_LITERAL_JSON")
                    json.loads(o["source_query_ids"])
                    con.execute("INSERT INTO observations(run_id,query_id,partition_id,observed_at,vacancy_id,title,company_name,company_id,area,exact_url,work_format,salary,published_at,updated_at,source_query_ids,transport) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (rid, *(o[k] for k in ("query_id","partition_id","observed_at","vacancy_id","title","company_name","company_id","area","exact_url","work_format","salary","published_at","updated_at","source_query_ids","transport"))))
                rc = [c for c in commits if c["epoch_id"] == epoch_id and c["run_id"] == rid]
                rk = [c for c in checkpoints if c["epoch_id"] == epoch_id and c["run_id"] == rid]
                if len(rc) != len(pairs)*10 or len(rk) != len(pairs):
                    raise structure.ValidationError("PAGE_OR_CHECKPOINT_COUNT_MISMATCH")
                for p in partitions:
                    pc = sorted((c for c in rc if c["query_id"]==p.query_id and c["partition_id"]==p.partition_id),key=lambda c:c["page_index"])
                    ck = [c for c in rk if c["query_id"]==p.query_id and c["partition_id"]==p.partition_id]
                    if [c["page_index"] for c in pc] != list(range(10)) or len(ck)!=1 or ck[0]["last_completed_page"]!=9:
                        raise structure.ValidationError("PAGE_OR_CHECKPOINT_MISMATCH")
                    ids=[o["vacancy_id"] for o in ro if o["query_id"]==p.query_id and o["partition_id"]==p.partition_id]
                    if ck[0]["scope_revision"] != next(s["scope_revision"] for s in rs if s["query_id"]==p.query_id and s["partition_id"]==p.partition_id) or ck[0]["query_fingerprint"] != next(s["query_fingerprint"] for s in rs if s["query_id"]==p.query_id and s["partition_id"]==p.partition_id):
                        raise structure.ValidationError("SNAPSHOT_CHECKPOINT_MISMATCH")
                    checkpoint_ref = ck[0].get("seen_ids_ref")
                    if not checkpoint_ref:
                        raise structure.ValidationError("MISSING_CHECKPOINT_SEEN_IDS_REF")
                    if any(not isinstance(c.get("seen_ids_ref"), str) or len(c["seen_ids_ref"]) != 71 or not c["seen_ids_ref"].startswith("sha256:") for c in pc):
                        raise structure.ValidationError("INVALID_PAGE_SEEN_IDS_REF")
                    for c in pc:
                        # Original page references are provenance and may not be reconstructed.
                        con.execute("INSERT INTO page_commits VALUES (?,?,?,?,?,?,?)",(rid,p.query_id,p.partition_id,c["page_index"],c["card_count"],c["seen_ids_ref"],c["committed_at"]))
                    con.execute("INSERT INTO checkpoints VALUES (?,?,?,?,?,?,?,?)",(rid,p.query_id,p.partition_id,ck[0]["scope_revision"],ck[0]["query_fingerprint"],9,checkpoint_ref,ck[0]["updated_at"]))
                con.commit()
                for p in partitions:
                    pc = sorted((c for c in rc if c["query_id"]==p.query_id and c["partition_id"]==p.partition_id),key=lambda c:c["page_index"])
                    computed = retrieval.seen_ids_ref(run_id=rid, query_id=p.query_id, partition_id=p.partition_id)
                    partition_checkpoint = [c for c in rk if c["query_id"] == p.query_id and c["partition_id"] == p.partition_id]
                    if pc[-1]["seen_ids_ref"] != computed or partition_checkpoint[0]["seen_ids_ref"] != computed:
                        raise structure.ValidationError("SEEN_IDS_REF_MISMATCH")
                window = phase18.begin_run(run_id=rid,scope_revision=run["scope_revision"],started_at=proof.parse_time(run["started_at"]),overlap_days=run["overlap_days"],baseline_days=run["baseline_days"],max_recency_days=run["max_recency_days"])
                prior = run.get("previous_completed_at")
                if (window.previous_completed_at.isoformat().replace("+00:00","Z") if window.previous_completed_at else None) != prior:
                    raise structure.ValidationError("PRIOR_LINK_MISMATCH")
                result=phase18.finalize_run(run_id=rid,expected_partitions=expected,completed_at=proof.parse_time(run["completed_at"]))
                keys=("new_count","changed_count","unchanged_count","candidate_count","current_unique_id_count","duplicate_observation_count")
                if result.output_digest != run["output_digest"] or any(getattr(result,k)!=run[k] for k in keys):
                    raise structure.ValidationError("CANONICAL_READBACK_MISMATCH")
        # Reconstruct Phase 5 current projection using its observed_at >= tie rule.
        with sqlite3.connect(db_path) as con:
            exported_current = [r for r in extras.get("retrieval_current_vacancies.jsonl", []) if r["epoch_id"] == epoch_id]
            winners: dict[str, dict[str, Any]] = {}
            for row in observations:
                if row["epoch_id"] != epoch_id or row["run_id"] not in selected_ids:
                    continue
                prior = winners.get(row["vacancy_id"])
                if prior is None or row["observed_at"] >= prior["observed_at"]:
                    winners[row["vacancy_id"]] = row
            columns = ("vacancy_id","source_run_id","source_query_id","source_partition_id","observed_at","title","company_name","company_id","area","exact_url","work_format","salary","published_at","updated_at","source_query_ids","transport")
            if len(exported_current) != len(winners):
                raise structure.ValidationError("CURRENT_PROJECTION_MISMATCH")
            for row in exported_current:
                expected_row = winners.get(row["vacancy_id"])
                if expected_row is None:
                    raise structure.ValidationError("CURRENT_PROJECTION_MISMATCH")
                expected_values = {
                    "vacancy_id": expected_row["vacancy_id"],
                    "source_run_id": expected_row["run_id"],
                    "source_query_id": expected_row["query_id"],
                    "source_partition_id": expected_row["partition_id"],
                    **{key: expected_row[key] for key in columns[4:]},
                }
                if any(row.get(key) != value for key, value in expected_values.items()):
                    raise structure.ValidationError("CURRENT_PROJECTION_MISMATCH")
                con.execute("INSERT INTO current_vacancies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", tuple(row[k] for k in columns))
        if verified_copy is not None:
            verified_copy(db_path, {
                "manifest": manifest,
                "manifest_sha256": "sha256:" + hashlib.sha256((export_path / "manifest.json").read_bytes()).hexdigest(),
                "epoch": epoch,
                "runs": chain,
                "operations": op_for,
                "contract_ref": contract,
                "excluded_runs": len(runs) - len(chain),
            })
        with sqlite3.connect(db_path) as con:
            con.execute("PRAGMA integrity_check")
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise structure.ValidationError("CANONICAL_READBACK_MISMATCH")
        return {"overall":"STAGED_CANONICAL_READBACK_PASS_NO_ACTIVATION","runs_verified":len(chain),"observations_staged":sum(r["run_id"] in {x["run_id"] for x in chain} and r["epoch_id"]==epoch_id for r in observations),"excluded_runs":len(runs)-len(chain),"digest_equality":"PASS","freshness":"NOT_CERTIFIED","runtime_activation":"NOT_PERFORMED"}
    finally:
        if 'stage' in locals() and stage.exists():
            shutil.rmtree(stage)
            if stage.exists():
                raise structure.ValidationError("STAGING_CLEANUP_FAILED")


def main() -> int:
    parser=argparse.ArgumentParser(description="Offline canonical SQLite staging check; no activation")
    parser.add_argument("--export-dir",type=Path,required=True)
    args=parser.parse_args()
    try:
        report=restore(args.export_dir)
    except structure.ValidationError as exc:
        code=str(exc)
        report={"overall":"HOLD","error":code if code.isupper() and code.replace("_","").isalnum() else "VALIDATION_FAILED"}
    except Exception:
        report={"overall":"HOLD","error":"STAGED_RESTORE_FAILED"}
    print(json.dumps(report,sort_keys=True,separators=(",",":")))
    return 0 if report.get("overall")=="STAGED_CANONICAL_READBACK_PASS_NO_ACTIVATION" else 2


if __name__=="__main__":
    raise SystemExit(main())
