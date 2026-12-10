from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

import hh_retrieval.phase9 as phase9
import hh_retrieval.phase9_cli as phase9_cli
from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase8 import load_manifest as load_phase8_manifest
from hh_retrieval.runtime import RuntimePolicy

PHASE8_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")
PLAN_V1_PATH = (Path(__file__).resolve().parents[1] / "config/phase9_representative_plan_v1.json")
PLAN_V2_PATH = (Path(__file__).resolve().parents[1] / "config/phase9_representative_plan_v2.json")


def _material() -> SessionMaterial:
    return SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "PHASE9_ULTRAREVIEW_SECRET_DO_NOT_EMIT"},
    )


def _policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def test_report_boundary_rejects_untrusted_diagnostic_text() -> None:
    malicious = "secret=https://hh.ru/search/vacancy?cookie=PHASE9_SECRET"
    assert phase9_cli._sanitize_diagnostic(malicious) == "diagnostic_unclassified"
    assert phase9_cli._sanitize_diagnostic("transport_read_timeout") == (
        "transport_read_timeout"
    )
    assert phase9_cli._sanitize_diagnostic(None) == "diagnostic_unclassified"


def test_supported_v2_loader_rejects_historical_v1_and_restores_base_contract() -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    original_revision = phase9.PHASE9_EVIDENCE_REVISION
    original_date = phase9.PHASE9_EVIDENCE_DATE
    original_validate = phase9.validate_plan

    with pytest.raises(phase9.Phase9InputError):
        phase9_cli.load_plan_v2(PLAN_V1_PATH, phase8_manifest=manifest)

    assert phase9.PHASE9_EVIDENCE_REVISION == original_revision
    assert phase9.PHASE9_EVIDENCE_DATE == original_date
    assert phase9.validate_plan is original_validate


def test_stale_v2_run_blocks_before_transport_construction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    plan = phase9_cli.load_plan_v2(PLAN_V2_PATH, phase8_manifest=manifest)
    constructed = False

    class MustNotConstruct:
        def __init__(self, *args, **kwargs) -> None:
            nonlocal constructed
            constructed = True
            raise AssertionError("transport must not be constructed for stale evidence")

    monkeypatch.setattr(phase9_cli, "Phase9TransportAClient", MustNotConstruct)
    with pytest.raises(phase9.Phase9InputError, match="stale"):
        phase9_cli.run_representative_corpus_v2(
            plan=plan,
            phase8_manifest=manifest,
            session_material=_material(),
            run_id="phase9-stale-ultrareview",
            store=SQLiteRetrievalStore(tmp_path / "stale.sqlite3"),
            policy=_policy(),
            current_date=date(2026, 8, 23),
            progress=lambda _message: None,
        )
    assert not constructed


def test_health_circuit_does_not_treat_session_or_convergence_as_surface_streak() -> None:
    circuit = phase9_cli.Phase9HealthCircuit(threshold=2)
    circuit.observe(phase9.FailureKind.PARSE_DRIFT)
    assert circuit.failure_streak == 1
    circuit.observe(phase9.FailureKind.SESSION_CHALLENGED)
    assert circuit.failure_streak == 0
    assert not circuit.is_open
    circuit.observe(phase9.FailureKind.TRANSPORT_HTTP_FAILED)
    circuit.observe(phase9.FailureKind.CONVERGENCE_FAILED)
    assert circuit.failure_streak == 0
    assert not circuit.is_open
