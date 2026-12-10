from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
from pathlib import Path

import pytest

from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase14 import (
    Phase14InputError,
    Phase14IntegrityError,
    build_handoff_candidates,
    export_handoff,
)

RUN_ID = "phase9-live-test"


def _base_store(path: Path) -> Path:
    SQLiteRetrievalStore(path)
    _insert_snapshot_and_observation(
        path,
        run_id=RUN_ID,
        query_id="p9-precision-it-project-manager",
        partition_id="russia_remote",
        vacancy_id="123456789",
        observed_at="2026-08-24T10:00:00+00:00",
        exact_url="https://hh.ru/vacancy/123456789",
    )
    return path


def _insert_snapshot_and_observation(
    path: Path,
    *,
    run_id: str,
    query_id: str,
    partition_id: str,
    vacancy_id: str,
    observed_at: str,
    exact_url: str,
    source_query_ids: str | None = None,
) -> None:
    source_query_ids = source_query_ids or json.dumps([query_id])
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            INSERT OR IGNORE INTO snapshots(
                run_id, query_id, partition_id, scope_revision,
                query_fingerprint, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                query_id,
                partition_id,
                "phase9-v2",
                "sha256:" + hashlib.sha256(f"{run_id}/{query_id}/{partition_id}".encode()).hexdigest(),
                "2026-08-24T09:00:00+00:00",
            ),
        )
        connection.execute(
            """
            INSERT INTO observations(
                run_id, query_id, partition_id, observed_at, vacancy_id, title,
                company_name, company_id, area, exact_url, work_format, salary,
                published_at, updated_at, source_query_ids, transport
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                query_id,
                partition_id,
                observed_at,
                vacancy_id,
                "IT Project Manager",
                "Example Co",
                "42",
                "Москва",
                exact_url,
                "REMOTE",
                None,
                "2026-08-23T10:00:00+00:00",
                None,
                source_query_ids,
                "transport_a",
            ),
        )


def _phase10_store(path: Path) -> Path:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE phase10_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO phase10_meta VALUES ('schema_version', '1')")
        connection.execute(
            """
            CREATE TABLE full_jd_evidence (
                evidence_digest TEXT PRIMARY KEY,
                vacancy_id TEXT NOT NULL,
                exact_url TEXT NOT NULL,
                title TEXT NOT NULL,
                company_name TEXT NOT NULL,
                description TEXT NOT NULL,
                retrieved_at TEXT NOT NULL,
                vacancy_status TEXT NOT NULL,
                source_kind TEXT NOT NULL,
                area TEXT,
                work_format TEXT,
                published_at TEXT,
                updated_at TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO full_jd_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "sha256:" + "a" * 64,
                "123456789",
                "https://hh.ru/vacancy/123456789",
                "IT Project Manager",
                "Example Co",
                "Full exact JD evidence",
                "2026-08-24T11:00:00+00:00",
                "LIVE",
                "AUTOMATED_HH_HTML",
                "Москва",
                "REMOTE",
                "2026-08-23T10:00:00+00:00",
                None,
            ),
        )
    return path


def test_phase14_excludes_observations_from_other_run(tmp_path: Path) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    _insert_snapshot_and_observation(
        store,
        run_id="other-run",
        query_id="other-query",
        partition_id="russia_remote",
        vacancy_id="987654321",
        observed_at="2026-08-24T12:00:00+00:00",
        exact_url="https://hh.ru/vacancy/987654321",
    )
    candidates = build_handoff_candidates(retrieval_store_path=store, run_id=RUN_ID)
    assert [candidate.vacancy_id for candidate in candidates] == ["123456789"]


def test_phase14_ignores_global_current_vacancies_from_other_run(tmp_path: Path) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    with sqlite3.connect(store) as connection:
        connection.execute(
            """
            INSERT INTO current_vacancies(
                vacancy_id, source_run_id, source_query_id, source_partition_id,
                observed_at, title, company_name, company_id, area, exact_url,
                work_format, salary, published_at, updated_at, source_query_ids, transport
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "987654321",
                "other-run",
                "other-query",
                "russia_remote",
                "2026-08-24T12:00:00+00:00",
                "Contaminating Role",
                "Other Co",
                "99",
                "Москва",
                "https://hh.ru/vacancy/987654321",
                "REMOTE",
                None,
                "2026-08-24T08:00:00+00:00",
                None,
                '["other-query"]',
                "transport_a",
            ),
        )
    candidates = build_handoff_candidates(retrieval_store_path=store, run_id=RUN_ID)
    assert [candidate.vacancy_id for candidate in candidates] == ["123456789"]


def test_phase14_preserves_cross_query_lineage_for_same_vacancy(tmp_path: Path) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    _insert_snapshot_and_observation(
        store,
        run_id=RUN_ID,
        query_id="p9-control-project-management",
        partition_id="russia_remote",
        vacancy_id="123456789",
        observed_at="2026-08-24T10:05:00+00:00",
        exact_url="https://hh.ru/vacancy/123456789",
    )
    candidate = build_handoff_candidates(retrieval_store_path=store, run_id=RUN_ID)[0]
    assert len(candidate.retrieval_lineage) == 2
    assert {item.query_id for item in candidate.retrieval_lineage} == {
        "p9-precision-it-project-manager",
        "p9-control-project-management",
    }


def test_phase14_validates_secondary_duplicate_observation_identity(tmp_path: Path) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    _insert_snapshot_and_observation(
        store,
        run_id=RUN_ID,
        query_id="p9-control-project-management",
        partition_id="russia_remote",
        vacancy_id="123456789",
        observed_at="2026-08-24T09:55:00+00:00",
        exact_url="https://evil.example/vacancy/123456789",
    )
    with pytest.raises(Phase14InputError, match="canonical HH vacancy URL"):
        build_handoff_candidates(retrieval_store_path=store, run_id=RUN_ID)


def test_phase14_treats_cross_partition_mutable_metadata_as_current_state(tmp_path: Path) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    _insert_snapshot_and_observation(
        store,
        run_id=RUN_ID,
        query_id="p9-control-project-management",
        partition_id="russia_remote",
        vacancy_id="123456789",
        observed_at="2026-08-24T09:55:00+00:00",
        exact_url="https://hh.ru/vacancy/123456789",
    )
    with sqlite3.connect(store) as connection:
        connection.execute("DROP TRIGGER observations_immutable_update")
        connection.execute(
            "UPDATE observations SET title = 'Conflicting Role' WHERE query_id = ?",
            ("p9-control-project-management",),
        )

    candidate = build_handoff_candidates(retrieval_store_path=store, run_id=RUN_ID)[0]

    assert candidate.title == "Conflicting Role"
    assert candidate.retrieval_lineage[0].query_id == "p9-control-project-management"


def test_phase14_fails_closed_on_malformed_query_lineage(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "phase9.sqlite3").path
    _insert_snapshot_and_observation(
        store,
        run_id=RUN_ID,
        query_id="p9-precision-it-project-manager",
        partition_id="russia_remote",
        vacancy_id="123456789",
        observed_at="2026-08-24T10:00:00+00:00",
        exact_url="https://hh.ru/vacancy/123456789",
        source_query_ids='["different-query"]',
    )
    with pytest.raises(Phase14IntegrityError, match="lineage"):
        build_handoff_candidates(retrieval_store_path=store, run_id=RUN_ID)


def test_phase14_fails_closed_on_malformed_retrieval_schema(tmp_path: Path) -> None:
    malformed = tmp_path / "malformed.sqlite3"
    with sqlite3.connect(malformed) as connection:
        connection.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO schema_meta VALUES ('schema_version', '1')")
    with pytest.raises(Phase14IntegrityError, match="missing required"):
        build_handoff_candidates(retrieval_store_path=malformed, run_id=RUN_ID)


def test_phase14_fails_closed_on_malformed_phase10_schema(tmp_path: Path) -> None:
    retrieval = _base_store(tmp_path / "phase9.sqlite3")
    malformed = tmp_path / "phase10.sqlite3"
    with sqlite3.connect(malformed) as connection:
        connection.execute("CREATE TABLE phase10_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO phase10_meta VALUES ('schema_version', '1')")
    with pytest.raises(Phase14IntegrityError, match="missing exact-evidence"):
        build_handoff_candidates(
            retrieval_store_path=retrieval,
            run_id=RUN_ID,
            phase10_store_path=malformed,
        )


def test_phase14_reads_phase10_store_without_mutation(tmp_path: Path) -> None:
    retrieval = _base_store(tmp_path / "phase9.sqlite3")
    phase10 = _phase10_store(tmp_path / "phase10.sqlite3")
    before = hashlib.sha256(phase10.read_bytes()).hexdigest()
    candidate = build_handoff_candidates(
        retrieval_store_path=retrieval,
        run_id=RUN_ID,
        phase10_store_path=phase10,
    )[0]
    after = hashlib.sha256(phase10.read_bytes()).hexdigest()
    assert before == after
    assert candidate.live_status == "ACTIVE"


def test_phase14_stale_phase10_evidence_does_not_verify_candidate(tmp_path: Path) -> None:
    retrieval = _base_store(tmp_path / "phase9.sqlite3")
    phase10 = _phase10_store(tmp_path / "phase10.sqlite3")
    with sqlite3.connect(phase10) as connection:
        connection.execute(
            "UPDATE full_jd_evidence SET retrieved_at = '2026-08-24T09:00:00+00:00'"
        )
    candidate = build_handoff_candidates(
        retrieval_store_path=retrieval,
        run_id=RUN_ID,
        phase10_store_path=phase10,
    )[0]
    assert candidate.live_status == "UNVERIFIED"
    assert candidate.verified_at is None
    assert candidate.full_jd is None
    assert candidate.handoff_state == "NORMALIZED"


def test_phase14_conflicting_phase10_evidence_does_not_verify_candidate(tmp_path: Path) -> None:
    retrieval = _base_store(tmp_path / "phase9.sqlite3")
    phase10 = _phase10_store(tmp_path / "phase10.sqlite3")
    with sqlite3.connect(phase10) as connection:
        connection.execute("UPDATE full_jd_evidence SET title = 'Different Role'")
    candidate = build_handoff_candidates(
        retrieval_store_path=retrieval,
        run_id=RUN_ID,
        phase10_store_path=phase10,
    )[0]
    assert candidate.live_status == "UNVERIFIED"
    assert candidate.verified_at is None
    assert candidate.full_jd is None
    assert candidate.handoff_state == "NORMALIZED"


def test_phase14_export_never_emits_downstream_decision_as_completed(tmp_path: Path) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    output = runtime / "handoff.jsonl"
    report = runtime / "handoff.safe.json"
    export_handoff(
        retrieval_store_path=store,
        run_id=RUN_ID,
        output_jsonl=output,
        safe_report_path=report,
    )
    record = json.loads(output.read_text(encoding="utf-8").strip())
    assert record["geography_eligibility"] == "PENDING"
    assert record["scope_eligibility"] == "PENDING"
    assert record["eligibility"] == "PENDING"
    assert record["fit"] == "PENDING"
    assert record["duplicate_check"] == "PENDING_PIPELINE_HISTORY"
    assert record["cv_adaptation"] == "PENDING"
    assert record["handoff_state"] == "NORMALIZED"
    assert "READY" not in output.read_text(encoding="utf-8")


def test_phase14_export_performs_zero_network_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    runtime = tmp_path / ".runtime"
    runtime.mkdir()

    def forbidden_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access is forbidden in Phase 14")

    monkeypatch.setattr(socket, "create_connection", forbidden_network)
    report = export_handoff(
        retrieval_store_path=store,
        run_id=RUN_ID,
        output_jsonl=runtime / "handoff.jsonl",
        safe_report_path=runtime / "handoff.safe.json",
    )
    assert report.network_requests_performed == 0
    assert report.pipeline_write_count == 0
    assert report.ready_write_count == 0


def test_phase14_refuses_overwrite_of_existing_export(tmp_path: Path) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    output = runtime / "handoff.jsonl"
    report = runtime / "handoff.safe.json"
    output.write_text("existing", encoding="utf-8")
    with pytest.raises(Phase14InputError, match="must not already exist"):
        export_handoff(
            retrieval_store_path=store,
            run_id=RUN_ID,
            output_jsonl=output,
            safe_report_path=report,
        )


def test_phase14_refuses_path_escape_from_runtime(tmp_path: Path) -> None:
    store = _base_store(tmp_path / "phase9.sqlite3")
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    with pytest.raises(Phase14InputError, match=".runtime"):
        export_handoff(
            retrieval_store_path=store,
            run_id=RUN_ID,
            output_jsonl=runtime / ".." / "escaped.jsonl",
            safe_report_path=runtime / "safe.json",
        )


def test_phase14_refuses_symlink_output(tmp_path: Path) -> None:
    if not hasattr(os, "symlink"):
        pytest.skip("symlink unsupported")
    store = _base_store(tmp_path / "phase9.sqlite3")
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    target = runtime / "target.jsonl"
    target.write_text("x", encoding="utf-8")
    link = runtime / "handoff.jsonl"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(Phase14InputError, match="symbolic link"):
        export_handoff(
            retrieval_store_path=store,
            run_id=RUN_ID,
            output_jsonl=link,
            safe_report_path=runtime / "safe.json",
        )