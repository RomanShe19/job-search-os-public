from __future__ import annotations

import json
import subprocess

import pytest

from hh_retrieval import qualification_codex as codex
from hh_retrieval.qualification_semantic import SemanticAdapterError
from tests.test_qualification_codex import evals, runtime_events

LOCKED_V5_CONTRACT_DIGEST = (
    "sha256:c6a36407f35fe72ee9e90fc0e238b9bbb8e39f54bdc0c9c4150c51063dc01359"
)


def _mock_runtime(monkeypatch: pytest.MonkeyPatch, events: list[dict], captured: dict) -> None:
    monkeypatch.setattr(codex, "child_environment", lambda _: {})
    monkeypatch.setattr(codex.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(
        codex.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess([], 0, codex.VERSION.encode()),
    )

    def run_events(argv, payload, cwd, env):
        del argv, env
        captured["payload"] = json.loads(payload.decode("utf-8"))
        captured["schema"] = json.loads((cwd / "schema.json").read_text(encoding="utf-8"))
        return events

    monkeypatch.setattr(codex, "run_events", run_events)


def test_model_payload_omits_absent_optional_card_fields_without_contract_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = evals.fixture_request()
    card = request["candidates"][0]
    card["salary"] = None
    card["work_format"] = ""
    original = dict(card)
    codex.validate_request(request)

    captured: dict[str, object] = {}
    _mock_runtime(monkeypatch, runtime_events(request), captured)

    codex.evaluate(request)

    payload = captured["payload"]
    assert isinstance(payload, dict)
    sent_card = payload["cards"][0]
    assert sent_card["vacancy_id"] == card["vacancy_id"]
    assert sent_card["title"] == card["title"]
    assert "salary" not in sent_card
    assert "work_format" not in sent_card
    assert card == original
    assert codex.CONTRACT_DIGEST == LOCKED_V5_CONTRACT_DIGEST
    assert codex.ADAPTER_REF == "codex-cli-0.150.1-mvpb-v5"


def test_runtime_schema_binds_evidence_fields_to_actual_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = evals.fixture_request()
    card = request["candidates"][0]
    card["salary"] = None
    card["work_format"] = ""

    captured: dict[str, object] = {}
    _mock_runtime(monkeypatch, runtime_events(request), captured)

    codex.evaluate(request)

    schema = captured["schema"]
    decisions = schema["properties"]["decisions"]
    candidate_count = len(request["candidates"])
    assert decisions["minItems"] == candidate_count
    assert decisions["maxItems"] == candidate_count

    branches = decisions["items"]["anyOf"]
    assert len(branches) == candidate_count * 3

    card_branches = [
        branch
        for branch in branches
        if branch["properties"]["vacancy_id"].get("enum") == [card["vacancy_id"]]
    ]
    assert len(card_branches) == 3

    for branch in card_branches:
        properties = branch["properties"]
        evidence_fields = set(properties["evidence_fields"]["items"]["enum"])
        assert "salary" not in evidence_fields
        assert "work_format" not in evidence_fields
        assert "title" in evidence_fields
        assert "policy_context" in evidence_fields
        assert "profile_context" in evidence_fields


def test_absent_evidence_output_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = evals.fixture_request()
    request["candidates"][0]["salary"] = None
    events = runtime_events(request)
    message = json.loads(events[0]["item"]["text"])
    message["decisions"][0]["evidence_fields"] = ["salary"]
    events[0]["item"]["text"] = json.dumps(message)

    captured: dict[str, object] = {}
    _mock_runtime(monkeypatch, events, captured)

    with pytest.raises(SemanticAdapterError, match="EVIDENCE_FIELD_ABSENT"):
        codex.evaluate(request)


def test_response_schema_allows_only_locked_decision_reason_pairs() -> None:
    schema = codex.response_schema()
    branches = schema["properties"]["decisions"]["items"]["anyOf"]

    actual: set[tuple[str, str]] = set()
    for branch in branches:
        properties = branch["properties"]
        decisions = properties["decision"]["enum"]
        reason_codes = properties["reason_code"]["enum"]
        assert branch["additionalProperties"] is False
        assert set(branch["required"]) == set(properties)
        assert len(decisions) == 1
        for decision in decisions:
            actual.update((decision, reason_code) for reason_code in reason_codes)

    assert actual == {
        ("ACTIONABLE", "CARD_SCOPE_MATCH"),
        ("SKIP_SCOPE", "CARD_SCOPE_MISMATCH"),
        ("HOLD_VERIFY", "CARD_AMBIGUOUS"),
        ("HOLD_VERIFY", "GEOGRAPHY_UNKNOWN"),
        ("HOLD_VERIFY", "MATERIAL_GAP"),
    }


def test_schema_fix_preserves_locked_v5_prompt_contract() -> None:
    assert codex.CONTRACT_DIGEST == LOCKED_V5_CONTRACT_DIGEST
    assert codex.ADAPTER_REF == "codex-cli-0.150.1-mvpb-v5"
    assert codex.MODEL == codex.resolve_semantic_model()
