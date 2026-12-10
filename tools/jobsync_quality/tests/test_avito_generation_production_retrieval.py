from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobsync_quality.avito_generation_production_retrieval import (
    AvitoGenerationProductionRetrievalError,
    _apply_change_accounting,
    _classify_observation,
    _record_id,
    _route_fingerprint,
    _route_run_id,
    _terminal_composite,
    validate_anchor,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def test_current_production_retrieval_anchor_repo_bindings_are_live() -> None:
    validate_anchor(
        _REPO_ROOT,
        _load("avito_v3_generation1_production_retrieval_anchor_v1.json"),
    )


def test_route_identity_is_deterministic() -> None:
    url = "https://career.avito.com/vacancies/analytics/"
    assert _route_fingerprint(url) == _route_fingerprint(url)
    assert _route_run_id(url) == _route_run_id(url)
    assert _record_id(url).startswith("corp-avito:url:")


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"status_code": 302}, "HTTP status"),
        ({"redirect_url": "https://career.avito.com/elsewhere/"}, "redirect"),
        ({"content_type": "application/json"}, "content type"),
        ({"response_bytes": 2_000_001}, "byte ceiling"),
        ({"challenge_detected": True}, "challenge"),
        ({"parser_integrity": False}, "parser integrity"),
    ],
)
def test_network_observation_fails_closed(patch: dict, match: str) -> None:
    network = {
        "allowed_content_types": ["text/html"],
        "max_response_bytes": 2_000_000,
    }
    observation = {
        "method": "GET",
        "status_code": 200,
        "content_type": "text/html; charset=utf-8",
        "response_bytes": 100,
        "challenge_detected": False,
        "parser_integrity": True,
    }
    observation.update(patch)
    with pytest.raises(AvitoGenerationProductionRetrievalError, match=match):
        _classify_observation(observation, network)


def test_change_accounting_matches_baseline_equations() -> None:
    unchanged_record = {
        "record_id": "corp-avito:url:one",
        "material_projection_digest": "a" * 64,
    }
    new_record = {
        "record_id": "corp-avito:url:new",
        "material_projection_digest": "b" * 64,
    }
    packet = {
        "records": [unchanged_record, new_record],
        "composite_stable": 2,
    }
    baseline = {
        "stable_identity_count": 2,
        "entries": [
            {
                "stable_identity": "corp-avito:url:one",
                "material_projection_digest": "a" * 64,
            },
            {
                "stable_identity": "corp-avito:url:gone",
                "material_projection_digest": "c" * 64,
            },
        ],
    }
    _apply_change_accounting(packet, baseline)
    assert packet["new"] == 1
    assert packet["changed"] == 0
    assert packet["unchanged"] == 1
    assert packet["not_observed"] == 1
    assert packet["disappeared_confirmed"] == 0
    assert packet["composite_stable"] == (
        packet["new"] + packet["changed"] + packet["unchanged"]
    )
    assert packet["previous_baseline_stable"] == (
        packet["changed"] + packet["unchanged"] + packet["not_observed"]
    )
    assert packet["payload_digest"]


def test_terminal_composite_keeps_downstream_mutation_closed() -> None:
    packet = {
        "payload_digest": "a" * 64,
        "root_total": 2,
        "composite_unique": 2,
        "composite_stable": 2,
        "new": 1,
        "changed": 0,
        "unchanged": 1,
        "previous_baseline_stable": 2,
        "not_observed": 1,
    }
    reconciliation = {"payload_digest": "b" * 64}
    route_terminals = [{"payload_digest": "c" * 64}, {"payload_digest": "d" * 64}]
    terminal = _terminal_composite(packet, reconciliation, route_terminals)
    assert terminal["status"] == "COMPLETE_RECONCILED"
    assert terminal["route_count"] == 2
    assert terminal["retrieval_request_count"] == 2
    assert terminal["successful_production_sweep_count_delta"] == 1
    assert terminal["baseline_update_status"] == "NOT_APPLIED"
    assert terminal["production_delivery_mutation_count"] == 0
    assert terminal["consumer_mutation_count"] == 0
    assert terminal["source_sweep_log_mutation_count"] == 0
    assert terminal["external_write_count"] == 0
