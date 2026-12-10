from __future__ import annotations

import hashlib

import pytest

from hh_retrieval import verification_codex as verification_codex_module
from hh_retrieval.qualification_semantic import SemanticAdapterError
from hh_retrieval.verification_codex import (
    ADAPTER_REF,
    CONTRACT_DIGEST,
    MAX_DESCRIPTION_BYTES,
    PROMPT,
    VerificationSemanticError,
    evaluate,
    response_schema,
    validate_request,
    validate_response,
)
from hh_retrieval.verification_models import FitDecision, GeographyDecision, WorkFromRussia


def _request(description: str = "Lead IT implementation and integrations.") -> dict[str, object]:
    policy = "Search Scope: IT Project / Delivery / Implementation. No relocation."
    profile = "4+ years B2B IT delivery, integrations and go-live."
    return {
        "schema_version": 1,
        "task": "HH_MVPC_FULL_JD_VERIFICATION",
        "policy": {
            "digest": "sha256:" + hashlib.sha256(policy.encode()).hexdigest(),
            "text": policy,
        },
        "profile": {
            "digest": "sha256:" + hashlib.sha256(profile.encode()).hexdigest(),
            "text": profile,
        },
        "vacancy": {
            "vacancy_id": "101",
            "exact_url": "https://hh.ru/vacancy/101",
            "title": "IT Project Manager",
            "company_name": "Example",
            "description": description,
            "area": "Москва",
            "work_format": "REMOTE",
            "published_at": None,
            "updated_at": None,
        },
    }


def _response() -> dict[str, object]:
    return {
        "vacancy_id": "101",
        "scope": "PASS",
        "geography": "PASS",
        "work_from_russia": "NOT_APPLICABLE",
        "eligibility": "PASS",
        "fit": "APPLY",
        "cv_adaptation": "NONE",
        "requirements": [
            {
                "requirement": "IT project delivery",
                "assessment": "CONFIRMED",
                "jd_evidence": "Lead IT implementation",
                "profile_evidence": "B2B IT delivery",
            }
        ],
        "reason_code": "FIT_SUPPORTED",
        "reason": "Exact JD and supplied profile support application.",
        "cover_letter_draft": "I have relevant B2B IT delivery and integration experience.",
    }


def _schema_branches() -> list[dict[str, object]]:
    schema = response_schema()
    assert schema["type"] == "object"
    assert "anyOf" not in schema
    properties = schema["properties"]
    assert isinstance(properties, dict)
    result = properties["result"]
    assert isinstance(result, dict)
    branches = result["anyOf"]
    assert isinstance(branches, list)
    return branches


def _assert_strict_object_schemas(value: object) -> None:
    if isinstance(value, dict):
        if value.get("type") == "object":
            properties = value.get("properties")
            assert isinstance(properties, dict)
            assert value.get("additionalProperties") is False
            required = value.get("required")
            assert isinstance(required, list)
            assert set(required) == set(properties)
        for nested in value.values():
            _assert_strict_object_schemas(nested)
    elif isinstance(value, list):
        for nested in value:
            _assert_strict_object_schemas(nested)


def test_mvpc_prompt_locks_evidence_and_geography_safety_rules() -> None:
    assert "remote alone never confirms work from Russia" in PROMPT
    assert "never converted into invented experience" in PROMPT
    assert "5+ vs 4+" in PROMPT
    assert "1. Objective source/live status" in PROMPT
    assert ADAPTER_REF == "codex-cli-0.150.1-mvpc-full-jd-v1"
    assert CONTRACT_DIGEST.startswith("sha256:")


def test_validate_request_rejects_oversize_full_jd_without_truncating() -> None:
    request = _request("x" * (MAX_DESCRIPTION_BYTES + 1))
    with pytest.raises(VerificationSemanticError, match="JD_BUDGET_EXCEEDED"):
        validate_request(request)


def test_validate_response_accepts_consistent_apply() -> None:
    decision = validate_response(_response(), expected_id="101")
    assert decision.fit is FitDecision.APPLY
    assert decision.geography is GeographyDecision.PASS
    assert decision.work_from_russia is WorkFromRussia.NOT_APPLICABLE


def test_reason_code_schema_matches_fail_closed_validator() -> None:
    branches = _schema_branches()
    properties = branches[0]["properties"]
    assert isinstance(properties, dict)
    reason_schema = properties["reason_code"]
    assert isinstance(reason_schema, dict)
    assert reason_schema["pattern"] == r"^[A-Z][A-Z0-9_]{0,63}$"

    valid = _response()
    valid["reason_code"] = "FIT_SUPPORTED_2"
    assert validate_response(valid, expected_id="101").reason_code == "FIT_SUPPORTED_2"

    invalid = _response()
    invalid["reason_code"] = "fit-supported"
    with pytest.raises(VerificationSemanticError, match="MODEL_REASON_CODE_INVALID"):
        validate_response(invalid, expected_id="101")


def test_foreign_unknown_must_hold_instead_of_passing_remote() -> None:
    response = _response()
    response["geography"] = "PASS"
    response["work_from_russia"] = "UNKNOWN"
    response["eligibility"] = "PASS"
    response["fit"] = "APPLY"

    with pytest.raises(VerificationSemanticError, match="MODEL_DECISION_INCONSISTENT"):
        validate_response(response, expected_id="101")


def test_hold_geography_requires_unknown_and_no_preparation_draft() -> None:
    response = _response()
    response.update(
        {
            "geography": "HOLD",
            "work_from_russia": "UNKNOWN",
            "eligibility": "HOLD",
            "fit": "HOLD_VERIFY",
            "cover_letter_draft": None,
        }
    )
    decision = validate_response(response, expected_id="101")
    assert decision.fit is FitDecision.HOLD


def test_skip_scope_cannot_keep_apply_fit() -> None:
    response = _response()
    response["scope"] = "SKIP"
    with pytest.raises(VerificationSemanticError, match="MODEL_DECISION_INCONSISTENT"):
        validate_response(response, expected_id="101")


def test_non_apply_decision_cannot_emit_cover_letter() -> None:
    response = _response()
    response.update(
        {
            "scope": "PASS",
            "geography": "PASS",
            "work_from_russia": "NOT_APPLICABLE",
            "eligibility": "PASS",
            "fit": "SKIP",
        }
    )
    with pytest.raises(VerificationSemanticError, match="MODEL_PREPARATION_UNSAFE"):
        validate_response(response, expected_id="101")


def test_runtime_adapter_failure_is_mapped_to_verification_error(monkeypatch, tmp_path) -> None:
    class _Version:
        stdout = (verification_codex_module.VERSION + "\n").encode()

    monkeypatch.setattr(verification_codex_module.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(
        verification_codex_module.subprocess,
        "run",
        lambda *args, **kwargs: _Version(),
    )
    auth_home = tmp_path / "user-codex"
    auth_home.mkdir()
    (auth_home / "auth.json").write_text("synthetic fixture, not credentials")
    monkeypatch.setenv("CODEX_HOME", str(auth_home))

    def _fail_runtime(*args, **kwargs):
        raise SemanticAdapterError("RUNTIME_FAILED")

    monkeypatch.setattr(verification_codex_module.runtime, "run_events", _fail_runtime)

    with pytest.raises(VerificationSemanticError, match="RUNTIME_FAILED"):
        evaluate(_request())


def test_response_schema_constrains_cross_field_consistency() -> None:
    schema = response_schema()
    branches = _schema_branches()
    assert len(branches) == 6
    _assert_strict_object_schemas(schema)

    hold_geo = [
        branch["properties"]
        for branch in branches
        if branch.get("properties", {}).get("geography", {}).get("enum") == ["HOLD"]
    ]
    assert len(hold_geo) == 1
    assert hold_geo[0]["scope"]["enum"] == ["PASS", "HOLD"]
    assert hold_geo[0]["work_from_russia"]["enum"] == ["UNKNOWN"]
    assert hold_geo[0]["eligibility"]["enum"] == ["HOLD"]
    assert hold_geo[0]["fit"]["enum"] == ["HOLD_VERIFY"]
    assert hold_geo[0]["cover_letter_draft"]["type"] == "null"

    ready = [
        branch["properties"]
        for branch in branches
        if branch.get("properties", {}).get("fit", {}).get("enum")
        == ["APPLY", "STRETCH"]
    ]
    assert len(ready) == 1
    assert ready[0]["scope"]["enum"] == ["PASS"]
    assert ready[0]["geography"]["enum"] == ["PASS"]
    assert ready[0]["eligibility"]["enum"] == ["PASS"]
    assert ready[0]["requirements"]["minItems"] == 1
    assert ready[0]["cover_letter_draft"]["type"] == "string"
