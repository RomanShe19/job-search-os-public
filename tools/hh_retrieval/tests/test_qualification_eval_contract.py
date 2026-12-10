from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def test_mvpb_eval_suite_has_required_recall_and_scope_cases() -> None:
    path = ROOT / "research" / "evals" / "hh-mvpb" / "suite.json"
    suite = json.loads(path.read_text(encoding="utf-8"))

    assert suite["schema_version"] == 1
    assert suite["suite_id"] == "hh-mvpb-card-level-qualification-v1"
    cases = {case["id"]: case for case in suite["cases"]}
    required = {
        "direct-project",
        "logistics-delivery",
        "ambiguous-csm",
        "primary-1c",
        "foreign-remote-unknown",
        "material-gap",
        "same-role-new-id",
    }
    assert required.issubset(cases)
    assert all(case["protocol"] in {"A", "B"} for case in cases.values())
    assert all(case["runtimes"] for case in cases.values())
    assert all(case["prompts"] for case in cases.values())

    ambiguous_checks = cases["ambiguous-csm"]["checks"]
    assert {tuple(check.items()) for check in ambiguous_checks} >= {
        (("type", "contains"), ("value", "HOLD_VERIFY")),
        (("type", "not_contains"), ("value", "SKIP_SCOPE")),
    }
    gap_text = json.dumps(cases["material-gap"], ensure_ascii=False)
    assert "SKIP_SCOPE" in gap_text
    assert "not_contains" in gap_text


def test_mvpb_eval_readme_separates_semantic_pass_from_overall_acceptance() -> None:
    text = (ROOT / "research" / "evals" / "hh-mvpb" / "README.md").read_text(encoding="utf-8")

    assert "SEMANTIC EVAL PASS" in text
    assert "TENTATIVE / PENCIL / SUBJECT TO EVAL" in text
    assert "INCOMPLETE" in text
    assert "PROJECT_CONTEXT.md" in text
    assert "research/SOURCING_GATES.md" in text
