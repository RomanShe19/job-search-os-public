from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.verification_models import (
    VerificationCandidateState,
    VerificationDecisionRow,
)
from hh_retrieval.verification_state import (
    VerificationStateError,
    create_verification_run,
    read_pipeline_bytes,
    read_results_bytes,
    read_verification_manifest,
    validate_verification_root,
    write_verification_artifacts,
)


def _row() -> VerificationDecisionRow:
    return VerificationDecisionRow(
        vacancy_id="101",
        qualification_state="ACTIONABLE",
        state=VerificationCandidateState.SKIP_CLOSED,
        exact_url="https://hh.ru/vacancy/101",
        title="IT Project Manager",
        company_name="Example",
        vacancy_status="CLOSED",
        verified_at="2026-09-04T06:00:00+00:00",
        evidence_digest="sha256:" + "a" * 64,
        source_failure=None,
        semantic_failure=None,
    )


def test_verification_artifacts_are_immutable_and_read_back_verified(tmp_path: Path) -> None:
    root = validate_verification_root(tmp_path / "verification")
    verification_id = "verify-20260904T060000-test"
    create_verification_run(root, verification_id)
    pipeline = {
        "schema_version": 1,
        "verification_id": verification_id,
        "vacancy_id": "101",
        "company_name": "Example",
        "vacancy_title": "IT Project Manager",
        "exact_url": "https://hh.ru/vacancy/101",
        "readiness": "READY",
        "fit": "APPLY",
        "cv_adaptation": "NONE",
        "verified_at": "2026-09-04T06:00:00+00:00",
        "evidence_digest": "sha256:" + "a" * 64,
        "source": "HH",
    }
    artifact_ref, digest, pipeline_ref, pipeline_digest = write_verification_artifacts(
        root,
        verification_id,
        rows=(_row(),),
        manifest={"state": "COMPLETE", "pipeline_write_count": 0, "auto_apply_count": 0},
        pipeline_rows=(pipeline,),
    )

    assert artifact_ref == f"runs/{verification_id}/verification.json"
    assert digest.startswith("sha256:")
    assert pipeline_ref == f"runs/{verification_id}/pipeline_handoff.jsonl"
    assert pipeline_digest and pipeline_digest.startswith("sha256:")
    manifest = read_verification_manifest(root, verification_id)
    assert manifest["pipeline_write_count"] == 0
    assert manifest["auto_apply_count"] == 0
    assert json.loads(read_results_bytes(root, verification_id).decode().strip())["vacancy_id"] == "101"
    assert json.loads(read_pipeline_bytes(root, verification_id).decode().strip())["readiness"] == "READY"

    with pytest.raises(VerificationStateError, match="immutable"):
        write_verification_artifacts(
            root,
            verification_id,
            rows=(_row(),),
            manifest={"state": "COMPLETE"},
            pipeline_rows=(),
        )


def test_verification_root_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "verification"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(VerificationStateError, match="symlink"):
        validate_verification_root(link)
