from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hh_retrieval.operational_runtime import load_canonical_partitions, operational_contract_ref
from hh_retrieval.phase5 import compute_query_fingerprint
from hh_retrieval.phase18 import (
    IncrementalPartitionExpectation,
    IncrementalRunState,
    IncrementalWindow,
    PHASE18_SORTING,
    Phase18IntegrityError,
    _build_result,
    apply_incremental_window,
    _normalize_expectations,
)
import validate_issue147_history as structure

OBS = "retrieval_observations.jsonl"
RUNS = "retrieval_phase18_runs.jsonl"
FIELDS = {
    "epochs.jsonl": {"epoch_id", "state", "operational_contract_ref", "baseline_run_id", "baseline_output_digest"},
    "operations.jsonl": {"operation_id", "epoch_id", "retrieval_run_id", "mode", "state", "operational_contract_ref"},
    RUNS: {"epoch_id", "epoch_state", "run_id", "state", "scope_revision", "strategy", "baseline_days", "lookback_days", "overlap_days", "max_recency_days", "started_at", "completed_at", "previous_completed_at", "new_count", "changed_count", "unchanged_count", "candidate_count", "current_unique_id_count", "duplicate_observation_count", "output_digest"},
    "retrieval_snapshots.jsonl": {"epoch_id", "epoch_state", "run_id", "scope_revision", "query_id", "partition_id", "query_fingerprint"},
    OBS: {"epoch_id", "epoch_state", "run_id", "query_id", "partition_id", "observed_at", "vacancy_id", "title", "company_name", "area", "exact_url", "work_format", "salary", "published_at", "updated_at", "source_query_ids", "transport"},
}


def load_rows(root: Path, name: str, paths: dict[str, Path]) -> list[dict[str, Any]]:
    if name not in paths:
        raise structure.ValidationError("REQUIRED_DIGEST_FILE_MISSING")
    rows = []
    with paths[name].open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except (UnicodeError, ValueError) as exc:
                raise structure.ValidationError("MALFORMED_JSONL") from exc
            if not isinstance(row, dict) or not FIELDS[name] <= row.keys():
                raise structure.ValidationError("MISSING_SCHEMA_FIELD")
            rows.append(row)
    return rows


def parse_time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise structure.ValidationError("INVALID_TIMESTAMP")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise structure.ValidationError("INVALID_TIMESTAMP") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise structure.ValidationError("INVALID_TIMESTAMP")
    return result.astimezone(timezone.utc)


def safe_report(root: Path) -> dict[str, Any]:
    # Validate every manifest-declared file before consuming any history rows.
    structure._manifest(root)
    base = structure.validate(root)
    if base["checks"].get("schema") != "PASS" or base["checks"].get("partition_coverage") != "PASS" or base["checks"].get("page_contiguity_0_through_9") != "PASS" or base["checks"].get("checkpoint_9") != "PASS" or base["checks"].get("linkage") != "PASS":
        return {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": "STRUCTURE_PROOF_NOT_PASS"}
    _, paths = structure._manifest(root)
    names = [*FIELDS]
    tables = {name: load_rows(root, name, paths) for name in names}
    missing_company_id = sum("company_id" not in row for row in tables[OBS])
    partitions = load_canonical_partitions()
    contract = operational_contract_ref(partitions)
    epoch_map = {r["epoch_id"]: r for r in tables["epochs.jsonl"]}
    runs = tables[RUNS]
    operations = tables["operations.jsonl"]
    eligible = []
    for run in runs:
        epoch = epoch_map.get(run["epoch_id"])
        if not epoch or epoch.get("state") != "TRUSTED" or epoch.get("operational_contract_ref") != contract:
            continue
        if run.get("epoch_state") != "TRUSTED" or run.get("state") != "INCREMENTAL_COMPLETE":
            continue
        ops = [o for o in operations if o.get("epoch_id") == run["epoch_id"] and o.get("retrieval_run_id") == run["run_id"] and o.get("state") == "COMPLETE" and o.get("operational_contract_ref") == contract]
        if len(ops) == 1:
            eligible.append(run)
    if not eligible:
        return {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": "NO_TRUSTED_COMPLETE_LINKED_RUN"}
    epoch_ids = {r["epoch_id"] for r in eligible}
    if len(epoch_ids) != 1:
        return {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": "AMBIGUOUS_MATCHING_EPOCHS"}
    epoch_id = next(iter(epoch_ids))
    epoch = epoch_map[epoch_id]
    chain = sorted((r for r in eligible if r["epoch_id"] == epoch_id), key=lambda r: (parse_time(r["completed_at"]), r["run_id"]))
    if not epoch.get("baseline_run_id") or not epoch.get("baseline_output_digest"):
        return {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": "BASELINE_LINK_MISSING"}
    if chain[0]["run_id"] != epoch["baseline_run_id"] or chain[0]["output_digest"] != epoch["baseline_output_digest"]:
        return {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": "BASELINE_LINK_MISMATCH"}
    expected = _normalize_expectations(tuple(IncrementalPartitionExpectation(p.query_id, p.partition_id, p.max_page) for p in partitions))
    expected_pairs = {(x.query_id, x.partition_id) for x in expected}
    snapshots = tables["retrieval_snapshots.jsonl"]
    observations = [r for r in tables[OBS] if r["epoch_id"] == epoch_id]
    fingerprint_runs = []
    for run in chain:
        pairmap = {(r["query_id"], r["partition_id"]): r for r in snapshots if r["epoch_id"] == epoch_id and r["run_id"] == run["run_id"]}
        if len(pairmap) != len([r for r in snapshots if r["epoch_id"] == epoch_id and r["run_id"] == run["run_id"]]) or set(pairmap) != expected_pairs:
            return {"fingerprint":"HOLD","digest":"HOLD","overall":"HOLD","error":"EXPECTED_PARTITION_SET_MISMATCH"}
        for part in partitions:
            materialized = apply_incremental_window(part.base_url, _window(run))
            expected_fp = compute_query_fingerprint(scope_revision=run["scope_revision"], query_id=part.query_id, partition_id=part.partition_id, base_url=materialized, sorting=PHASE18_SORTING, max_page=part.max_page)
            if pairmap[(part.query_id, part.partition_id)]["query_fingerprint"] != expected_fp:
                return {"fingerprint":"HOLD","digest":"HOLD","overall":"HOLD","error":"QUERY_FINGERPRINT_MISMATCH"}
        fingerprint_runs.append(run["run_id"])
    if missing_company_id:
        return {"fingerprint":"PASS","digest":"HOLD","overall":"HOLD","error":"MISSING_OBSERVATION_COMPANY_ID","fingerprint_runs_verified":len(fingerprint_runs),"missing_company_id_observations":missing_company_id}
    results = []
    for index, run in enumerate(chain):
        sid = [r for r in snapshots if r["epoch_id"] == epoch_id and r["run_id"] == run["run_id"]]
        pair_map = {(r["query_id"], r["partition_id"]): r for r in sid}
        if len(pair_map) != len(sid) or set(pair_map) != expected_pairs:
            return {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": "EXPECTED_PARTITION_SET_MISMATCH"}
        current_rows = [dict(r) for r in observations if r["run_id"] == run["run_id"]]
        # Export order is the only original observation order available; retain it verbatim.
        previous_completed = parse_time(run["previous_completed_at"]) if run.get("previous_completed_at") else None
        prior_run_ids = {x["run_id"] for x in chain[:index] if parse_time(x["completed_at"]) <= previous_completed} if previous_completed else set()
        prior_rows = [dict(r) for r in observations if r["run_id"] in prior_run_ids and any(s["run_id"] == r["run_id"] and s["query_id"] == r["query_id"] and s["partition_id"] == r["partition_id"] and s["scope_revision"] == run["scope_revision"] for s in snapshots)]
        if index == 0:
            if run.get("previous_completed_at") is not None:
                return {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": "BASELINE_PRIOR_LINK_INVALID"}
        elif previous_completed != parse_time(chain[index - 1]["completed_at"]):
            return {"fingerprint": "PASS", "digest": "HOLD", "overall": "HOLD", "error": "PRIOR_LINK_MISMATCH"}
        try:
            result = _build_result(window=_window(run), current_rows=current_rows, previous_rows=prior_rows, expectations=expected, completed_at=parse_time(run["completed_at"]))
        except (KeyError, TypeError, ValueError, OverflowError, Phase18IntegrityError):
            return {"fingerprint": "PASS", "digest": "HOLD", "overall": "HOLD", "error": "CANONICAL_RECOMPUTATION_INPUT_INVALID"}
        counts = {"new_count": result.new_count, "changed_count": result.changed_count, "unchanged_count": result.unchanged_count, "candidate_count": result.candidate_count, "current_unique_id_count": result.current_unique_id_count, "duplicate_observation_count": result.duplicate_observation_count}
        if any(run.get(key) != value for key, value in counts.items()) or run.get("output_digest") != result.output_digest:
            return {"fingerprint": "PASS", "digest": "HOLD", "overall": "HOLD", "error": "PHASE18_DIGEST_OR_COUNT_MISMATCH"}
        results.append(result)

    return {"fingerprint": "PASS", "digest": "PASS", "overall": "SAFE_FOR_OFFLINE_REVIEW_ONLY", "recomputed_run_count": len(results), "selected_epoch_runs": len(results), "runtime_adoption": "NOT_AUTHORIZED", "freshness": "NOT_CERTIFIED"}


def _window(run: dict[str, Any]) -> IncrementalWindow:
    return IncrementalWindow(
        run_id=run["run_id"], scope_revision=run["scope_revision"], state=IncrementalRunState.COMPLETE,
        started_at=parse_time(run["started_at"]),
        previous_completed_at=parse_time(run["previous_completed_at"]) if run.get("previous_completed_at") else None,
        lookback_days=run["lookback_days"], overlap_days=run["overlap_days"],
        baseline_days=run["baseline_days"], max_recency_days=run["max_recency_days"],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline-only historical selector and Phase18 digest proof")
    parser.add_argument("--export-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = safe_report(args.export_dir)
    except structure.ValidationError as exc:
        code = str(exc)
        report = {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": code if code.isupper() and code.replace("_", "").isalnum() else "VALIDATION_FAILED"}
    except Exception:
        report = {"fingerprint": "HOLD", "digest": "HOLD", "overall": "HOLD", "error": "VALIDATION_FAILED"}
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    return 0 if report.get("overall") == "SAFE_FOR_OFFLINE_REVIEW_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
