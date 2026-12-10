from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase14 import (
    PHASE14_INTEGRATION_REVISION,
    Phase14InputError,
    build_handoff_candidates,
    export_handoff,
)

_RUN_ID = "phase9-live-test"


def _retrieval_store(path: Path) -> Path:
    SQLiteRetrievalStore(path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            INSERT INTO snapshots(
                run_id, query_id, partition_id, scope_revision,
                query_fingerprint, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                _RUN_ID,
                "p9-precision-it-project-manager",
                "russia_remote",
                "phase9-v2",
                "sha256:" + "b" * 64,
                "2026-08-24T09:59:00+00:00",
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
                _RUN_ID,
                "p9-precision-it-project-manager",
                "russia_remote",
                "2026-08-24T10:00:00+00:00",
                "123456789",
                "IT Project Manager",
                "Example Co",
                "42",
                "Москва",
                "https://hh.ru/vacancy/123456789",
                "REMOTE",
                None,
                "2026-08-23T10:00:00+00:00",
                None,
                '["p9-precision-it-project-manager"]',
                "transport_a",
            ),
        )
        connection.execute(
            """
            INSERT INTO current_vacancies(
                vacancy_id, source_run_id, source_query_id, source_partition_id,
                observed_at, title, company_name, company_id, area, exact_url,
                work_format, salary, published_at, updated_at, source_query_ids, transport
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "123456789",
                _RUN_ID,
                "p9-precision-it-project-manager",
                "russia_remote",
                "2026-08-24T10:00:00+00:00",
                "IT Project Manager",
                "Example Co",
                "42",
                "Москва",
                "https://hh.ru/vacancy/123456789",
                "REMOTE",
                None,
                "2026-08-23T10:00:00+00:00",
                None,
                '["p9-precision-it-project-manager"]',
                "transport_a",
            ),
        )
    return path


def _phase10_store(path: Path, *, status: str = "LIVE") -> Path:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE phase10_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute(
            "INSERT INTO phase10_meta(key, value) VALUES ('schema_version', '1')"
        )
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
            INSERT INTO full_jd_evidence(
                evidence_digest, vacancy_id, exact_url, title, company_name,
                description, retrieved_at, vacancy_status, source_kind, area,
                work_format, published_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "sha256:" + "a" * 64,
                "123456789",
                "https://hh.ru/vacancy/123456789",
                "IT Project Manager",
                "Example Co",
                "Full exact JD evidence",
                "2026-08-24T11:00:00+00:00",
                status,
                "AUTOMATED_HH_HTML",
                "Москва",
                "REMOTE",
                "2026-08-23T10:00:00+00:00",
                None,
            ),
        )
    return path


def test_phase14_exports_normalized_candidate_without_promoting_ready(tmp_path: Path) -> None:
    store = _retrieval_store(tmp_path / "phase9.sqlite3")

    candidates = build_handoff_candidates(retrieval_store_path=store, run_id=_RUN_ID)

    assert len(candidates) == 1
    candidate = candidates[0]
    assert PHASE14_INTEGRATION_REVISION == "phase14-sourcing-handoff-v1"
    assert candidate.source == "HH"
    assert candidate.vacancy_id == "123456789"
    assert candidate.exact_url == "https://hh.ru/vacancy/123456789"
    assert candidate.live_status == "UNVERIFIED"
    assert candidate.full_jd is None
    assert candidate.scope_eligibility == "PENDING"
    assert candidate.eligibility == "PENDING"
    assert candidate.fit == "PENDING"
    assert candidate.duplicate_check == "PENDING_PIPELINE_HISTORY"
    assert candidate.cv_adaptation == "PENDING"
    assert candidate.handoff_state == "NORMALIZED"
    assert candidate.source_run_id == _RUN_ID
    assert len(candidate.retrieval_lineage) == 1


def test_phase14_requires_explicit_existing_run(tmp_path: Path) -> None:
    store = _retrieval_store(tmp_path / "phase9.sqlite3")

    with pytest.raises(Phase14InputError, match="accepted run"):
        build_handoff_candidates(retrieval_store_path=store, run_id="other-run")


def test_phase14_joins_latest_exact_live_evidence_without_doing_fit(tmp_path: Path) -> None:
    retrieval = _retrieval_store(tmp_path / "phase9.sqlite3")
    phase10 = _phase10_store(tmp_path / "phase10.sqlite3", status="LIVE")

    candidate = build_handoff_candidates(
        retrieval_store_path=retrieval,
        run_id=_RUN_ID,
        phase10_store_path=phase10,
    )[0]

    assert candidate.live_status == "ACTIVE"
    assert candidate.verified_at == "2026-08-24T11:00:00+00:00"
    assert candidate.full_jd == "Full exact JD evidence"
    assert candidate.fit == "PENDING"
    assert candidate.handoff_state == "VERIFIED_LIVE_PENDING_GATES"


def test_phase14_closed_exact_evidence_never_becomes_ready(tmp_path: Path) -> None:
    retrieval = _retrieval_store(tmp_path / "phase9.sqlite3")
    phase10 = _phase10_store(tmp_path / "phase10.sqlite3", status="CLOSED")

    candidate = build_handoff_candidates(
        retrieval_store_path=retrieval,
        run_id=_RUN_ID,
        phase10_store_path=phase10,
    )[0]

    assert candidate.live_status == "CLOSED"
    assert candidate.handoff_state == "NORMALIZED_CLOSED"
    assert candidate.fit == "PENDING"


def test_phase14_rejects_tampered_noncanonical_exact_url(tmp_path: Path) -> None:
    store = _retrieval_store(tmp_path / "phase9.sqlite3")
    with sqlite3.connect(store) as connection:
        # Simulate corruption outside the supported store API by disabling the immutable guard.
        connection.execute("DROP TRIGGER observations_immutable_update")
        connection.execute(
            "UPDATE observations SET exact_url = ? WHERE vacancy_id = ?",
            ("https://evil.example/vacancy/123456789", "123456789"),
        )

    with pytest.raises(Phase14InputError, match="canonical HH vacancy URL"):
        build_handoff_candidates(retrieval_store_path=store, run_id=_RUN_ID)


def test_phase14_export_is_local_runtime_only_and_safe_report_has_no_identity(
    tmp_path: Path,
) -> None:
    store = _retrieval_store(tmp_path / "phase9.sqlite3")
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    output = runtime / "handoff.jsonl"
    report_path = runtime / "handoff.safe.json"

    before_hash = hashlib.sha256(store.read_bytes()).hexdigest()
    report = export_handoff(
        retrieval_store_path=store,
        run_id=_RUN_ID,
        output_jsonl=output,
        safe_report_path=report_path,
    )
    after_hash = hashlib.sha256(store.read_bytes()).hexdigest()

    assert before_hash == after_hash
    assert report.candidate_count == 1
    assert report.pipeline_write_count == 0
    assert report.ready_write_count == 0
    assert report.network_requests_performed == 0
    record = json.loads(output.read_text(encoding="utf-8").strip())
    assert record["vacancy_id"] == "123456789"
    safe_text = report_path.read_text(encoding="utf-8")
    assert "123456789" not in safe_text
    assert "https://hh.ru/vacancy" not in safe_text


def test_phase14_refuses_bulk_output_outside_runtime(tmp_path: Path) -> None:
    store = _retrieval_store(tmp_path / "phase9.sqlite3")

    with pytest.raises(Phase14InputError, match=".runtime"):
        export_handoff(
            retrieval_store_path=store,
            run_id=_RUN_ID,
            output_jsonl=tmp_path / "handoff.jsonl",
            safe_report_path=tmp_path / ".runtime" / "report.json",
        )



def test_phase14_preserves_manual_browser_html_lineage(tmp_path: Path) -> None:
    store = _retrieval_store(tmp_path / "phase9.sqlite3")

    with sqlite3.connect(store) as connection:
        connection.execute("DROP TRIGGER observations_immutable_update")
        connection.execute(
            "UPDATE observations SET transport = ? WHERE vacancy_id = ?",
            ("manual_browser_html", "123456789"),
        )

    candidate = build_handoff_candidates(
        retrieval_store_path=store,
        run_id=_RUN_ID,
    )[0]

    assert candidate.retrieval_lineage[0].transport == "manual_browser_html"
