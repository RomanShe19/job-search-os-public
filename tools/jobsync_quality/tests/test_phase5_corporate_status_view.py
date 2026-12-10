from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import pytest

from jobsync_quality import phase5_corporate_status_view as status_view


def _projection() -> dict[str, object]:
    return {
        "schema_version": 1,
        "read_model_version": 1,
        "state": "PASS_PHASE4_CORPORATE_SOURCE_HEALTH_READ_MODEL",
        "evaluated_at": "2026-09-19T19:34:15Z",
        "read_only": True,
        "historical_program_verdict": {
            "state": "PASS_PRODUCTIONIZATION",
            "milestone": "P",
            "historical_as_of": True,
        },
        "current_operational_health": {
            "state": "CURRENT_REPRESENTATIVE_TRUSTED_2_OF_2",
            "representative_current_trusted_count": 2,
            "representative_source_count": 2,
            "historical_milestone_p_rewritten": False,
        },
        "sources": [
            {
                "source_id": "corp-avito",
                "target_authority_generation": 1,
                "production_authority_historical": True,
                "current_effective_trust_status": "TRUSTED_FOR_COVERAGE",
                "current_health_reason": "FRESH_PASS",
                "latest_revalidation_digest_or_NONE": "a" * 64,
                "revalidation_expires_at_or_NONE": "2026-09-20T19:00:45Z",
                "automated_batch_coverage_authority": False,
            },
            {
                "source_id": "corp-sber",
                "target_authority_generation": 1,
                "production_authority_historical": True,
                "current_effective_trust_status": "TRUSTED_FOR_COVERAGE",
                "current_health_reason": "FRESH_PASS",
                "latest_revalidation_digest_or_NONE": "b" * 64,
                "revalidation_expires_at_or_NONE": "2026-09-20T07:00:46Z",
                "automated_batch_coverage_authority": False,
            },
            {
                "source_id": "corp-yandex",
                "target_authority_generation": 0,
                "production_authority_historical": False,
                "current_effective_trust_status": "PILOT_ONLY",
                "current_health_reason": "UNPROVEN_SINGLE_PAGE_TERMINAL",
                "latest_revalidation_digest_or_NONE": None,
                "accepted_pilot_evidence_digest": "c" * 64,
                "revalidation_expires_at_or_NONE": None,
                "automated_batch_coverage_authority": False,
            },
        ],
        "authority_boundary": {
            "source_sweep_log_authority": False,
            "pipeline_authority": False,
            "application_log_authority": False,
            "eligibility_fit_ready_authority": False,
            "employer_site_write_authority": False,
            "auto_apply_authority": False,
        },
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "projection_digest": "d" * 64,
    }


def _source(projection: dict[str, object], source_id: str) -> dict[str, object]:
    sources = projection["sources"]
    assert isinstance(sources, list)
    for item in sources:
        assert isinstance(item, dict)
        if item.get("source_id") == source_id:
            return item
    raise AssertionError(f"missing source: {source_id}")


def test_default_view_is_compact_and_hides_provenance_noise() -> None:
    text = status_view.render_status(_projection())

    assert "JobSync — корпоративные источники" in text
    assert "[OK] Avito — работает" in text
    assert "[OK] Сбер — работает" in text
    assert "[PILOT] Яндекс — пилот" in text
    assert "2/2 production-источников" in text
    assert "evidence_digest" not in text
    assert "projection_digest" not in text


def test_details_expose_exact_provenance_without_changing_authority() -> None:
    text = status_view.render_status(_projection(), details=True)

    assert "corp-avito: generation=1" in text
    assert f"evidence_digest={'a' * 64}" in text
    assert f"evidence_digest={'b' * 64}" in text
    assert f"evidence_digest={'c' * 64}" in text
    assert f"projection_digest={'d' * 64}" in text
    assert "эта команда ничего не засчитывает автоматически" in text


def test_ascii_transport_roundtrips_russian_ux_without_native_encoding_dependency() -> None:
    raw = status_view.render_transport_json(_projection())

    assert raw.isascii()
    payload = json.loads(raw)
    assert payload["state"] == "PASS_PHASE5_CORPORATE_STATUS_TRANSPORT"
    lines = payload["lines"]
    assert isinstance(lines, list)
    text = "\n".join(lines)
    assert "JobSync — корпоративные источники" in text
    assert "[OK] Сбер — работает" in text
    assert "[PILOT] Яндекс — пилот" in text


def test_stale_source_is_never_presented_as_working() -> None:
    projection = _projection()
    avito = _source(projection, "corp-avito")
    avito["current_effective_trust_status"] = "STALE_REVALIDATION"
    avito["current_health_reason"] = "REVALIDATION_EXPIRED"
    avito["revalidation_expires_at_or_NONE"] = "2026-09-19T18:00:00Z"
    current = projection["current_operational_health"]
    assert isinstance(current, dict)
    current["representative_current_trusted_count"] = 1

    text = status_view.render_status(projection)

    assert "[STALE] Avito — требует перепроверки" in text
    assert "[OK] Avito" not in text
    assert "1/2 production-источников" in text


def test_yandex_cannot_be_elevated_to_production_trust() -> None:
    projection = _projection()
    yandex = _source(projection, "corp-yandex")
    yandex["current_effective_trust_status"] = "TRUSTED_FOR_COVERAGE"
    yandex["production_authority_historical"] = True

    with pytest.raises(
        status_view.Phase5CorporateStatusViewError,
        match="Yandex must remain pilot-only",
    ):
        status_view.render_status(projection)


def test_any_write_authority_fails_closed() -> None:
    projection = _projection()
    authority = projection["authority_boundary"]
    assert isinstance(authority, dict)
    authority["pipeline_authority"] = True

    with pytest.raises(
        status_view.Phase5CorporateStatusViewError,
        match="unexpected Phase-5 authority: pipeline_authority",
    ):
        status_view.render_status(projection)


def test_any_reported_mutation_fails_closed() -> None:
    projection = _projection()
    projection["source_sweep_log_mutation_count"] = 1

    with pytest.raises(
        status_view.Phase5CorporateStatusViewError,
        match="unexpected mutation count: source_sweep_log_mutation_count",
    ):
        status_view.render_status(projection)


def test_accepted_source_set_must_be_exact() -> None:
    projection = _projection()
    sources = projection["sources"]
    assert isinstance(sources, list)
    sources.pop()

    with pytest.raises(
        status_view.Phase5CorporateStatusViewError,
        match="accepted source set drifted",
    ):
        status_view.render_status(projection)


def test_phase5_view_module_has_no_write_primitives() -> None:
    tree = ast.parse(inspect.getsource(status_view))
    forbidden_names = {"open", "materialize_exact", "_write_exact"}
    forbidden_attributes = {
        "mkdir",
        "rename",
        "replace",
        "unlink",
        "write_bytes",
        "write_text",
    }
    observed: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in forbidden_names:
            observed.append(node.func.id)
        if isinstance(node.func, ast.Attribute) and node.func.attr in forbidden_attributes:
            observed.append(node.func.attr)

    assert observed == []


def test_phase5_windows_powershell_entrypoints_are_ascii_safe() -> None:
    quality_root = Path(__file__).resolve().parents[1]
    repo_root = quality_root.parents[1]
    entrypoints = (
        repo_root / "jobsync.ps1",
        quality_root / "scripts" / "run_jobsync_phase5_status_ux_acceptance_v1.ps1",
    )

    for path in entrypoints:
        path.read_bytes().decode("ascii")

    root_script = (repo_root / "jobsync.ps1").read_text(encoding="ascii")
    assert '"--transport-json"' in root_script
    assert "ConvertFrom-Json" in root_script
