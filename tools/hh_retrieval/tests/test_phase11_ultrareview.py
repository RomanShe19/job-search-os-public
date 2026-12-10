from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase8 import load_manifest, select_control_only_sample
from hh_retrieval.phase10 import (
    ExactFetchOutcome,
    ExactSourceKind,
    ExactVacancyStatus,
    FullJDEvidence,
    GroundTruthJudgment,
    GroundTruthLabel,
    GroundTruthOrigin,
    Phase10GroundTruthStore,
)
from hh_retrieval.phase11 import (
    DEFAULT_PHASE11_CONTRACT,
    PHASE11_IRRELEVANT_REASON,
    Phase10ReadOnlyAuditStore,
    Phase11AuditState,
    Phase11InputError,
    Phase11IntegrityError,
    Phase9ReadOnlyStore,
    build_audit_report,
    open_existing_phase10_review_store,
    review_pending_sample,
)

NOW = datetime(2026, 8, 22, 20, 0, tzinfo=UTC)
MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "config" / "phase8_scope_v1.json")


def _selection(*ids: str):
    return select_control_only_sample(
        raw_precision_ids=(),
        raw_control_ids=ids,
        control=MANIFEST.control,
    )


def _contract(*ids: str):
    selection = _selection(*ids)
    return replace(
        DEFAULT_PHASE11_CONTRACT,
        expected_raw_precision_count=0,
        expected_raw_control_count=len(ids),
        expected_control_only_count=len(ids),
        expected_sample_count=len(ids),
        expected_sample_digest=str(selection.safe_summary()["selected_ids_digest"]),
    )


def _evidence(vacancy_id: str, *, body: str | None = None) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title=f"Title {vacancy_id}",
        company_name="Example",
        description=body or f"JD {vacancy_id}",
        retrieved_at=NOW,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.MANUAL_EXACT_SOURCE,
    )


def _record(
    store: Phase10GroundTruthStore,
    vacancy_id: str,
    *,
    label: GroundTruthLabel,
    reason: str,
) -> None:
    item = _evidence(vacancy_id)
    digest = store.store_evidence(item)
    store.record_judgment(
        GroundTruthJudgment(
            vacancy_id=vacancy_id,
            evidence_digest=digest,
            origin=GroundTruthOrigin.CONTROL_ONLY,
            label=label,
            reason_code=reason,
            adjudicated_at=NOW,
        )
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_phase9_db(path: Path, *, conflicting_url: bool = False) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1');
            CREATE TABLE snapshots(
                run_id TEXT NOT NULL,
                query_id TEXT NOT NULL,
                partition_id TEXT NOT NULL,
                scope_revision TEXT NOT NULL
            );
            CREATE TABLE observations(
                run_id TEXT NOT NULL,
                query_id TEXT NOT NULL,
                partition_id TEXT NOT NULL,
                vacancy_id TEXT NOT NULL,
                exact_url TEXT NOT NULL
            );
            """
        )
        connection.execute(
            "INSERT INTO snapshots VALUES (?, ?, ?, ?)",
            ("run", "query", "geo", "phase8-v1"),
        )
        connection.execute(
            "INSERT INTO observations VALUES (?, ?, ?, ?, ?)",
            ("run", "query", "geo", "101", "https://hh.ru/vacancy/101"),
        )
        if conflicting_url:
            connection.execute(
                "INSERT INTO observations VALUES (?, ?, ?, ?, ?)",
                ("run", "query", "geo", "101", "https://hh.ru/vacancy/101?from=conflict"),
            )
        connection.commit()
    finally:
        connection.close()


def test_phase9_read_only_adapter_does_not_mutate_database(tmp_path: Path) -> None:
    path = tmp_path / "phase9.sqlite3"
    _seed_phase9_db(path)
    before = _sha256(path)

    store = Phase9ReadOnlyStore(path)
    assert store.snapshot_scope_revision(run_id="run", query_id="query", partition_id="geo") == "phase8-v1"
    assert store.seen_ids(run_id="run", query_id="query", partition_id="geo") == ("101",)
    assert store.exact_url_for(run_id="run", vacancy_id="101") == "https://hh.ru/vacancy/101"

    assert _sha256(path) == before


def test_phase10_read_only_adapter_does_not_mutate_database(tmp_path: Path) -> None:
    path = tmp_path / "phase10.sqlite3"
    writable = Phase10GroundTruthStore(path)
    _record(
        writable,
        "101",
        label=GroundTruthLabel.IRRELEVANT,
        reason=PHASE11_IRRELEVANT_REASON,
    )
    before = _sha256(path)

    reader = Phase10ReadOnlyAuditStore(path)
    assert reader.latest_evidence("101") is not None
    assert len(reader.judgments("101")) == 1

    assert _sha256(path) == before


def test_phase10_review_store_must_already_exist(tmp_path: Path) -> None:
    missing = tmp_path / "wrong-new.sqlite3"

    with pytest.raises(Phase11InputError, match="existing"):
        open_existing_phase10_review_store(missing)

    assert not missing.exists()


def test_phase9_conflicting_exact_url_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "phase9.sqlite3"
    _seed_phase9_db(path, conflicting_url=True)
    store = Phase9ReadOnlyStore(path)

    with pytest.raises(Phase11IntegrityError, match="canonical exact URL"):
        store.exact_url_for(run_id="run", vacancy_id="101")


def test_invalid_relevant_reason_blocks_completion(tmp_path: Path) -> None:
    selection = _selection("101")
    contract = _contract("101")
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    _record(
        store,
        "101",
        label=GroundTruthLabel.RELEVANT,
        reason="phase11-out-of-scope",
    )

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)

    assert report.state is Phase11AuditState.INCOMPLETE
    assert report.invalid_reason_count == 1
    assert "INVALID_REASON_CODES" in report.blocking_reasons


def test_uncertain_interactive_choice_is_deferred_not_immutably_recorded(tmp_path: Path) -> None:
    selection = _selection("101")
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    store.store_evidence(_evidence("101"))

    result = review_pending_sample(
        selection=selection,
        phase9_store=object(),  # exact URL is not needed because evidence already exists
        phase10_store=store,
        fetcher=None,
        run_id="run",
        max_items=1,
        inter_request_delay_seconds=2.0,
        input_fn=lambda _prompt: "u",
        output_fn=lambda _line: None,
        sleeper=lambda _seconds: None,
        clock=lambda: NOW,
    )

    assert result.processed_count == 0
    assert result.remaining_count == 1
    assert store.judgments("101") == ()


def test_existing_capability_evidence_is_reused_without_network(tmp_path: Path) -> None:
    selection = _selection("101")
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    store.store_evidence(_evidence("101"))

    result = review_pending_sample(
        selection=selection,
        phase9_store=object(),
        phase10_store=store,
        fetcher=None,
        run_id="run",
        max_items=1,
        inter_request_delay_seconds=2.0,
        input_fn=lambda _prompt: "x",
        output_fn=lambda _line: None,
        sleeper=lambda _seconds: None,
        clock=lambda: NOW,
    )

    assert result.processed_count == 1
    assert result.remaining_count == 0
    judgments = store.judgments("101")
    assert len(judgments) == 1
    assert judgments[0].origin is GroundTruthOrigin.CONTROL_ONLY


class _FakeCircuit:
    is_open = False
    failure = None


class _FailingFetcher:
    def __init__(self) -> None:
        self.circuit = _FakeCircuit()
        self.calls = 0

    def fetch(self, _request):
        self.calls += 1
        return ExactFetchOutcome(
            evidence=None,
            failure=FailureKind.TRANSPORT_HTTP_FAILED,
            attempts=1,
        )


class _FakePhase9:
    def exact_url_for(self, *, run_id: str, vacancy_id: str) -> str:
        return f"https://hh.ru/vacancy/{vacancy_id}"


def test_network_failure_stops_review_without_advancing_to_next_item(tmp_path: Path) -> None:
    selection = _selection("101", "102")
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    fetcher = _FailingFetcher()

    result = review_pending_sample(
        selection=selection,
        phase9_store=_FakePhase9(),
        phase10_store=store,
        fetcher=fetcher,  # type: ignore[arg-type]
        run_id="run",
        max_items=2,
        inter_request_delay_seconds=2.0,
        input_fn=lambda _prompt: "x",
        output_fn=lambda _line: None,
        sleeper=lambda _seconds: None,
        clock=lambda: NOW,
    )

    assert fetcher.calls == 1
    assert result.processed_count == 0
    assert result.remaining_count == 2
    assert result.failure == FailureKind.TRANSPORT_HTTP_FAILED.value


def test_safe_aggregate_does_not_echo_credential_like_jd(tmp_path: Path) -> None:
    selection = _selection("101")
    contract = _contract("101")
    store = Phase10GroundTruthStore(tmp_path / "gt.sqlite3")
    item = _evidence("101", body="Cookie: hhtoken=secret _xsrf=private")
    digest = store.store_evidence(item)
    store.record_judgment(
        GroundTruthJudgment(
            vacancy_id="101",
            evidence_digest=digest,
            origin=GroundTruthOrigin.CONTROL_ONLY,
            label=GroundTruthLabel.IRRELEVANT,
            reason_code=PHASE11_IRRELEVANT_REASON,
            adjudicated_at=NOW,
        )
    )

    report = build_audit_report(selection=selection, phase10_store=store, contract=contract)
    serialized = str(report.as_dict())

    assert "hhtoken" not in serialized.lower()
    assert "_xsrf" not in serialized.lower()
    assert "cookie:" not in serialized.lower()
