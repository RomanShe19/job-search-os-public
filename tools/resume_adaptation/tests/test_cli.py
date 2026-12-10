import json

import pytest

from resume_adaptation.cli import run
from resume_adaptation.errors import ChannelRoutingError


def _payload(
    *,
    operations: list[dict[str, object]],
    opportunity_overrides: dict[str, object] | None = None,
) -> dict[str, object]:
    opportunity: dict[str, object] = {
        "opportunity_id": "OPP-1",
        "vacancy_source_url": "https://hh.ru/vacancy/1",
        "vacancy_fingerprint": "sha256:vacancy",
        "vacancy_evidence_checked_at": "2026-09-10T09:00:00+03:00",
        "application_channel": "HEADHUNTER",
        "source_adaptation_label": "LIGHT",
        "operations": operations,
    }
    if opportunity_overrides:
        opportunity.update(opportunity_overrides)
    return {
        "master": {
            "master_doc_id": "doc-1",
            "master_revision_id": "rev-1",
            "master_content_hash": "sha256:master",
            "facts": [
                {
                    "fact_id": "EXP-1",
                    "text": "Delivered B2B IT implementations.",
                    "source_locator": "master:experience:1",
                    "source_revision": "rev-1",
                    "section_id": "EXPERIENCE",
                }
            ],
        },
        "opportunities": [opportunity],
    }


def _operation() -> dict[str, object]:
    return {
        "op_id": "OP-1",
        "type": "EMPHASIZE",
        "section_id": "EXPERIENCE",
        "fact_refs": ["EXP-1"],
        "vacancy_requirement_refs": ["REQ-1"],
        "rationale": "Relevant accepted fact.",
    }


def _write_payload(tmp_path, payload: dict[str, object]):
    path = tmp_path / "input.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_invalid_spec_has_no_signature_or_materialization(tmp_path) -> None:
    output = run(_write_payload(tmp_path, _payload(operations=[])))["outputs"][0]
    assert output["verification"]["passed"] is False
    assert output["plan_signature"] is None
    assert output["materialization"] is None


def test_verified_current_hh_preserves_existing_materialization_contract(tmp_path) -> None:
    payload = _payload(
        operations=[_operation()],
        opportunity_overrides={
            "current_source": {
                "source": "HeadHunter",
                "source_class": "Агрегатор",
                "exact_url": "https://hh.ru/vacancy/1",
            },
            "existing_application_channels": [],
        },
    )

    output = run(_write_payload(tmp_path, payload))["outputs"][0]

    assert output["verification"]["passed"] is True
    assert output["plan_signature"] is not None
    assert output["spec"]["application_channel"] == "HEADHUNTER"
    assert output["materialization"]["application_channel"] == "HEADHUNTER"
    assert output["materialization"]["requires_channel_native_fork"] is True


def test_verified_materialization_requires_current_source_evidence(tmp_path) -> None:
    payload = _payload(
        operations=[_operation()],
        opportunity_overrides={"existing_application_channels": []},
    )

    with pytest.raises(ValueError, match="CURRENT_SOURCE_REQUIRED"):
        run(_write_payload(tmp_path, payload))


def test_verified_materialization_requires_application_history_reconciliation(tmp_path) -> None:
    payload = _payload(
        operations=[_operation()],
        opportunity_overrides={
            "current_source": {
                "source": "HeadHunter",
                "source_class": "Агрегатор",
                "exact_url": "https://hh.ru/vacancy/1",
            }
        },
    )

    with pytest.raises(ValueError, match="APPLICATION_HISTORY_RECONCILIATION_REQUIRED"):
        run(_write_payload(tmp_path, payload))


def test_cli_opp0038_structural_historical_hh_reroutes_to_direct_employer(tmp_path) -> None:
    current_url = "https://careers.secreate.example/jobs/project-manager"
    payload = _payload(
        operations=[_operation()],
        opportunity_overrides={
            "opportunity_id": "OPP-0038",
            "application_channel": "HEADHUNTER",
            "vacancy_source_url": "https://hh.ru/vacancy/38",
            "current_source": {
                "source": "Secreate Careers",
                "source_class": "Официальный",
                "exact_url": current_url,
            },
            "existing_application_channels": [],
            "direct_delivery": {"mode": "LINK_ONLY"},
        },
    )

    output = run(_write_payload(tmp_path, payload))["outputs"][0]

    assert output["spec"]["vacancy_source_url"] == current_url
    assert output["spec"]["application_channel"] == "DIRECT_EMPLOYER"
    assert output["materialization"]["application_channel"] == "DIRECT_EMPLOYER"
    assert output["materialization"]["requires_channel_native_fork"] is False
    assert "HH_NATIVE_RESUME_FORK" not in output["materialization"]["artifacts"]


def test_cli_historical_direct_employer_reroutes_to_current_hh(tmp_path) -> None:
    current_url = "https://hh.ru/vacancy/123456"
    payload = _payload(
        operations=[_operation()],
        opportunity_overrides={
            "application_channel": "DIRECT_EMPLOYER",
            "vacancy_source_url": "https://careers.example/jobs/123456",
            "current_source": {
                "source": "HeadHunter",
                "source_class": "Агрегатор",
                "exact_url": current_url,
            },
            "existing_application_channels": [],
        },
    )

    output = run(_write_payload(tmp_path, payload))["outputs"][0]

    assert output["spec"]["vacancy_source_url"] == current_url
    assert output["spec"]["application_channel"] == "HEADHUNTER"
    assert output["materialization"]["application_channel"] == "HEADHUNTER"
    assert output["materialization"]["requires_channel_native_fork"] is True


def test_cli_cross_post_guard_runs_before_second_channel_path(tmp_path) -> None:
    payload = _payload(
        operations=[_operation()],
        opportunity_overrides={
            "current_source": {
                "source": "Employer Careers",
                "source_class": "Официальный",
                "exact_url": "https://careers.example/jobs/123",
            },
            "existing_application_channels": ["HEADHUNTER"],
            "direct_delivery": {"mode": "LINK_ONLY"},
        },
    )

    with pytest.raises(ChannelRoutingError, match="CROSS_POST_RECONCILIATION_REQUIRED"):
        run(_write_payload(tmp_path, payload))


def test_cli_unresolved_current_source_fails_closed(tmp_path) -> None:
    payload = _payload(
        operations=[_operation()],
        opportunity_overrides={
            "current_source": {
                "source": "Portal",
                "source_class": "Агрегатор",
                "exact_url": "https://jobs.example/vacancies/123",
            },
            "existing_application_channels": [],
        },
    )

    with pytest.raises(ChannelRoutingError, match="CURRENT_SOURCE_CHANNEL_UNRESOLVED"):
        run(_write_payload(tmp_path, payload))
