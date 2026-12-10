from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from hh_retrieval import qualification_codex as base
from hh_retrieval import qualification_codex_keyed as keyed
from hh_retrieval.qualification_semantic import SemanticAdapterError, strict_json

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "mvpb_evals_keyed", ROOT / "tools/hh_retrieval/scripts/mvpb-semantic-evals.py"
)
evals = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evals)


def _model_cards(request: dict) -> list[dict]:
    return [base._model_card(card) for card in request["candidates"]]


def _keyed_runtime_events(request: dict) -> list[dict]:
    decisions = {
        card["vacancy_id"]: {
            "decision": "HOLD_VERIFY",
            "reason_code": "CARD_AMBIGUOUS",
            "reason": "Card requires verification.",
            "evidence_fields": ["title"],
        }
        for card in request["candidates"]
    }
    return [
        {
            "type": "item.completed",
            "item": {
                "type": "agent_message",
                "text": json.dumps({"decisions": decisions}),
            },
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 1000, "output_tokens": 300, "cached_input_tokens": 0},
        },
    ]


def _mock_runtime(monkeypatch: pytest.MonkeyPatch, events: list[dict]) -> None:
    monkeypatch.setattr(base, "child_environment", lambda _: {})
    monkeypatch.setattr(base.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(
        base.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess([], 0, base.VERSION.encode()),
    )
    monkeypatch.setattr(base, "run_events", lambda *a: events)


def test_keyed_schema_requires_every_exact_identity_once_with_compact_values() -> None:
    request = evals.fixture_request()
    cards = _model_cards(request)
    schema = keyed.response_schema(cards)
    decisions = schema["properties"]["decisions"]
    expected = [card["vacancy_id"] for card in cards]

    assert decisions["type"] == "object"
    assert decisions["additionalProperties"] is False
    assert decisions["required"] == expected
    assert set(decisions["properties"]) == set(expected)
    serialized = json.dumps(schema, sort_keys=True)
    assert "prefixItems" not in serialized
    assert "anyOf" not in serialized

    for card in cards:
        value_schema = decisions["properties"][card["vacancy_id"]]
        assert value_schema["type"] == "object"
        assert value_schema["additionalProperties"] is False
        assert set(value_schema["properties"]) == {
            "decision",
            "reason_code",
            "reason",
            "evidence_fields",
        }
        assert "vacancy_id" not in value_schema["properties"]
        assert value_schema["properties"]["decision"]["enum"] == [
            "ACTIONABLE",
            "SKIP_SCOPE",
            "HOLD_VERIFY",
        ]


def test_keyed_transport_normalizes_to_existing_v5_order() -> None:
    ids = ("101", "202")
    rows = {
        "202": {
            "decision": "HOLD_VERIFY",
            "reason_code": "CARD_AMBIGUOUS",
            "reason": "Second.",
            "evidence_fields": ["title"],
        },
        "101": {
            "decision": "SKIP_SCOPE",
            "reason_code": "CARD_SCOPE_MISMATCH",
            "reason": "First.",
            "evidence_fields": ["title"],
        },
    }
    normalized = keyed.normalize_transport_response(
        {
            "schema_version": 1,
            "adapter_ref": keyed.ADAPTER_REF,
            "model_ref": keyed.MODEL,
            "decisions": rows,
        },
        expected_ids=ids,
    )
    assert [row["vacancy_id"] for row in normalized["decisions"]] == list(ids)
    assert normalized["decisions"][0]["decision"] == "SKIP_SCOPE"
    assert normalized["decisions"][1]["decision"] == "HOLD_VERIFY"


@pytest.mark.parametrize(
    "mutation",
    ["missing", "unexpected", "array", "extra_value_field"],
)
def test_keyed_transport_fails_closed_on_identity_or_shape_drift(mutation: str) -> None:
    ids = ("101", "202")
    rows: object = {
        "101": {
            "decision": "HOLD_VERIFY",
            "reason_code": "CARD_AMBIGUOUS",
            "reason": "First.",
            "evidence_fields": ["title"],
        },
        "202": {
            "decision": "HOLD_VERIFY",
            "reason_code": "CARD_AMBIGUOUS",
            "reason": "Second.",
            "evidence_fields": ["title"],
        },
    }
    assert isinstance(rows, dict)
    if mutation == "missing":
        rows.pop("202")
    elif mutation == "unexpected":
        rows["303"] = rows.pop("202")
    elif mutation == "array":
        rows = list(rows.values())
    elif mutation == "extra_value_field":
        rows["202"] = {**rows["202"], "vacancy_id": "202"}

    with pytest.raises(SemanticAdapterError):
        keyed.normalize_transport_response(
            {
                "schema_version": 1,
                "adapter_ref": keyed.ADAPTER_REF,
                "model_ref": keyed.MODEL,
                "decisions": rows,
            },
            expected_ids=ids,
        )


def test_strict_json_rejects_duplicate_keyed_vacancy_property() -> None:
    raw = (
        '{"decisions":{"101":{"decision":"HOLD_VERIFY"},'
        '"101":{"decision":"SKIP_SCOPE"}}}'
    )
    with pytest.raises(SemanticAdapterError, match="Duplicate JSON key"):
        strict_json(raw)


def test_keyed_evaluate_returns_unchanged_v5_protocol_shape(monkeypatch) -> None:
    request = evals.fixture_request()
    events = _keyed_runtime_events(request)
    _mock_runtime(monkeypatch, events)

    original = (
        base.PROMPT,
        base.CONTRACT_DIGEST,
        base.ADAPTER_REF,
        base.response_schema,
        base.validate_semantic_response,
    )
    response, metadata = keyed.evaluate(request)

    assert response["adapter_ref"] == keyed.ADAPTER_REF
    assert isinstance(response["decisions"], list)
    assert [row["vacancy_id"] for row in response["decisions"]] == [
        card["vacancy_id"] for card in request["candidates"]
    ]
    assert metadata["contract_digest"] == keyed.CONTRACT_DIGEST
    assert (
        base.PROMPT,
        base.CONTRACT_DIGEST,
        base.ADAPTER_REF,
        base.response_schema,
        base.validate_semantic_response,
    ) == original


def test_keyed_evaluate_preserves_downstream_reason_pair_validation(monkeypatch) -> None:
    request = evals.fixture_request()
    events = _keyed_runtime_events(request)
    payload = json.loads(events[0]["item"]["text"])
    first = request["candidates"][0]["vacancy_id"]
    payload["decisions"][first]["decision"] = "ACTIONABLE"
    payload["decisions"][first]["reason_code"] = "CARD_SCOPE_MISMATCH"
    events[0]["item"]["text"] = json.dumps(payload)
    _mock_runtime(monkeypatch, events)

    with pytest.raises(SemanticAdapterError, match="REASON_CODE_DECISION_MISMATCH"):
        keyed.evaluate(request)


def test_keyed_prompt_preserves_v5_semantics_and_changes_only_output_contract() -> None:
    assert "ACTIONABLE requires explicit card evidence" in keyed.PROMPT
    assert "Never infer hidden duties" in keyed.PROMPT
    assert "Every supplied vacancy_id must appear exactly once" in keyed.PROMPT
    assert "Do not repeat vacancy_id inside the decision value" in keyed.PROMPT
    assert keyed.CONTRACT_DIGEST != base.CONTRACT_DIGEST
    assert keyed.ADAPTER_REF == base.ADAPTER_REF
    assert keyed.MODEL == base.MODEL
    assert keyed.REASONING == base.REASONING
