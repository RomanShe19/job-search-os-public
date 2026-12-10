from __future__ import annotations

import sys
from pathlib import Path

import pytest

from hh_retrieval import qualification_codex as codex
from hh_retrieval import qualification_codex_eval_v5 as eval_v5
from hh_retrieval.qualification_inputs import TextContext, load_latest_candidate_batch
from hh_retrieval.qualification_models import SemanticDecisionKind
from hh_retrieval.qualification_semantic import (
    SemanticAdapterConfig,
    SemanticAdapterError,
    SubprocessSemanticAdapter,
    validate_semantic_response,
)

from tests.qualification_helpers import establish_operator_batch, normalized_candidate


def _candidate(tmp_path: Path):
    root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("101"),)
    )
    return load_latest_candidate_batch(root).candidates[0]


def _valid_response() -> dict[str, object]:
    return {
        "schema_version": 1,
        "adapter_ref": "test-adapter-v1",
        "model_ref": "test-model-v1",
        "decisions": [
            {
                "vacancy_id": "101",
                "decision": "ACTIONABLE",
                "reason_code": "CARD_SCOPE_MATCH",
                "reason": "Title is directly within the supplied Project Management scope.",
                "evidence_fields": ["title", "policy_context"],
            }
        ],
    }


def test_locked_production_contract_matches_accepted_v5() -> None:
    assert codex.STATUS == "ACCEPTED / LOCKED 2026-09-04"
    assert codex.ADAPTER_REF == "codex-cli-0.150.1-mvpb-v5"
    assert codex.PROMPT == eval_v5.PROMPT
    assert codex.CONTRACT_DIGEST == eval_v5.CONTRACT_DIGEST
    assert codex.MODEL == eval_v5.MODEL
    assert codex.VERSION == eval_v5.VERSION
    assert codex.REASONING == eval_v5.REASONING


def test_validate_semantic_response_requires_exact_identity_set() -> None:
    response = _valid_response()
    response["decisions"][0]["vacancy_id"] = "999"  # type: ignore[index]

    with pytest.raises(SemanticAdapterError, match="unexpected vacancy"):
        validate_semantic_response(response, expected_ids=("101",))


def test_validate_semantic_response_rejects_apply_ready_or_unknown_decisions() -> None:
    for invalid in ("APPLY", "STRETCH", "READY", "REJECT"):
        response = _valid_response()
        response["decisions"][0]["decision"] = invalid  # type: ignore[index]
        with pytest.raises(SemanticAdapterError, match="unsupported decision"):
            validate_semantic_response(response, expected_ids=("101",))


def test_validate_semantic_response_accepts_actionable_skip_and_hold() -> None:
    for decision in SemanticDecisionKind:
        response = _valid_response()
        response["decisions"][0]["decision"] = decision.value  # type: ignore[index]
        parsed = validate_semantic_response(response, expected_ids=("101",))
        assert parsed.decisions[0].decision is decision


def test_validate_semantic_response_requires_evidence_fields() -> None:
    response = _valid_response()
    response["decisions"][0]["evidence_fields"] = []  # type: ignore[index]

    with pytest.raises(SemanticAdapterError, match="non-empty"):
        validate_semantic_response(response, expected_ids=("101",))


def test_subprocess_adapter_uses_json_stdin_stdout_without_shell(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path)
    code = (
        "import json,sys; r=json.load(sys.stdin); "
        "assert r['task']=='HH_MVPB_CARD_LEVEL_JIT_QUALIFICATION'; "
        "assert 'full_jd' not in r['candidates'][0]; "
        "print(json.dumps({'schema_version':1,'adapter_ref':'stub-v1','model_ref':'stub-model',"
        "'decisions':[{'vacancy_id':r['candidates'][0]['vacancy_id'],'decision':'ACTIONABLE',"
        "'reason_code':'CARD_SCOPE_MATCH','reason':'Card scope match.',"
        "'evidence_fields':['title']}]}))"
    )
    adapter = SubprocessSemanticAdapter(
        SemanticAdapterConfig(command=(sys.executable, "-c", code), timeout_seconds=10)
    )

    result = adapter.evaluate(
        candidates=(candidate,),
        policy=TextContext(digest="sha256:" + "a" * 64, text="policy"),
        profile=TextContext(digest="sha256:" + "b" * 64, text="profile"),
    )

    assert result.adapter_ref == "stub-v1"
    assert result.decisions[0].decision is SemanticDecisionKind.ACTIONABLE


def test_subprocess_adapter_nonzero_exit_fails_closed(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path)
    adapter = SubprocessSemanticAdapter(
        SemanticAdapterConfig(command=(sys.executable, "-c", "raise SystemExit(7)"), timeout_seconds=10)
    )

    with pytest.raises(SemanticAdapterError, match="non-zero"):
        adapter.evaluate(
            candidates=(candidate,),
            policy=TextContext(digest="sha256:" + "a" * 64, text="policy"),
            profile=TextContext(digest="sha256:" + "b" * 64, text="profile"),
        )


def test_subprocess_adapter_malformed_json_fails_closed(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path)
    adapter = SubprocessSemanticAdapter(
        SemanticAdapterConfig(
            command=(sys.executable, "-c", "print('not-json')"),
            timeout_seconds=10,
        )
    )

    with pytest.raises(SemanticAdapterError, match="valid UTF-8 JSON"):
        adapter.evaluate(
            candidates=(candidate,),
            policy=TextContext(digest="sha256:" + "a" * 64, text="policy"),
            profile=TextContext(digest="sha256:" + "b" * 64, text="profile"),
        )


def test_subprocess_adapter_timeout_fails_closed(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path)
    adapter = SubprocessSemanticAdapter(
        SemanticAdapterConfig(
            command=(sys.executable, "-c", "import time; time.sleep(2)"),
            timeout_seconds=1,
        )
    )

    with pytest.raises(SemanticAdapterError, match="execution failed"):
        adapter.evaluate(
            candidates=(candidate,),
            policy=TextContext(digest="sha256:" + "a" * 64, text="policy"),
            profile=TextContext(digest="sha256:" + "b" * 64, text="profile"),
        )


def test_semantic_request_does_not_echo_forbidden_runtime_fields(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path)
    code = (
        "import json,sys; r=json.load(sys.stdin); s=json.dumps(r).lower(); "
        "assert 'cookie' not in s and 'authorization' not in s and 'dpapi' not in s; "
        "print(json.dumps({'schema_version':1,'adapter_ref':'stub-v1','model_ref':'stub-model',"
        "'decisions':[{'vacancy_id':'101','decision':'HOLD_VERIFY','reason_code':'CARD_AMBIGUOUS',"
        "'reason':'Insufficient card evidence.','evidence_fields':['title']}]}))"
    )
    adapter = SubprocessSemanticAdapter(
        SemanticAdapterConfig(command=(sys.executable, "-c", code), timeout_seconds=10)
    )

    result = adapter.evaluate(
        candidates=(candidate,),
        policy=TextContext(digest="sha256:" + "a" * 64, text="safe policy"),
        profile=TextContext(digest="sha256:" + "b" * 64, text="safe profile"),
    )

    assert result.decisions[0].decision is SemanticDecisionKind.HOLD_VERIFY
