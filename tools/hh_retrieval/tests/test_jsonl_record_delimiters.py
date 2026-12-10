from __future__ import annotations

import json
from pathlib import Path

import pytest

import hh_retrieval.verification_obligations as verification_obligations
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_inputs import load_latest_candidate_batch, load_pipeline_snapshot
from hh_retrieval.qualification_reconcile import _read_decisions
from hh_retrieval.qualification_state import create_qualification_run, validate_qualification_root
from hh_retrieval.verification_obligations import VerificationObligation, _validate_resolution
from hh_retrieval.verification_qualification_binding import _read_rows

from tests.qualification_helpers import (
    CONTRACT_REF,
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_pipeline_jsonl,
)


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
def test_candidate_batch_jsonl_uses_literal_lf_record_boundaries(
    tmp_path: Path,
    separator: str,
) -> None:
    title = f"Delivery{separator}Manager"
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("101", title=title),),
    )

    latest = load_latest_candidate_batch(operator_root)
    exact = load_candidate_batch_by_operation(operator_root, operation_id)

    assert latest.candidates[0].title == title
    assert exact.source.candidates[0].title == title


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
def test_pipeline_jsonl_uses_literal_lf_record_boundaries(
    tmp_path: Path,
    separator: str,
) -> None:
    vacancy = f"Delivery{separator}Manager"
    path = write_pipeline_jsonl(
        tmp_path / "pipeline.jsonl",
        (
            {
                "company": "Example",
                "vacancy": vacancy,
                "exact_url": "https://hh.ru/vacancy/101",
                "readiness": "История",
                "stage": "Отклик отправлен",
                "date_applied": "2026-09-08",
                "opportunity_id": "OPP-1001",
                "batch_id": "BATCH_010",
            },
        ),
        now=NOW,
    )

    snapshot = load_pipeline_snapshot(path, now=NOW, max_age_hours=24)

    assert snapshot.records[0].vacancy == vacancy


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
def test_qualification_decision_jsonl_uses_literal_lf_record_boundaries(
    tmp_path: Path,
    separator: str,
) -> None:
    qroot = validate_qualification_root(tmp_path / "qualification")
    qualification_id = "qual-jsonl-lf-test"
    run_dir = create_qualification_run(qroot, qualification_id)
    row = {
        "vacancy_id": "101",
        "state": "ACTIONABLE",
        "reason": f"Supported{separator}reason",
    }
    (run_dir / "decisions.jsonl").write_text(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )

    assert _read_decisions(qroot, qualification_id) == {"101": "ACTIONABLE"}
    assert _read_rows(qroot, qualification_id) == (row,)


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
def test_verification_result_jsonl_uses_literal_lf_record_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    separator: str,
) -> None:
    verification_id = "verify-jsonl-lf-test"
    qualification_id = "qual-jsonl-lf-test"
    operation_id = "op-hh-inc-jsonl-lf-test"
    candidate_digest = "sha256:" + "d" * 64
    retrieval_run_id = "hh-inc-jsonl-lf-test"
    row = {
        "vacancy_id": "101",
        "state": "SKIP_SCOPE",
        "reason": f"Resolved{separator}reason",
    }
    raw = (
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    monkeypatch.setattr(verification_obligations, "read_results_bytes", lambda *_args: raw)

    obligation = VerificationObligation(
        qualification_id=qualification_id,
        source_operation_id=operation_id,
        source_candidate_batch_digest=candidate_digest,
        completed_at=NOW,
        target_ids=("101",),
    )
    binding_manifest = {
        "source_retrieval_run_id": retrieval_run_id,
        "source_operational_contract_ref": CONTRACT_REF,
    }
    manifest = {
        "source_qualification_id": qualification_id,
        "source_operation_id": operation_id,
        "source_retrieval_run_id": retrieval_run_id,
        "source_candidate_batch_digest": candidate_digest,
        "source_operational_contract_ref": CONTRACT_REF,
        "counts": {"targets": 1},
    }

    _validate_resolution(
        verification_root=tmp_path / "verification",
        verification_id=verification_id,
        manifest=manifest,
        obligation=obligation,
        binding_manifest=binding_manifest,
    )
