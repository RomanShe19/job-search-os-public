from __future__ import annotations

import json
from pathlib import Path

import pytest

from resume_adaptation.master_adapter import build_master_snapshot
from resume_adaptation.materialization_dry_run_cli import run
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationOperation,
    ApplicationChannel,
    OperationType,
    OpportunityInput,
    dataclass_to_dict,
)
from resume_adaptation.planner import build_spec


def _paragraphs():
    return [
        {"text": "ОПЫТ РАБОТЫ", "startIndex": 1, "endIndex": 12, "tabId": "t.0"},
        {
            "text": "Delivered verified implementation projects.",
            "startIndex": 13,
            "endIndex": 55,
            "tabId": "t.0",
        },
    ]


def _master():
    return build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_paragraphs(),
    )


def _write_registry(repo_root: Path) -> None:
    master = _master()
    research = repo_root / "research"
    research.mkdir(parents=True)
    (research / "CANDIDATE_EVIDENCE_REGISTRY.md").write_text(
        "| canonical_owner | provenance |\n"
        "| --- | --- |\n"
        "| Master resume | "
        "Google Doc `Synthetic Master`, document id `doc-1`, revision `rev-1`, "
        f"content hash `sha256:{master.master_content_hash}`, |\n",
        encoding="utf-8",
    )


def _spec():
    master = _master()
    fact_id = next(
        fact.fact_id for fact in master.facts.values() if fact.section_id == "EXPERIENCE"
    )
    opportunity = OpportunityInput(
        opportunity_id="OPP-0042",
        vacancy_source_url="https://hh.ru/vacancy/42",
        vacancy_fingerprint="sha256:vacancy",
        vacancy_evidence_checked_at="2026-09-11T08:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )
    operation = AdaptationOperation(
        op_id="OP-1",
        type=OperationType.EMPHASIZE,
        section_id="EXPERIENCE",
        fact_refs=(fact_id,),
        vacancy_requirement_refs=("REQ-1",),
        rationale="Synthetic verified emphasis.",
    )
    return build_spec(
        opportunity,
        master,
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def _payload(*, within_ttl: bool = False, expected_content_hash=None):
    return {
        "master": {
            "documentId": "doc-1",
            "revisionId": "rev-1",
            "paragraphs": _paragraphs(),
        },
        "renderer_version": "renderer-v1",
        "template_version": "template-v1",
        "candidates": [
            {
                "spec": dataclass_to_dict(_spec()),
                "expected_content_hash": expected_content_hash,
                "freshness": {
                    "vacancy_source_url": "https://hh.ru/vacancy/42",
                    "checked_at": "2026-09-11T08:30:00+00:00",
                    "vacancy_status": "LIVE",
                    "within_materialization_ttl": within_ttl,
                    "evidence_digest": "sha256:freshness",
                },
                "inventory": [],
            }
        ],
    }


def _write(tmp_path: Path, payload) -> Path:
    path = tmp_path / "m2-input.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _run(tmp_path: Path, payload):
    repo_root = tmp_path / "repo"
    _write_registry(repo_root)
    return run(_write(tmp_path, payload), repo_root=repo_root)


def test_cli_run_reports_expired_candidate_without_external_writes(tmp_path: Path) -> None:
    result = _run(tmp_path, _payload(within_ttl=False))
    assert result["write_mode"] == "READ_ONLY"
    assert result["authorization_state"] == "ZERO_WRITE_ONLY"
    assert result["external_write_count"] == 0
    assert result["candidate_count"] == 1
    assert result["summary"]["blocked"] == 1
    assert result["summary"]["blocker_freshness_expired"] == 1
    assert result["master_source_contract"]["document_id"] == "doc-1"


def test_cli_run_allows_positive_synthetic_intent_without_executing_write(
    tmp_path: Path,
) -> None:
    result = _run(
        tmp_path,
        _payload(
            within_ttl=True,
            expected_content_hash="sha256:rendered-content",
        ),
    )
    assert result["summary"]["create_required"] == 1
    assert result["items"][0]["requires_hh_write"] is True
    assert result["external_write_count"] == 0
    assert result["authorization_state"] == "ZERO_WRITE_ONLY"


def test_cli_rejects_non_boolean_freshness_flag(tmp_path: Path) -> None:
    payload = _payload()
    payload["candidates"][0]["freshness"]["within_materialization_ttl"] = 1
    with pytest.raises(ValueError, match="M2_BOOL_INVALID:within_materialization_ttl"):
        _run(tmp_path, payload)


def test_cli_rejects_tampered_spec_hash(tmp_path: Path) -> None:
    payload = _payload()
    payload["candidates"][0]["spec"]["spec_hash"] = "sha256:tampered"
    with pytest.raises(ValueError, match="SPEC_IDENTITY_HASH_MISMATCH"):
        _run(tmp_path, payload)


def test_cli_rejects_user_supplied_derived_plan_controls(tmp_path: Path) -> None:
    payload = _payload()
    payload["candidates"][0]["plan_signature"] = "forged"
    with pytest.raises(ValueError, match="M2_DERIVED_FIELD_FORBIDDEN:plan_signature"):
        _run(tmp_path, payload)


def test_cli_rejects_user_supplied_human_approval_controls(tmp_path: Path) -> None:
    payload = _payload()
    payload["candidates"][0]["human_gates"] = {
        "coverage_review_approved": True,
        "substantive_review_approved": True,
        "reusable_variant_approved": True,
    }
    with pytest.raises(ValueError, match="M2_DERIVED_FIELD_FORBIDDEN:human_gates"):
        _run(tmp_path, payload)
