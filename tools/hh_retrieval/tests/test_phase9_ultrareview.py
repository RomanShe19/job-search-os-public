from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

import hh_retrieval.phase9 as phase9
from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.contracts import (
    FailureKind,
    PageCompletion,
    ParsedSearchPage,
    RawVacancyCard,
)
from hh_retrieval.phase3 import TransportAFetchOutcome
from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase6 import PartitionConvergenceRunner
from hh_retrieval.phase8 import load_manifest as load_phase8_manifest
from hh_retrieval.phase9 import (
    PHASE9_EVIDENCE_DATE,
    Phase9InputError,
    Phase9IntegrityError,
    _validate_materialized_url,
    _validate_new_output_path,
    load_plan,
    materialize_partitions,
    plan_from_mapping,
    run_representative_corpus,
    validate_plan,
)
from hh_retrieval.runtime import RuntimePolicy

PLAN_PATH = (Path(__file__).resolve().parents[1] / "config/phase9_representative_plan_v1.json")
PHASE8_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")


def raw_plan() -> dict[str, object]:
    return json.loads(PLAN_PATH.read_text(encoding="utf-8"))


def loaded():
    manifest = load_phase8_manifest(PHASE8_PATH)
    return manifest, load_plan(PLAN_PATH, phase8_manifest=manifest)


class FastPartitionConvergenceRunner(PartitionConvergenceRunner):
    def __init__(self, **kwargs):
        kwargs["sleeper"] = lambda _: None
        super().__init__(**kwargs)


class ChallengeClient:
    def __init__(self, material, *, circuit, **kwargs):
        self.circuit = circuit

    def fetch(self, request):
        self.circuit.observe(FailureKind.SESSION_CHALLENGED)
        return TransportAFetchOutcome(
            ParsedSearchPage(
                request=request,
                cards=(),
                completion=PageCompletion.FAILED,
                failure=FailureKind.SESSION_CHALLENGED,
            ),
            attempts=1,
        )


class NoEmptyBoundaryClient:
    def __init__(self, material, *, circuit, **kwargs):
        self.circuit = circuit

    def fetch(self, request):
        key = sum(ord(ch) for ch in (request.query_id + request.partition_id))
        base = 10_000_000 + key * 1000 + request.page_index * 50
        cards = tuple(
            RawVacancyCard(
                vacancy_id=str(base + offset + 1),
                title="Synthetic no-empty title",
                company_name="Synthetic employer",
                area="Synthetic area",
                exact_url=f"https://hh.ru/vacancy/{base + offset + 1}",
                retrieved_at=datetime(2026, 8, 21, tzinfo=UTC),
                source_query_ids=(request.query_id,),
                transport="transport_a",
                published_at=(
                    datetime(2026, 8, 21, tzinfo=UTC)
                    - timedelta(minutes=request.page_index * 100 + offset + key)
                ),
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


def material() -> SessionMaterial:
    return SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "ULTRAREVIEW_SECRET_DO_NOT_EMIT"},
    )


def policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def test_challenge_opens_shared_circuit_and_stops_remaining_partitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, plan = loaded()
    monkeypatch.setattr(phase9, "TransportAClient", ChallengeClient)
    monkeypatch.setattr(
        phase9, "PartitionConvergenceRunner", FastPartitionConvergenceRunner
    )
    report = run_representative_corpus(
        plan=plan,
        phase8_manifest=manifest,
        session_material=material(),
        run_id="phase9-challenge",
        store=SQLiteRetrievalStore(tmp_path / "challenge.sqlite"),
        policy=policy(),
        inter_page_delay_seconds=2,
        current_date=PHASE9_EVIDENCE_DATE,
    )

    assert not report.passed
    assert report.circuit_open
    assert report.circuit_failure == FailureKind.SESSION_CHALLENGED.value
    assert report.attempted_partition_count == 1
    assert "PROTECTION_OR_SESSION_CIRCUIT_OPEN" in report.acceptance_failures
    assert "NOT_ALL_REPRESENTATIVE_PARTITIONS_ATTEMPTED" in report.acceptance_failures
    assert "ULTRAREVIEW_SECRET_DO_NOT_EMIT" not in json.dumps(report.as_dict())


def test_no_empty_boundary_never_becomes_phase9_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, plan = loaded()
    monkeypatch.setattr(phase9, "TransportAClient", NoEmptyBoundaryClient)
    monkeypatch.setattr(
        phase9, "PartitionConvergenceRunner", FastPartitionConvergenceRunner
    )
    report = run_representative_corpus(
        plan=plan,
        phase8_manifest=manifest,
        session_material=material(),
        run_id="phase9-no-empty",
        store=SQLiteRetrievalStore(tmp_path / "no-empty.sqlite"),
        policy=policy(),
        inter_page_delay_seconds=2,
        current_date=PHASE9_EVIDENCE_DATE,
    )

    assert not report.passed
    assert report.corpus_unique_id_count >= 200
    assert report.completed_partition_count == 0
    assert "INSUFFICIENT_STRICTLY_COMPLETE_PARTITIONS" in report.acceptance_failures
    assert all(
        partition.completion == "PARTITION_INCOMPLETE"
        for partition in report.partitions
    )


def test_unknown_query_parameter_cannot_be_smuggled_after_materialization() -> None:
    manifest, plan = loaded()
    partition = materialize_partitions(plan, phase8_manifest=manifest)[0]
    tampered = replace(partition, base_url=partition.base_url + "&unknown_filter=1")
    with pytest.raises(Phase9IntegrityError, match="Unknown HH query parameter"):
        _validate_materialized_url(tampered)


def test_duplicate_area_cannot_be_smuggled_after_materialization() -> None:
    manifest, plan = loaded()
    partition = materialize_partitions(plan, phase8_manifest=manifest)[0]
    tampered = replace(partition, base_url=partition.base_url + "&area=113")
    with pytest.raises(Phase9IntegrityError, match="Moscow Phase 9 area mapping"):
        _validate_materialized_url(tampered)


def test_materialization_date_cannot_be_laundered_under_same_evidence_revision() -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    data = raw_plan()
    materialization = data["materialization"]
    assert isinstance(materialization, dict)
    materialization["observed_on"] = "2099-01-01"
    candidate = plan_from_mapping(data)
    with pytest.raises(Phase9InputError, match="evidence date"):
        validate_plan(candidate, phase8_manifest=manifest)


def test_stale_materialization_blocks_live_run_before_transport_construction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, plan = loaded()
    constructed = False

    class MustNotConstructClient:
        def __init__(self, *args, **kwargs):
            nonlocal constructed
            constructed = True
            raise AssertionError("transport must not be constructed for stale evidence")

    monkeypatch.setattr(phase9, "TransportAClient", MustNotConstructClient)
    with pytest.raises(Phase9InputError, match="stale"):
        run_representative_corpus(
            plan=plan,
            phase8_manifest=manifest,
            session_material=material(),
            run_id="phase9-stale-evidence",
            store=SQLiteRetrievalStore(tmp_path / "stale.sqlite"),
            policy=policy(),
            current_date=date(2026, 8, 22),
        )
    assert not constructed


def test_report_path_refuses_symlink_and_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "report.json"
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege is unavailable in this runtime.")
        raise
    with pytest.raises(Phase9InputError, match="symbolic link"):
        _validate_new_output_path(link)
    with pytest.raises(Phase9InputError, match="overwrite"):
        _validate_new_output_path(target)
