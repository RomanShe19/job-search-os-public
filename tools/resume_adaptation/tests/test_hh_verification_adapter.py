from __future__ import annotations

import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import pytest

from resume_adaptation.hh_verification_adapter import (
    HHVerificationAdapterError,
    HHVerificationContract,
    build_hh_planning_batch,
    load_hh_verification_evidence,
)
from resume_adaptation.models import ApplicationChannel, PipelineOpportunityRecord


def _sha(raw: bytes) -> str:
    return "sha256:" + sha256(raw).hexdigest()


def _contract() -> HHVerificationContract:
    return HHVerificationContract(
        qualification_adapter_ref="q-v5",
        qualification_model_ref="gpt-test",
        qualification_contract_digest="sha256:" + "1" * 64,
        verification_adapter_ref="v-v1",
        verification_model_ref="gpt-test",
        verification_contract_digest="sha256:" + "2" * 64,
        final_verifier_adapter_ref="f-v1",
        final_verifier_contract_digest="sha256:" + "3" * 64,
        exact_reuse_ttl_hours=24,
    )


def _write_run(
    root: Path,
    verification_id: str,
    *,
    row: dict[str, object],
    completed_at: str = "2026-09-10T07:00:00+00:00",
    contract: HHVerificationContract | None = None,
) -> None:
    contract = contract or _contract()
    run = root / "runs" / verification_id
    run.mkdir(parents=True)
    results = (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode()
    (run / "results.jsonl").write_bytes(results)
    manifest = {
        "schema_version": 1,
        "verification_id": verification_id,
        "state": "COMPLETE",
        "source_qualification_id": "qual-1",
        "source_candidate_batch_digest": "sha256:" + "4" * 64,
        "qualification_adapter_ref": contract.qualification_adapter_ref,
        "qualification_model_ref": contract.qualification_model_ref,
        "qualification_contract_digest": contract.qualification_contract_digest,
        "verification_adapter_ref": contract.verification_adapter_ref,
        "verification_model_ref": contract.verification_model_ref,
        "verification_contract_digest": contract.verification_contract_digest,
        "final_verifier_adapter_ref": contract.final_verifier_adapter_ref,
        "final_verifier_contract_digest": contract.final_verifier_contract_digest,
        "exact_reuse_ttl_hours": contract.exact_reuse_ttl_hours,
        "counts": {"targets": 1},
        "completed_at": completed_at,
        "pipeline_write_count": 0,
        "cv_fork_count": 0,
        "auto_apply_count": 0,
        "results_ref": f"runs/{verification_id}/results.jsonl",
        "results_digest": _sha(results),
    }
    (run / "verification.json").write_text(json.dumps(manifest), encoding="utf-8")


def _row(
    vacancy_id: str = "42",
    *,
    cv_adaptation: str = "LIGHT",
    state: str = "PREPARATION_REQUIRED",
    final_verifier: str | None = None,
) -> dict[str, object]:
    final = (
        None
        if final_verifier is None
        else {"verdict": final_verifier, "reason_code": "TEST", "reason": "fixture"}
    )
    return {
        "vacancy_id": vacancy_id,
        "qualification_state": "ACTIONABLE",
        "state": state,
        "exact_url": f"https://hh.ru/vacancy/{vacancy_id}",
        "title": "Delivery Manager",
        "company_name": "Example",
        "vacancy_status": "LIVE",
        "verified_at": "2026-09-10T06:30:00+00:00",
        "evidence_digest": "sha256:" + "5" * 64,
        "source_failure": None,
        "semantic_failure": None,
        "semantic_decision": {
            "vacancy_id": vacancy_id,
            "scope": "PASS",
            "geography": "PASS",
            "work_from_russia": "NOT_APPLICABLE",
            "eligibility": "PASS",
            "fit": "APPLY",
            "cv_adaptation": cv_adaptation,
            "requirements": [
                {
                    "requirement": "B2B implementation delivery",
                    "assessment": "CONFIRMED",
                    "jd_evidence": "omitted from adapter",
                    "profile_evidence": "omitted from adapter",
                }
            ],
            "reason_code": "FIT",
            "reason": "fixture",
            "cover_letter_draft": "must not leak into sanitized evidence",
        },
        "final_verifier": final,
    }


def _pipeline(vacancy_id: str = "42", opp: str = "OPP-0042") -> PipelineOpportunityRecord:
    return PipelineOpportunityRecord(
        row_number=100,
        company="Example",
        vacancy_title="Delivery Manager",
        source="HeadHunter",
        source_class="HH",
        vacancy_url=f"https://hh.ru/vacancy/{vacancy_id}?from=search",
        checked_at="10.09.2026",
        vacancy_status="Активна",
        fit_decision="Откликаться",
        readiness="Не готова",
        adaptation_label="Лёгкая",
        resume_version="",
        stage="К отклику",
        opportunity_id=opp,
        priority="P1",
        application_channel=ApplicationChannel.HEADHUNTER,
        blockers=(),
    )


def test_adapter_sanitizes_hh_result_and_binds_current_contract(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    _write_run(root, "verify-20260910T070000-aabbccdd", row=_row())
    result = load_hh_verification_evidence(
        root,
        contract=_contract(),
        now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
    )
    assert len(result) == 1
    item = result[0]
    assert item.cv_adaptation == "LIGHT"
    assert item.fit == "APPLY"
    assert item.requirements[0].requirement == "B2B implementation delivery"
    assert "cover_letter" not in repr(item)
    assert item.within_exact_ttl is True


def test_results_digest_mismatch_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    verification_id = "verify-20260910T070000-aabbccdd"
    _write_run(root, verification_id, row=_row())
    path = root / "runs" / verification_id / "results.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    with pytest.raises(HHVerificationAdapterError, match="DIGEST_MISMATCH"):
        load_hh_verification_evidence(
            root,
            contract=_contract(),
            verification_ids=[verification_id],
            now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
        )


def test_newer_unresolved_run_blocks_fallback_to_older_live(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    _write_run(
        root,
        "verify-20260910T070000-aabbccdd",
        row=_row(),
        completed_at="2026-09-10T07:00:00+00:00",
    )
    unresolved = _row()
    unresolved["state"] = "SOURCE_UNRESOLVED"
    unresolved["vacancy_status"] = "UNRESOLVED"
    unresolved["verified_at"] = None
    unresolved["evidence_digest"] = None
    unresolved["semantic_decision"] = None
    unresolved["final_verifier"] = None
    _write_run(
        root,
        "verify-20260910T073000-eeff0011",
        row=unresolved,
        completed_at="2026-09-10T07:30:00+00:00",
    )
    result = load_hh_verification_evidence(
        root,
        contract=_contract(),
        now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
    )
    assert result[0].source_state == "SOURCE_UNRESOLVED"


def test_p1_join_uses_hh_cv_decision_not_pipeline_adaptation_label(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    _write_run(
        root,
        "verify-20260910T070000-aabbccdd",
        row=_row(cv_adaptation="NONE", state="READY", final_verifier="PASS"),
    )
    evidence = load_hh_verification_evidence(
        root,
        contract=_contract(),
        now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
    )
    batch = build_hh_planning_batch([_pipeline()], evidence)
    assert batch.blocking_issue_count == 0
    assert batch.opportunities[0].source_adaptation_label == "NONE"
    assert batch.opportunities[0].vacancy_fingerprint == "sha256:" + "5" * 64


def test_p1_join_blocks_newer_unresolved_evidence(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    unresolved = _row()
    unresolved["state"] = "SOURCE_UNRESOLVED"
    unresolved["vacancy_status"] = "UNRESOLVED"
    unresolved["verified_at"] = None
    unresolved["evidence_digest"] = None
    unresolved["semantic_decision"] = None
    unresolved["final_verifier"] = None
    _write_run(root, "verify-20260910T070000-aabbccdd", row=unresolved)
    evidence = load_hh_verification_evidence(
        root,
        contract=_contract(),
        now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
    )
    batch = build_hh_planning_batch([_pipeline()], evidence)
    assert batch.opportunities == ()
    assert batch.blocking_issue_count == 1
    assert batch.issues[0].code == "HH_VERIFICATION_NOT_PLANNABLE"


def test_p1_join_marks_stale_exact_evidence_nonblocking_for_dry_run(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    _write_run(root, "verify-20260910T070000-aabbccdd", row=_row())
    evidence = load_hh_verification_evidence(
        root,
        contract=_contract(),
        now=datetime(2026, 9, 12, 8, 0, tzinfo=UTC),
    )
    batch = build_hh_planning_batch([_pipeline()], evidence)
    assert len(batch.opportunities) == 1
    assert batch.blocking_issue_count == 0
    assert batch.issues[0].code == "HH_EVIDENCE_OUTSIDE_MATERIALIZATION_TTL"
    assert batch.issues[0].blocking is False


def test_semantic_identity_mismatch_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    row = _row()
    assert isinstance(row["semantic_decision"], dict)
    row["semantic_decision"]["vacancy_id"] = "99"
    _write_run(root, "verify-20260910T070000-aabbccdd", row=row)
    with pytest.raises(HHVerificationAdapterError, match="SEMANTIC_IDENTITY_MISMATCH"):
        load_hh_verification_evidence(
            root,
            contract=_contract(),
            now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
        )


def test_current_adapter_refs_with_wrong_digest_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    verification_id = "verify-20260910T070000-aabbccdd"
    _write_run(root, verification_id, row=_row())
    manifest_path = root / "runs" / verification_id / "verification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["verification_contract_digest"] = "sha256:" + "9" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(HHVerificationAdapterError, match="CURRENT_CONTRACT_FIELD_MISMATCH"):
        load_hh_verification_evidence(
            root,
            contract=_contract(),
            now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
        )


def test_old_contract_run_is_ignored_during_auto_scan(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    current = _contract()
    old = HHVerificationContract(
        qualification_adapter_ref="old-q",
        qualification_model_ref=current.qualification_model_ref,
        qualification_contract_digest=current.qualification_contract_digest,
        verification_adapter_ref="old-v",
        verification_model_ref=current.verification_model_ref,
        verification_contract_digest=current.verification_contract_digest,
        final_verifier_adapter_ref="old-f",
        final_verifier_contract_digest=current.final_verifier_contract_digest,
        exact_reuse_ttl_hours=24,
    )
    _write_run(
        root,
        "verify-20260909T070000-aabbccdd",
        row=_row(vacancy_id="41"),
        contract=old,
    )
    _write_run(
        root,
        "verify-20260910T070000-eeff0011",
        row=_row(vacancy_id="42"),
    )
    result = load_hh_verification_evidence(
        root,
        contract=_contract(),
        now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
    )
    assert [item.vacancy_id for item in result] == ["42"]


def test_ready_with_light_adaptation_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    _write_run(
        root,
        "verify-20260910T070000-aabbccdd",
        row=_row(cv_adaptation="LIGHT", state="READY", final_verifier="PASS"),
    )
    with pytest.raises(HHVerificationAdapterError, match="STATE_CV_MISMATCH"):
        load_hh_verification_evidence(
            root,
            contract=_contract(),
            now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
        )


def test_preparation_none_requires_final_fail(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    _write_run(
        root,
        "verify-20260910T070000-aabbccdd",
        row=_row(cv_adaptation="NONE", state="PREPARATION_REQUIRED"),
    )
    with pytest.raises(HHVerificationAdapterError, match="PREPARATION_INVARIANT_FAILED"):
        load_hh_verification_evidence(
            root,
            contract=_contract(),
            now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
        )


def test_pipeline_duplicate_hh_vacancy_is_not_double_planned(tmp_path: Path) -> None:
    root = tmp_path / "hh_verification"
    _write_run(root, "verify-20260910T070000-aabbccdd", row=_row())
    evidence = load_hh_verification_evidence(
        root,
        contract=_contract(),
        now=datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
    )
    batch = build_hh_planning_batch(
        [_pipeline(opp="OPP-0042"), _pipeline(opp="OPP-9999")], evidence
    )
    assert [item.opportunity_id for item in batch.opportunities] == ["OPP-0042"]
    assert any(issue.code == "PIPELINE_DUPLICATE_HH_VACANCY" for issue in batch.issues)
