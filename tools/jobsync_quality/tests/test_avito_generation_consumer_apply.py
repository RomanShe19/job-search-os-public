from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobsync_quality.avito_generation_consumer_apply import (
    _CONSUMER_EVENT_ID,
    _DOWNSTREAM_MUTATION_KEY,
    AvitoGenerationConsumerApplyError,
    build_consumer_event,
    build_downstream_intake,
    validate_anchor,
    validate_consumer_event,
    validate_downstream_intake,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _packet() -> dict:
    return {
        "payload_digest": (
            "bd38e7b04eae8bf9b4d10d17499f8042ade000dd1394cab6c8a4a0ea62a2eaf0"
        ),
        "records": [
            {
                "record_id": "corp-avito:url:a",
                "source_id": "corp-avito",
                "vacancy_id": "1",
                "exact_url": "https://career.avito.com/vacancies/a/1/",
                "visible_title": "A",
                "source_category": "test",
                "identity_state": "STABLE",
                "qualification_state": "UNASSESSED",
            }
            for _ in range(133)
        ],
    }


def _unique_packet() -> dict:
    packet = _packet()
    packet["records"] = [
        {
            **record,
            "record_id": f"corp-avito:url:{index}",
            "vacancy_id": str(index),
            "exact_url": f"https://career.avito.com/vacancies/a/{index}/",
        }
        for index, record in enumerate(packet["records"], start=1)
    ]
    return packet


def _manifest() -> dict:
    return {
        "payload_digest": (
            "61409d089f051614fa651ff3e46ee58af155ee5e19e0d9a26abef9750c615dae"
        )
    }


def _delivery_event() -> dict:
    return {
        "payload_digest": (
            "45db08b9ec87786e982956201ab8f5922e84ff9539e4ef454e05a5505f4cadb4"
        )
    }


def test_current_consumer_anchor_repo_bindings_are_live() -> None:
    validate_anchor(
        _REPO_ROOT,
        _load("avito_v3_generation1_consumer_apply_anchor_v1.json"),
    )


def test_downstream_intake_is_handoff_only_and_deterministic() -> None:
    packet = _unique_packet()
    first = build_downstream_intake(packet, _manifest(), _delivery_event())
    second = build_downstream_intake(packet, _manifest(), _delivery_event())

    assert first == second
    assert first["owner_schema_ref"] == "jobsync-normalization-intake-v1"
    assert first["owner_scope"] == "HANDOFF_INTAKE_ONLY"
    assert first["intake_state"] == "RECEIVED_FOR_NORMALIZATION"
    assert first["received_observation_count"] == 133
    assert first["eligibility_or_fit_decision_count"] == 0
    assert first["pipeline_mutation_count"] == 0
    assert first["application_log_mutation_count"] == 0
    assert first["external_write_count"] == 0
    assert first["downstream_mutation_key"] == _DOWNSTREAM_MUTATION_KEY


def test_downstream_intake_rejects_application_state_fields() -> None:
    packet = _unique_packet()
    packet["records"][0]["eligibility"] = "PASS"

    with pytest.raises(
        AvitoGenerationConsumerApplyError,
        match="application state fields",
    ):
        build_downstream_intake(packet, _manifest(), _delivery_event())


def test_downstream_intake_rejects_prequalification() -> None:
    packet = _unique_packet()
    packet["records"][0]["qualification_state"] = "READY"

    with pytest.raises(
        AvitoGenerationConsumerApplyError,
        match="cannot pre-qualify",
    ):
        build_downstream_intake(packet, _manifest(), _delivery_event())


def test_consume_pass_advances_exactly_one_watermark_after_readback() -> None:
    packet = _unique_packet()
    intake = build_downstream_intake(packet, _manifest(), _delivery_event())
    event = build_consumer_event(
        intake,
        datetime(2026, 9, 18, 20, 45, tzinfo=UTC),
    )
    validate_consumer_event(event, intake)

    assert event["consumer_event_id"] == _CONSUMER_EVENT_ID
    assert event["event_type"] == "CONSUME_PASS"
    assert event["watermark_before"] == 0
    assert event["watermark_after"] == 1
    assert event["received_observation_count"] == 133
    assert event["passed_to_normalization_count"] == 133
    assert event["rejected_invalid_count"] == 0
    assert event["downstream_readback_digest_or_NONE"] == intake["payload_digest"]
    assert event["consumer_mutation_count"] == 1
    assert event["source_sweep_log_mutation_count"] == 0
    assert event["external_write_count"] == 0


def test_consumer_accounting_fails_closed_on_drift() -> None:
    packet = _unique_packet()
    intake = build_downstream_intake(packet, _manifest(), _delivery_event())
    event = build_consumer_event(
        intake,
        datetime(2026, 9, 18, 20, 45, tzinfo=UTC),
    )
    event["passed_to_normalization_count"] = 132
    event["payload_digest"] = "0" * 64

    with pytest.raises(
        AvitoGenerationConsumerApplyError,
        match="self-digest invalid",
    ):
        validate_consumer_event(event, intake)


def test_downstream_readback_must_match_exact_payload() -> None:
    packet = _unique_packet()
    intake = build_downstream_intake(packet, _manifest(), _delivery_event())
    drifted = dict(intake)
    drifted["intake_state"] = "READY"

    with pytest.raises(
        AvitoGenerationConsumerApplyError,
        match="normalization intake drifted",
    ):
        validate_downstream_intake(
            drifted,
            packet,
            _manifest(),
            _delivery_event(),
        )
