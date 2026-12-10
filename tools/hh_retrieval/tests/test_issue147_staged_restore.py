from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from hh_retrieval.operational_runtime import load_canonical_partitions

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_issue147_staged_restore as staged
try:
    from test_issue147_history_digests import build_export, make_history
    import test_issue147_history_digests as history
except ModuleNotFoundError as exc:
    if exc.name != "test_issue147_history_digests":
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_issue147_history_digests import build_export, make_history
    import test_issue147_history_digests as history


def test_genuine_phase5_phase18_fixture_stages_and_cleans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tables, _ = make_history(tmp_path)
    source = tmp_path / "canonical.sqlite"
    with sqlite3.connect(source) as con:
        refs = {(r[0], r[1], r[2], r[3]): r[4] for r in con.execute(
            "SELECT run_id,query_id,partition_id,page_index,seen_ids_ref FROM page_commits"
        )}
        checkpoint_refs = {(r[0], r[1], r[2]): r[3] for r in con.execute(
            "SELECT run_id,query_id,partition_id,seen_ids_ref FROM checkpoints"
        )}
    for row in tables["retrieval_page_commits.jsonl"]:
        row["seen_ids_ref"] = refs[(row["run_id"], row["query_id"], row["partition_id"], row["page_index"])]
    for row in tables["retrieval_checkpoints.jsonl"]:
        row["seen_ids_ref"] = checkpoint_refs[(row["run_id"], row["query_id"], row["partition_id"])]
    with sqlite3.connect(source) as con:
        con.row_factory = sqlite3.Row
        epoch_state = next(row["state"] for row in tables["epochs.jsonl"] if row["epoch_id"] == "e1")
        tables["retrieval_current_vacancies.jsonl"] = [
            {"epoch_id": "e1", "epoch_state": epoch_state, **dict(row)}
            for row in con.execute("SELECT * FROM current_vacancies")
        ]
    export = build_export(tmp_path / "export", tables)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(scratch))
    result = staged.restore(export)
    assert result["overall"] == "STAGED_CANONICAL_READBACK_PASS_NO_ACTIVATION"
    assert result["runs_verified"] == 2
    assert result["digest_equality"] == "PASS"
    assert result["freshness"] == "NOT_CERTIFIED"
    assert list(scratch.iterdir()) == []


def test_failed_proof_does_not_create_stage(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with pytest.raises(Exception):
        staged.restore(tmp_path / "missing-export", temp_parent=scratch)
    assert list(scratch.iterdir()) == []


def test_missing_page_refs_holds_without_creating_stage(tmp_path: Path) -> None:
    tables, _ = make_history(tmp_path)
    export = build_export(tmp_path / "export", tables)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    with pytest.raises(Exception, match="MISSING_HISTORICAL_PAGE_SEEN_IDS_REF"):
        staged.restore(export, temp_parent=scratch)
    assert list(scratch.iterdir()) == []


def test_multi_page_new_ids_restore_with_partition_specific_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_fetch = history.Fetcher.fetch
    partition_indices = {(p.query_id, p.partition_id): i for i, p in enumerate(load_canonical_partitions())}

    def fetch_with_second_page(self: object, request: object) -> object:
        result = original_fetch(self, request)
        if request.page_index != 1:
            return result
        card = history.RawVacancyCard(
            vacancy_id=str(9000 + partition_indices[(request.query_id, request.partition_id)] * 10 + request.page_index),
            title="Second page new vacancy",
            company_name="Co",
            area="Town",
            exact_url=f"https://hh.ru/vacancy/{9000 + partition_indices[(request.query_id, request.partition_id)] * 10 + request.page_index}",
            retrieved_at=self.when,
            source_query_ids=(request.query_id,),
            transport="transport_a",
            salary="100",
            published_at=history.T0 - history.timedelta(days=1),
            updated_at=None,
            work_format="REMOTE",
        )
        return history.SimpleNamespace(
            page=history.ParsedSearchPage(
                request=request,
                cards=(card,),
                completion=history.PageCompletion.OK,
                failure=None,
            ),
            attempts=1,
        )

    monkeypatch.setattr(history.Fetcher, "fetch", fetch_with_second_page)
    tables, _ = make_history(tmp_path)
    source = tmp_path / "canonical.sqlite"
    with sqlite3.connect(source) as con:
        refs = {(r[0], r[1], r[2], r[3]): r[4] for r in con.execute(
            "SELECT run_id,query_id,partition_id,page_index,seen_ids_ref FROM page_commits"
        )}
        checkpoint_refs = {(r[0], r[1], r[2]): r[3] for r in con.execute(
            "SELECT run_id,query_id,partition_id,seen_ids_ref FROM checkpoints"
        )}
    commits = tables["retrieval_page_commits.jsonl"]
    for row in commits:
        row["seen_ids_ref"] = refs[(row["run_id"], row["query_id"], row["partition_id"], row["page_index"])]
    for row in tables["retrieval_checkpoints.jsonl"]:
        row["seen_ids_ref"] = checkpoint_refs[(row["run_id"], row["query_id"], row["partition_id"])]
    page0 = next(c for c in commits if c["run_id"] == "r1" and c["page_index"] == 0)
    page1 = next(c for c in commits if c["run_id"] == "r1" and c["page_index"] == 1)
    assert page0["seen_ids_ref"] != page1["seen_ids_ref"]
    r1_checkpoints = [c for c in tables["retrieval_checkpoints.jsonl"] if c["run_id"] == "r1"]
    assert len({c["seen_ids_ref"] for c in r1_checkpoints}) >= 2
    with sqlite3.connect(source) as con:
        con.row_factory = sqlite3.Row
        epoch_state = next(row["state"] for row in tables["epochs.jsonl"] if row["epoch_id"] == "e1")
        tables["retrieval_current_vacancies.jsonl"] = [
            {"epoch_id": "e1", "epoch_state": epoch_state, **dict(row)}
            for row in con.execute("SELECT * FROM current_vacancies")
        ]
    export = build_export(tmp_path / "export", tables)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(scratch))
    result = staged.restore(export)
    assert result["overall"] == "STAGED_CANONICAL_READBACK_PASS_NO_ACTIVATION"
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(
    ("table", "selector", "field"),
    [
        ("retrieval_current_vacancies.jsonl", lambda row: row["vacancy_id"] == "9001", "title"),
        ("retrieval_checkpoints.jsonl", lambda row: row["run_id"] == "r1", "seen_ids_ref"),
    ],
)
def test_tampered_projection_or_checkpoint_holds_before_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: str, selector: object, field: str
) -> None:
    original_fetch = history.Fetcher.fetch
    partition_indices = {(p.query_id, p.partition_id): i for i, p in enumerate(load_canonical_partitions())}

    def fetch_with_second_page(self: object, request: object) -> object:
        result = original_fetch(self, request)
        if request.page_index != 1:
            return result
        card = history.RawVacancyCard(
            vacancy_id=str(9000 + partition_indices[(request.query_id, request.partition_id)] * 10 + request.page_index), title="Second page new vacancy",
            company_name="Co", area="Town", exact_url=f"https://hh.ru/vacancy/{9000 + partition_indices[(request.query_id, request.partition_id)] * 10 + request.page_index}",
            retrieved_at=self.when, source_query_ids=(request.query_id,), transport="transport_a", salary="100",
            published_at=history.T0 - history.timedelta(days=1), updated_at=None, work_format="REMOTE",
        )
        return history.SimpleNamespace(page=history.ParsedSearchPage(request=request, cards=(card,),
            completion=history.PageCompletion.OK, failure=None), attempts=1)

    monkeypatch.setattr(history.Fetcher, "fetch", fetch_with_second_page)
    tables, _ = make_history(tmp_path)
    source = tmp_path / "canonical.sqlite"
    with sqlite3.connect(source) as con:
        refs = {(r[0], r[1], r[2], r[3]): r[4] for r in con.execute(
            "SELECT run_id,query_id,partition_id,page_index,seen_ids_ref FROM page_commits")}
        checkpoints = {(r[0], r[1], r[2]): r[3] for r in con.execute(
            "SELECT run_id,query_id,partition_id,seen_ids_ref FROM checkpoints")}
        con.row_factory = sqlite3.Row
        current = [{"epoch_id": "e1", "epoch_state": "TRUSTED", **dict(row)}
                   for row in con.execute("SELECT * FROM current_vacancies")]
    for row in tables["retrieval_page_commits.jsonl"]:
        row["seen_ids_ref"] = refs[(row["run_id"], row["query_id"], row["partition_id"], row["page_index"])]
    for row in tables["retrieval_checkpoints.jsonl"]:
        row["seen_ids_ref"] = checkpoints[(row["run_id"], row["query_id"], row["partition_id"])]
    tables["retrieval_current_vacancies.jsonl"] = current
    target = next(row for row in tables[table] if selector(row))
    target[field] = "sha256:" + "f" * 64 if field == "seen_ids_ref" else "tampered"
    export = build_export(tmp_path / "export", tables)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(scratch))
    with pytest.raises(Exception, match="(CURRENT_PROJECTION_MISMATCH|SEEN_IDS_REF_MISMATCH)"):
        staged.restore(export)
    assert list(scratch.iterdir()) == []