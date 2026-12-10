from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

import hh_retrieval.phase9 as phase9
import hh_retrieval.phase9_cli as phase9_cli
from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial, parse_session_input
from hh_retrieval.contracts import FailureKind, PageCompletion, ParsedSearchPage, RawVacancyCard, SearchRequest
from hh_retrieval.phase3 import TransportAFetchOutcome
from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase6 import PartitionConvergenceRunner
from hh_retrieval.phase8 import load_manifest as load_phase8_manifest
from hh_retrieval.runtime import CI_ENV_KEYS, RuntimePolicy

PLAN_V2_PATH = (Path(__file__).resolve().parents[1] / "config/phase9_representative_plan_v2.json")
PHASE8_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")


def _policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def _material() -> SessionMaterial:
    return SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "PHASE9_DIAGNOSTIC_SECRET_DO_NOT_EMIT"},
    )


class FastPartitionConvergenceRunner(PartitionConvergenceRunner):
    def __init__(self, **kwargs):
        kwargs["sleeper"] = lambda _seconds: None
        super().__init__(**kwargs)


class TwoFailureClient:
    """First partition fails on page 1 with parse drift; second fails on page 0 transport."""

    def __init__(self, material, *, circuit, **kwargs):
        self.circuit = circuit
        self._partition_order: list[tuple[str, str]] = []
        self._diagnostics: dict[tuple[str, str, int], str] = {}

    def safe_diagnostic_for(self, request: SearchRequest) -> str | None:
        return self._diagnostics.get((request.query_id, request.partition_id, request.page_index))

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        key = (request.query_id, request.partition_id)
        if key not in self._partition_order:
            self._partition_order.append(key)
        ordinal = self._partition_order.index(key)
        diag_key = (request.query_id, request.partition_id, request.page_index)

        if ordinal == 0 and request.page_index == 0:
            seed = sum(ord(ch) for ch in request.query_id + request.partition_id)
            base = 30_000_000 + seed * 100
            cards = tuple(
                RawVacancyCard(
                    vacancy_id=str(base + offset + 1),
                    title="Synthetic diagnostic title",
                    company_name="Synthetic employer",
                    area="Synthetic area",
                    exact_url=f"https://hh.ru/vacancy/{base + offset + 1}",
                    retrieved_at=datetime(2026, 8, 22, tzinfo=UTC),
                    source_query_ids=(request.query_id,),
                    transport="transport_a",
                    published_at=datetime(2026, 8, 22, tzinfo=UTC)
                    - timedelta(minutes=offset),
                )
                for offset in range(50)
            )
            return TransportAFetchOutcome(
                ParsedSearchPage(
                    request=request,
                    cards=cards,
                    completion=PageCompletion.OK,
                    failure=None,
                ),
                attempts=1,
            )

        if ordinal == 0:
            self._diagnostics[diag_key] = "search_schema_parse_drift"
            return TransportAFetchOutcome(
                ParsedSearchPage(
                    request=request,
                    cards=(),
                    completion=PageCompletion.FAILED,
                    failure=FailureKind.PARSE_DRIFT,
                ),
                attempts=1,
            )

        self._diagnostics[diag_key] = "transport_read_timeout"
        return TransportAFetchOutcome(
            ParsedSearchPage(
                request=request,
                cards=(),
                completion=PageCompletion.FAILED,
                failure=FailureKind.TRANSPORT_HTTP_FAILED,
            ),
            attempts=2,
        )


class ReadErrorResponse:
    status = 200

    def __init__(self, url: str) -> None:
        self._url = url

    def read(self, size: int = -1) -> bytes:
        raise OSError("PHASE9_EXCEPTION_SECRET_DO_NOT_EMIT")

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        return None


class QueueOpener:
    def __init__(self, *responses: ReadErrorResponse) -> None:
        self.responses = list(responses)

    def open(self, request, *, timeout: float):
        return self.responses.pop(0)


def _allow_synthetic_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in CI_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _request() -> SearchRequest:
    return SearchRequest(
        query_id="phase9-diagnostic-read",
        partition_id="moscow_accepted_formats",
        url=(
            "https://hh.ru/search/vacancy?text=Project+Manager&area=1"
            "&work_format=REMOTE&order_by=publication_time&search_period=30"
            "&items_on_page=50&no_magic=true&page=0"
        ),
        page_index=0,
    )


def test_v2_preflight_refreshes_evidence_without_changing_phase8_scope(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = phase9_cli.main(
        [
            "preflight",
            "--plan",
            str(PLAN_V2_PATH),
            "--phase8-manifest",
            str(PHASE8_PATH),
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    summary = json.loads(captured.out)
    assert summary["state"] == "PHASE9_PREFLIGHT_PASS"
    assert summary["plan_revision"] == "phase9-v2"
    assert summary["materialization_evidence_revision"] == "hh-current-surface-20260822-v1"
    assert summary["materialization_observed_on"] == "2026-08-22"
    assert summary["phase8_manifest_fingerprint"] == (
        "sha256:5c6aa1f1496924988ffb5dda89e5d6b8a3f226821c167541be0654c73cff58ca"
    )
    assert summary["total_partition_count"] == 8
    assert summary["max_page"] == 3


def test_health_circuit_requires_consecutive_surface_failures() -> None:
    circuit = phase9_cli.Phase9HealthCircuit(threshold=2)
    circuit.observe(FailureKind.TRANSPORT_HTTP_FAILED)
    assert circuit.failure_streak == 1
    assert not circuit.is_open
    circuit.observe(None)
    assert circuit.failure_streak == 0
    circuit.observe(FailureKind.PARSE_DRIFT)
    assert not circuit.is_open
    circuit.observe(FailureKind.TRANSPORT_HTTP_FAILED)
    assert circuit.is_open
    assert circuit.reason == "REPEATED_TRANSPORT_OR_PARSE_FAILURES"


def test_v2_report_locates_failure_and_health_circuit_stops_waste(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    plan = phase9_cli.load_plan_v2(PLAN_V2_PATH, phase8_manifest=manifest)
    monkeypatch.setattr(phase9_cli, "Phase9TransportAClient", TwoFailureClient)
    monkeypatch.setattr(phase9, "PartitionConvergenceRunner", FastPartitionConvergenceRunner)
    progress: list[str] = []

    report = phase9_cli.run_representative_corpus_v2(
        plan=plan,
        phase8_manifest=manifest,
        session_material=_material(),
        run_id="phase9-diagnostic-two-failures",
        store=SQLiteRetrievalStore(tmp_path / "diagnostic.sqlite3"),
        policy=_policy(),
        inter_page_delay_seconds=2,
        current_date=date(2026, 8, 22),
        progress=progress.append,
    )

    assert not report.passed
    assert report.scheduled_partition_count == 8
    assert report.attempted_partition_count == 2
    assert report.health_circuit_open
    assert report.health_circuit_reason == "REPEATED_TRANSPORT_OR_PARSE_FAILURES"
    assert report.health_failure_streak == 2
    assert "HEALTH_CIRCUIT_OPEN" in report.acceptance_failures
    assert "NOT_ALL_REPRESENTATIVE_PARTITIONS_ATTEMPTED" in report.acceptance_failures

    first, second = report.partitions
    assert first.failure == FailureKind.PARSE_DRIFT.value
    assert first.failed_stage == "traversal"
    assert first.failed_page_index == 1
    assert first.attempts == 1
    assert first.diagnostic_reason == "search_schema_parse_drift"
    assert second.failure == FailureKind.TRANSPORT_HTTP_FAILED.value
    assert second.failed_stage == "traversal"
    assert second.failed_page_index == 0
    assert second.attempts == 2
    assert second.diagnostic_reason == "transport_read_timeout"

    assert any("partition=1/8" in line and "stage=traversal" in line for line in progress)
    assert any("health_circuit=open" in line for line in progress)
    safe = json.dumps(report.as_dict(), ensure_ascii=False)
    assert "PHASE9_DIAGNOSTIC_SECRET_DO_NOT_EMIT" not in safe
    assert "https://hh.ru/search/vacancy" not in safe
    assert "selected_ids" not in safe


def test_transport_diagnostic_is_allowlisted_and_never_uses_exception_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_synthetic_transport(monkeypatch)
    request = _request()
    opener = QueueOpener(ReadErrorResponse(request.url), ReadErrorResponse(request.url))
    client = phase9_cli.Phase9TransportAClient(
        parse_session_input("Cookie: hhtoken=synthetic"),
        policy=_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    outcome = client.fetch(request)
    diagnostic = client.safe_diagnostic_for(request)

    assert outcome.page.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert outcome.attempts == 2
    assert diagnostic == "transport_read_oserror"
    assert "PHASE9_EXCEPTION_SECRET_DO_NOT_EMIT" not in diagnostic


def test_v2_cli_restores_base_phase9_contract_after_call(monkeypatch: pytest.MonkeyPatch) -> None:
    original_transport = phase9.TransportAClient
    original_runner = phase9.run_representative_corpus
    original_validate = phase9.validate_plan
    original_revision = phase9.PHASE9_EVIDENCE_REVISION
    original_date = phase9.PHASE9_EVIDENCE_DATE
    observed: list[tuple[object, object, object, str, date]] = []

    def fake_main(argv: list[str] | None = None) -> int:
        observed.append(
            (
                phase9.TransportAClient,
                phase9.run_representative_corpus,
                phase9.validate_plan,
                phase9.PHASE9_EVIDENCE_REVISION,
                phase9.PHASE9_EVIDENCE_DATE,
            )
        )
        return 11

    monkeypatch.setattr(phase9, "main", fake_main)
    assert phase9_cli.main(["preflight"]) == 11
    assert observed[0][0] is phase9_cli.Phase9TransportAClient
    assert observed[0][1] is phase9_cli.run_representative_corpus_v2
    assert observed[0][2] is phase9_cli.validate_plan_v2
    assert observed[0][3] == "hh-current-surface-20260822-v1"
    assert observed[0][4] == date(2026, 8, 22)
    assert phase9.TransportAClient is original_transport
    assert phase9.run_representative_corpus is original_runner
    assert phase9.validate_plan is original_validate
    assert phase9.PHASE9_EVIDENCE_REVISION == original_revision
    assert phase9.PHASE9_EVIDENCE_DATE == original_date
