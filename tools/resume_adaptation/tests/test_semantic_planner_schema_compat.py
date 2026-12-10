from __future__ import annotations

import json

import pytest

from resume_adaptation.models import Fact, MasterSnapshot
from resume_adaptation.semantic_planner import (
    ADAPTER_REF,
    PROMPT,
    SemanticPlannerError,
    response_schema,
    validate_plan_response,
)


def _master() -> MasterSnapshot:
    facts = {
        "EXP-1": Fact(
            fact_id="EXP-1",
            text="Verified delivery fact.",
            source_locator="master:experience:1",
            source_revision="rev-1",
            section_id="EXPERIENCE",
        ),
        "EXP-2": Fact(
            fact_id="EXP-2",
            text="Second verified delivery fact.",
            source_locator="master:experience:2",
            source_revision="rev-1",
            section_id="EXPERIENCE",
        ),
    }
    return MasterSnapshot("doc-1", "rev-1", "sha256:master", facts)


def _payload() -> dict[str, object]:
    return {
        "master_facts": [
            {"fact_id": "EXP-1", "section_id": "EXPERIENCE", "text": "Verified delivery fact."},
            {"fact_id": "EXP-2", "section_id": "EXPERIENCE", "text": "Second verified delivery fact."},
        ],
        "requirements": [
            {
                "requirement_ref": "REQ-1",
                "requirement": "Delivery",
                "assessment": "CONFIRMED",
            }
        ],
    }


def _response(*, fact_refs: list[str], requirement_refs: list[str]) -> dict[str, object]:
    return {
        "decision": "LIGHT_ADAPTATION",
        "operations": [
            {
                "op_id": "OP-1",
                "type": "EMPHASIZE",
                "section_id": "EXPERIENCE",
                "fact_refs": fact_refs,
                "vacancy_requirement_refs": requirement_refs,
                "rationale": "Verified requirement match.",
            }
        ],
        "material_gaps": [],
        "reason": "Synthetic compatibility fixture.",
    }


def test_model_facing_schema_avoids_unsupported_unique_items_keyword() -> None:
    schema = response_schema(_payload())
    assert "uniqueItems" not in json.dumps(schema, sort_keys=True)
    assert "duplicate fact_ids or requirement_refs" in PROMPT
    assert ADAPTER_REF.endswith("resume-plan-v6")


def test_model_facing_schema_binds_fact_refs_to_their_section() -> None:
    payload = _payload()
    payload["master_facts"].append(
        {"fact_id": "SKILL-1", "section_id": "SKILLS", "text": "Python"}
    )

    schema = response_schema(payload)
    branches = schema["properties"]["operations"]["items"]["anyOf"]
    facts_by_section = {
        branch["properties"]["section_id"]["enum"][0]: branch["properties"][
            "fact_refs"
        ]["items"]["enum"]
        for branch in branches
    }

    assert facts_by_section == {
        "EXPERIENCE": ["EXP-1", "EXP-2"],
        "SKILLS": ["SKILL-1"],
    }

    types_by_section = {
        branch["properties"]["section_id"]["enum"][0]: branch["properties"][
            "type"
        ]["enum"]
        for branch in branches
    }
    assert types_by_section["EXPERIENCE"] == ["EMPHASIZE"]
    assert types_by_section["SKILLS"] == [
        "SELECT",
        "OMIT",
        "REORDER",
        "EMPHASIZE",
    ]


def test_experience_structure_operations_remain_deterministically_rejected() -> None:
    response = _response(fact_refs=["EXP-1"], requirement_refs=["REQ-1"])
    response["operations"][0]["type"] = "SELECT"

    with pytest.raises(
        SemanticPlannerError,
        match="EXPERIENCE_STRUCTURE_OPERATION_FORBIDDEN",
    ):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_duplicate_fact_refs_remain_deterministically_rejected() -> None:
    response = _response(fact_refs=["EXP-1", "EXP-1"], requirement_refs=["REQ-1"])
    with pytest.raises(SemanticPlannerError, match="OPERATION_FACT_REFS_INVALID"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_duplicate_requirement_refs_remain_deterministically_rejected() -> None:
    response = _response(fact_refs=["EXP-1"], requirement_refs=["REQ-1", "REQ-1"])
    with pytest.raises(SemanticPlannerError, match="OPERATION_REQUIREMENT_REFS_INVALID"):
        validate_plan_response(response, payload=_payload(), master=_master())
