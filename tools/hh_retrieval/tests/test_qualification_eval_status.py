from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.qualification_acceptance import validate_status
from hh_retrieval.qualification_acceptance import digest, semantic_pass


ROOT = Path(__file__).resolve().parents[3]


def test_mvpb_eval_status_is_not_false_pass_before_live_model_evidence() -> None:
    payload = json.loads(
        (ROOT / "research" / "evals" / "hh-mvpb" / "eval_status.json").read_text(encoding="utf-8")
    )

    assert payload["schema_version"] == 1
    assert payload["suite_id"] == "hh-mvpb-card-level-qualification-v1"
    validate_status(ROOT / "research" / "evals" / "hh-mvpb")
    assert payload["verdict"] == "INCOMPLETE"


@pytest.mark.parametrize(
    "change",
    [
        {"live_model_status": "PASS"},
        {"verdict": "PASS"},
        {"contract_status": "LOCKED"},
        {"contract_status": "ACCEPTED"},
    ],
)
def test_cannot_promote_status_without_evidence(tmp_path: Path, change: dict) -> None:
    source = ROOT / "research/evals/hh-mvpb"
    status = {
        "contract_status": "TENTATIVE / PENCIL / SUBJECT TO EVAL",
        "live_model_status": "PENDING",
        "verdict": "INCOMPLETE",
        **change,
    }
    (tmp_path / "suite.json").write_bytes((source / "suite.json").read_bytes())
    (tmp_path / "eval_status.json").write_text(json.dumps(status))
    with pytest.raises((ValueError, OSError)):
        validate_status(tmp_path)


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_trial",
        "duplicate_trial",
        "wrong_id",
        "false_skip",
        "model",
        "prompt",
        "policy",
        "rubric",
        "failed_check",
    ],
)
def test_semantic_pass_cannot_be_faked_by_status_flags(mutation: str) -> None:
    source = ROOT / "research/evals/hh-mvpb"
    report = json.loads((source / "trials-pencil-v3.json").read_text(encoding="utf-8"))
    suite = json.loads((source / "suite.json").read_text(encoding="utf-8"))
    rubric_digest = digest(source / "SEMANTIC_RUBRIC.md")
    assert semantic_pass(report, suite, rubric_digest)
    if mutation == "missing_trial":
        report["trials"].pop()
    if mutation == "duplicate_trial":
        report["trials"].append(report["trials"][0])
    if mutation == "wrong_id":
        report["trials"][0]["decision"]["vacancy_id"] = "999"
    if mutation == "false_skip":
        report["trials"][0]["decision"]["decision"] = "SKIP_SCOPE"
    if mutation == "model":
        report["batches"][1]["model"] = "other-model"
    if mutation == "prompt":
        report["contract_digest"] = "sha256:" + "0" * 64
    if mutation == "policy":
        report["policy_source_digest"] = "sha256:" + "0" * 64
    if mutation == "rubric":
        report["trials"][0]["rubric_grade"] = "PENDING"
    if mutation == "failed_check":
        report["trials"][0]["checks"] = "FAIL"
    assert not semantic_pass(report, suite, rubric_digest)
