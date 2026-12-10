from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

import pytest

import hh_retrieval.phase9 as phase9
from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.contracts import PageCompletion, ParsedSearchPage, RawVacancyCard
from hh_retrieval.phase3 import TransportAFetchOutcome
from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase6 import PartitionConvergenceRunner
from hh_retrieval.phase8 import load_manifest as load_phase8_manifest
from hh_retrieval.phase9 import (
    PHASE9_EVIDENCE_DATE,
    Phase9InputError,
    Phase9IntegrityError,
    build_preflight_summary,
    load_plan,
    materialize_partitions,
    plan_fingerprint,
    plan_from_mapping,
    run_representative_corpus,
    validate_plan,
)
from hh_retrieval.runtime import RuntimePolicy, is_allowed_hh_host

PLAN_PATH = (Path(__file__).resolve().parents[1] / "config/phase9_representative_plan_v1.json")
PHASE8_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")


def raw_plan() -> dict[str, object]:
    return json.loads(PLAN_PATH.read_text(encoding="utf-8"))


def loaded():
    manifest = load_phase8_manifest(PHASE8_PATH)
    return manifest, load_plan(PLAN_PATH, phase8_manifest=manifest)


def test_canonical_phase9_preflight_passes() -> None:
    manifest, plan = loaded()
    summary = build_preflight_summary(plan, phase8_manifest=manifest)

    assert summary.state == "PHASE9_PREFLIGHT_PASS"
    assert summary.plan_revision == "phase9-v1"
    assert summary.precision_partition_count == 6
    assert summary.control_partition_count == 2
    assert summary.total_partition_count == 8
    assert summary.geography_lane_ids == (
        "moscow_accepted_formats",
        "russia_remote",
    )
    assert summary.max_page == 3
    assert summary.minimum_unique_ids == 200
    assert summary.minimum_completed_partitions == 1
    assert summary.sample_algorithm == "sha256_seed_rank_v1"
    assert summary.plan_fingerprint.startswith("sha256:")


def test_materialized_urls_use_allowlisted_current_hh_web_contract() -> None:
    manifest, plan = loaded()
    partitions = materialize_partitions(plan, phase8_manifest=manifest)

    for partition in partitions:
        parsed = urlparse(partition.base_url)
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        params: dict[str, list[str]] = {}
        for key, value in pairs:
            params.setdefault(key, []).append(value)

        assert parsed.scheme == "https"
        assert parsed.hostname == "hh.ru"
        assert parsed.path == "/search/vacancy"
        assert params["order_by"] == ["publication_time"]
        assert params["search_period"] == ["30"]
        assert "period" not in params
        assert params["items_on_page"] == ["50"]
        assert params["no_magic"] == ["true"]

        if partition.partition_id == "moscow_accepted_formats":
            assert params["area"] == ["1"]
            assert params["work_format"] == ["ON_SITE", "HYBRID", "REMOTE"]
            assert "FIELD_WORK" not in params["work_format"]
        else:
            assert params["area"] == ["113"]
            assert params["work_format"] == ["REMOTE"]

        if partition.kind == "precision":
            assert len(params["text"]) == 1
            assert "professional_role" not in params
        else:
            assert "text" not in params
            assert params["professional_role"] == ["107"]


def test_runtime_transport_remains_hh_html_only() -> None:
    assert is_allowed_hh_host("hh.ru")
    assert not is_allowed_hh_host("api.hh.ru")


def test_plan_fingerprint_is_order_invariant_for_declared_sets() -> None:
    manifest, plan = loaded()
    reordered = raw_plan()
    representative = reordered["representative"]
    assert isinstance(representative, dict)
    representative["precision_lane_ids"] = list(
        reversed(representative["precision_lane_ids"])
    )
    parsed = plan_from_mapping(reordered)
    validate_plan(parsed, phase8_manifest=manifest)
    assert plan_fingerprint(parsed) == plan_fingerprint(plan)


@pytest.mark.parametrize(
    ("mutator", "match"),
    [
        (
            lambda data: data["materialization"].__setitem__("web_path", "/vacancies/x"),
            "HTML search path",
        ),
        (
            lambda data: data["materialization"].__setitem__("order_by", "relevance"),
            "order_by",
        ),
        (
            lambda data: data["materialization"].__setitem__("search_period_days", 31),
            "30 days",
        ),
        (
            lambda data: data["representative"].__setitem__("max_page", 10),
            "max_page",
        ),
    ],
)
def test_materialization_and_page_cap_cannot_be_relaxed(mutator, match: str) -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    data = raw_plan()
    mutator(data)
    plan = plan_from_mapping(data)
    with pytest.raises((Phase9InputError, Phase9IntegrityError), match=match):
        validate_plan(plan, phase8_manifest=manifest)


def test_unknown_plan_fields_fail_closed() -> None:
    data = raw_plan()
    data["post_hoc_override"] = True
    with pytest.raises(Phase9InputError, match="post_hoc_override"):
        plan_from_mapping(data)


def test_phase8_manifest_fingerprint_mismatch_fails_closed() -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    data = raw_plan()
    data["phase8_manifest_fingerprint"] = "sha256:" + "0" * 64
    plan = plan_from_mapping(data)
    with pytest.raises(Phase9IntegrityError, match="fingerprint"):
        validate_plan(plan, phase8_manifest=manifest)


def test_unverified_control_role_cannot_enter_plan() -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    data = raw_plan()
    materialization = data["materialization"]
    assert isinstance(materialization, dict)
    roles = materialization["control_professional_roles"]
    assert isinstance(roles, dict)
    roles["project_management"] = ["108"]
    plan = plan_from_mapping(data)
    with pytest.raises(Phase9InputError, match="unverified"):
        validate_plan(plan, phase8_manifest=manifest)


def test_field_work_cannot_be_added_to_moscow_accepted_formats() -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    data = raw_plan()
    materialization = data["materialization"]
    assert isinstance(materialization, dict)
    geography = materialization["geography"]
    assert isinstance(geography, dict)
    moscow = geography["moscow_accepted_formats"]
    assert isinstance(moscow, dict)
    moscow["work_formats"].append("FIELD_WORK")
    plan = plan_from_mapping(data)
    with pytest.raises(Phase9InputError, match="Moscow materialization"):
        validate_plan(plan, phase8_manifest=manifest)


class StableFakeClient:
    def __init__(self, material, *, circuit, **kwargs):
        self.circuit = circuit

    def fetch(self, request):
        if request.page_index == 3:
            cards = ()
        else:
            key = sum(ord(ch) for ch in (request.query_id + request.partition_id))
            base = 1_000_000 + key * 1000 + request.page_index * 50
            cards = tuple(
                RawVacancyCard(
                    vacancy_id=str(base + offset + 1),
                    title="Synthetic representative title",
                    company_name="Synthetic employer",
                    area="Synthetic area",
                    exact_url=f"https://hh.ru/vacancy/{base + offset + 1}",
                    retrieved_at=datetime(2026, 8, 21, tzinfo=UTC),
                    source_query_ids=(request.query_id,),
                    transport="transport_a",
                    published_at=(
                        datetime(2026, 8, 21, tzinfo=UTC)
                        - timedelta(
                            minutes=(
                                request.page_index * 100
                                + offset
                                + (key % 10_000)
                            )
                        )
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


class FastPartitionConvergenceRunner(PartitionConvergenceRunner):
    def __init__(self, **kwargs):
        kwargs["sleeper"] = lambda _: None
        super().__init__(**kwargs)


def test_synthetic_representative_runner_can_pass_without_exposing_raw_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, plan = loaded()
    monkeypatch.setattr(phase9, "TransportAClient", StableFakeClient)
    monkeypatch.setattr(
        phase9, "PartitionConvergenceRunner", FastPartitionConvergenceRunner
    )
    material = SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"x": "fixture"},
    )
    report = run_representative_corpus(
        plan=plan,
        phase8_manifest=manifest,
        session_material=material,
        run_id="phase9-synthetic-pass",
        store=SQLiteRetrievalStore(tmp_path / "phase9.sqlite"),
        policy=RuntimePolicy(
            execution_mode="local",
            live_hh_enabled=True,
            platform_risk_acknowledged=True,
        ),
        inter_page_delay_seconds=2,
        current_date=PHASE9_EVIDENCE_DATE,
    )

    assert report.passed
    assert report.scheduled_partition_count == 8
    assert report.attempted_partition_count == 8
    assert report.completed_partition_count == 8
    assert report.corpus_unique_id_count >= 200
    assert report.control_only_id_count > 0
    safe = json.dumps(report.as_dict(), ensure_ascii=False)
    assert "IT Project Manager" not in safe
    assert "Менеджер по внедрению" not in safe
    assert "https://hh.ru/search/vacancy" not in safe
    assert '"selected_ids"' not in safe


def test_preflight_summary_does_not_expose_query_values() -> None:
    manifest, plan = loaded()
    safe = json.dumps(
        build_preflight_summary(plan, phase8_manifest=manifest).as_dict(),
        ensure_ascii=False,
    )
    assert "IT Project Manager" not in safe
    assert "Delivery Manager" not in safe
    assert "Менеджер по внедрению" not in safe
    assert "professional_role=107" not in safe
