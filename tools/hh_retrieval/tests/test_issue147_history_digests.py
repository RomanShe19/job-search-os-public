from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import prove_issue147_history_digests as proof

from hh_retrieval.contracts import PageCompletion, ParsedSearchPage, RawVacancyCard, SearchRequest
from hh_retrieval.phase5 import SQLiteRetrievalStore, RetrievalQueryRunner
from hh_retrieval.phase18 import (
    IncrementalPartitionExpectation, Phase18IncrementalStore,
    PHASE18_SORTING, apply_incremental_window,
)
from hh_retrieval.operational_runtime import load_canonical_partitions, operational_contract_ref

T0 = datetime(2026, 8, 1, tzinfo=UTC)
SCOPE = "hh-operator-v1"


class Fetcher:
    def fetch(self, request: SearchRequest) -> object:
        page = request.page_index
        cards = ()
        if page == 0:
            specs = self.specs
            cards = tuple(RawVacancyCard(vacancy_id=vid, title=title, company_name="Co", area="Town",
                exact_url=f"https://hh.ru/vacancy/{vid}", retrieved_at=self.when,
                source_query_ids=(request.query_id,), transport="transport_a", salary="100",
                published_at=T0-timedelta(days=1), updated_at=None, work_format="REMOTE")
                for vid,title in specs)
        return SimpleNamespace(page=ParsedSearchPage(request=request,cards=cards,completion=PageCompletion.OK,failure=None),attempts=1)

    def __init__(self, when: datetime, specs: tuple[tuple[str,str], ...]):
        self.when=when
        self.specs=specs


def make_history(path: Path) -> tuple[dict[str, list[dict[str, object]]], str]:
    partitions = load_canonical_partitions()
    contract = operational_contract_ref(partitions)
    db = SQLiteRetrievalStore(path / "canonical.sqlite")
    phase18 = Phase18IncrementalStore(db)
    expected = tuple(IncrementalPartitionExpectation(p.query_id,p.partition_id,p.max_page) for p in partitions)
    runs = []
    for rid, when, specs in (("r1",T0,(("8001","Original"),("8002","Stable"))), ("r2",T0+timedelta(days=1),(("8001","Changed"),("8002","Stable"),("8003","New")))):
        window = phase18.begin_run(run_id=rid, scope_revision=SCOPE, started_at=when)
        fetcher=Fetcher(when,specs)
        runner = RetrievalQueryRunner(fetcher=fetcher,store=db,clock=lambda:when,inter_page_delay_seconds=2,sleeper=lambda _:None)
        for part in partitions:
            runner.run(run_id=rid,scope_revision=SCOPE,query_id=part.query_id,partition_id=part.partition_id,
                base_url=apply_incremental_window(part.base_url,window),sorting=PHASE18_SORTING,max_page=part.max_page)
        result = phase18.finalize_run(run_id=rid, expected_partitions=expected, completed_at=when + timedelta(minutes=1))
        with sqlite3.connect(path / "canonical.sqlite") as con:
            con.row_factory = sqlite3.Row
            saved = con.execute("SELECT * FROM phase18_runs WHERE run_id=?", (rid,)).fetchone()
            snaps = con.execute("SELECT * FROM snapshots WHERE run_id=? ORDER BY query_id,partition_id", (rid,)).fetchall()
            observations = con.execute("SELECT * FROM observations WHERE run_id=? ORDER BY observation_id", (rid,)).fetchall()
            commits_for_run=con.execute("SELECT * FROM page_commits WHERE run_id=? ORDER BY query_id,partition_id,page_index",(rid,)).fetchall()
            checkpoints_for_run=con.execute("SELECT * FROM checkpoints WHERE run_id=? ORDER BY query_id,partition_id",(rid,)).fetchall()
        runs.append((dict(saved), [dict(x) for x in snaps], [dict(row) for row in observations], [dict(x) for x in commits_for_run], [dict(x) for x in checkpoints_for_run], result))
    run_rows = []
    snap_rows = []
    obs_rows = []
    commits = []
    checkpoints = []
    for saved, snaps, observations, commits_run, checks_run, result in runs:
        run_rows.append({"epoch_id":"e1","epoch_state":"TRUSTED","run_id":saved["run_id"],"state":saved["state"],"scope_revision":saved["scope_revision"],"strategy":saved["strategy"],"baseline_days":saved["baseline_days"],"lookback_days":saved["lookback_days"],"overlap_days":saved["overlap_days"],"max_recency_days":saved["max_recency_days"],"started_at":saved["started_at"],"completed_at":saved["completed_at"],"previous_completed_at":saved["previous_completed_at"],"new_count":saved["new_count"],"changed_count":saved["changed_count"],"unchanged_count":saved["unchanged_count"],"candidate_count":saved["candidate_count"],"current_unique_id_count":saved["current_unique_id_count"],"duplicate_observation_count":saved["duplicate_observation_count"],"output_digest":saved["output_digest"]})
        for snap in snaps:
            snap_rows.append({"epoch_id":"e1","epoch_state":"TRUSTED","run_id":saved["run_id"],"created_at":snap["created_at"],"scope_revision":snap["scope_revision"],"query_id":snap["query_id"],"partition_id":snap["partition_id"],"query_fingerprint":snap["query_fingerprint"]})
        for row in observations:
            obs_rows.append({"epoch_id":"e1","epoch_state":"TRUSTED","run_id":row["run_id"],"query_id":row["query_id"],"partition_id":row["partition_id"],"observed_at":row["observed_at"],"vacancy_id":row["vacancy_id"],"title":row["title"],"company_name":row["company_name"],"company_id":row["company_id"],"area":row["area"],"exact_url":row["exact_url"],"work_format":row["work_format"],"salary":row["salary"],"published_at":row["published_at"],"updated_at":row["updated_at"],"source_query_ids":row["source_query_ids"],"transport":row["transport"]})
        for row in commits_run:
            commits.append({"epoch_id":"e1","epoch_state":"TRUSTED","run_id":saved["run_id"],"query_id":row["query_id"],"partition_id":row["partition_id"],"page_index":row["page_index"],"card_count":row["card_count"],"committed_at":row["committed_at"]})
        for row in checks_run:
            checkpoints.append({"epoch_id":"e1","epoch_state":"TRUSTED","run_id":saved["run_id"],"query_id":row["query_id"],"partition_id":row["partition_id"],"scope_revision":SCOPE,"query_fingerprint":row["query_fingerprint"],"last_completed_page":row["last_completed_page"],"updated_at":row["updated_at"]})
    base_digest = runs[0][5].output_digest
    tables: dict[str, list[dict[str, object]]] = {
        "epochs.jsonl":[{"epoch_id":"e1","state":"TRUSTED","operational_contract_ref":contract,"baseline_run_id":"r1","baseline_output_digest":base_digest,"created_at":T0.isoformat().replace("+00:00","Z")}],
        "operations.jsonl":[{"operation_id":"o1","epoch_id":"e1","retrieval_run_id":"r1","mode":"FULL_RECOVERY","state":"COMPLETE","operational_contract_ref":contract},{"operation_id":"o2","epoch_id":"e1","retrieval_run_id":"r2","mode":"ROUTINE","state":"COMPLETE","operational_contract_ref":contract}],
        "retrieval_phase18_runs.jsonl":run_rows,"retrieval_snapshots.jsonl":snap_rows,"retrieval_observations.jsonl":obs_rows,
        "retrieval_page_commits.jsonl":commits,"retrieval_checkpoints.jsonl":checkpoints,
    }
    return tables, contract


def build_export(root: Path, tables: dict[str, list[dict[str, object]]]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    files=[]
    for name, rows in tables.items():
        payload=b"".join(json.dumps(row, separators=(",", ":")).encode()+b"\n" for row in rows)
        (root/name).write_bytes(payload)
        files.append({"path":name,"bytes":len(payload),"sha256":hashlib.sha256(payload).hexdigest()})
    (root/"manifest.json").write_text(json.dumps({"schema_version":1,"generated_at":"synthetic","historical_only":True,"field_allowlist_export":[],"jsonl_counts":{},"files":files}),encoding="utf-8")
    return root


def test_real_phase5_phase18_history_proves_canonical_digests(tmp_path: Path) -> None:
    tables, _ = make_history(tmp_path)
    result=proof.safe_report(build_export(tmp_path/"export",tables))
    assert result["fingerprint"] == result["digest"] == "PASS"
    assert result["recomputed_run_count"] == 2
    assert result["overall"] == "SAFE_FOR_OFFLINE_REVIEW_ONLY"


@pytest.mark.parametrize("mutation,error", [
    (lambda t: next(row for row in reversed(t["retrieval_observations.jsonl"]) if row["run_id"] == "r1" and row["vacancy_id"] == "8001").update(title="altered"), "PHASE18_DIGEST_OR_COUNT_MISMATCH"),
    (lambda t: t["retrieval_snapshots.jsonl"][0].update(query_fingerprint="sha256:"+"f"*64), "QUERY_FINGERPRINT_MISMATCH"),
    (lambda t: t["retrieval_phase18_runs.jsonl"][0].update(output_digest="sha256:"+"e"*64), "BASELINE_LINK_MISMATCH"),
    (lambda t: t["retrieval_phase18_runs.jsonl"][1].update(new_count=7), "PHASE18_DIGEST_OR_COUNT_MISMATCH"),
    (lambda t: t["retrieval_phase18_runs.jsonl"][1].update(previous_completed_at="2026-08-10T00:00:00Z"), "PRIOR_LINK_MISMATCH"),
])
def test_tampered_history_holds(tmp_path: Path, mutation: object, error: str) -> None:
    tables, _ = make_history(tmp_path)
    mutation(tables)
    result=proof.safe_report(build_export(tmp_path/"export",tables))
    assert result["overall"] == "HOLD"
    assert result["error"] == error


def test_shadowed_duplicate_change_does_not_claim_digest_authenticates_all_observations(tmp_path: Path) -> None:
    tables, _ = make_history(tmp_path)
    first_duplicate = next(
        row
        for row in tables["retrieval_observations.jsonl"]
        if row["run_id"] == "r1" and row["vacancy_id"] == "8001"
    )
    first_duplicate["title"] = "shadowed alteration"
    result = proof.safe_report(build_export(tmp_path / "export", tables))
    assert result["overall"] == "SAFE_FOR_OFFLINE_REVIEW_ONLY"


def test_missing_company_id_holds_after_selector_proof(tmp_path: Path) -> None:
    tables, _ = make_history(tmp_path)
    for row in tables["retrieval_observations.jsonl"]:
        row.pop("company_id")
    result = proof.safe_report(build_export(tmp_path / "export", tables))
    assert result["fingerprint"] == "PASS"
    assert result["digest"] == "HOLD"
    assert result["error"] == "MISSING_OBSERVATION_COMPANY_ID"
