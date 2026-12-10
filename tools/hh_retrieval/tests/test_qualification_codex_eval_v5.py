from __future__ import annotations

from hh_retrieval import qualification_codex_eval_v5 as v5
from hh_retrieval import qualification_live_eval_v4 as core
from hh_retrieval.qualification_live_eval_v5 import _v5_contract


def test_v5_prompt_requires_explicit_target_function_for_actionable() -> None:
    assert "title alone does not determine relevance" in v5.PROMPT
    assert "Generic Project Manager" in v5.PROMPT
    assert "without such evidence -> HOLD_VERIFY" in v5.PROMPT
    assert "excluded or non-IT primary function/domain" in v5.PROMPT


def test_v5_prompt_forbids_hidden_role_inference() -> None:
    assert "Never infer hidden duties, role names" in v5.PROMPT
    assert "not literally supported by title or card_excerpt" in v5.PROMPT
    assert "Company name may identify the employer" in v5.PROMPT
    assert "profile_context cannot make a vacancy in-scope" in v5.PROMPT


def test_v5_contract_patch_is_scoped_and_restored() -> None:
    old_adapter = core.ADAPTER_REF
    old_digest = core.CONTRACT_DIGEST
    with _v5_contract():
        assert core.ADAPTER_REF == v5.ADAPTER_REF
        assert core.CONTRACT_DIGEST == v5.CONTRACT_DIGEST
    assert core.ADAPTER_REF == old_adapter
    assert core.CONTRACT_DIGEST == old_digest
