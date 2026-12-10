from __future__ import annotations

from pathlib import Path

import pytest

from hh_retrieval.qualification_models import (
    DuplicateState,
    QualificationCandidateState,
    QualificationDecisionRow,
)
from hh_retrieval.qualification_state import (
    QualificationStateError,
    create_qualification_run,
    read_decisions_bytes,
    read_qualification_manifest,
    validate_qualification_root,
    write_qualification_artifacts,
)


def _row(vacancy_id: str = "101") -> QualificationDecisionRow:
    return QualificationDecisionRow(
        vacancy_id=vacancy_id,
        duplicate_state=DuplicateState.CLEAR,
        state=QualificationCandidateState.DEFERRED_JIT_LIMIT,
    )


def test_qualification_artifacts_are_immutable_and_digest_verified(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    qualification_id = "qual-20260902T120000-test"
    create_qualification_run(root, qualification_id)

    ref, digest = write_qualification_artifacts(
        root,
        qualification_id,
        decisions=(_row(),),
        manifest={
            "state": "COMPLETE",
            "source_operation_id": "op-hh-inc-test",
            "counts": {"input": 1},
            "actionable_ids": [],
        },
    )

    assert ref == f"runs/{qualification_id}/qualification.json"
    assert digest.startswith("sha256:")
    manifest = read_qualification_manifest(root, qualification_id)
    assert manifest["decisions_digest"].startswith("sha256:")
    assert read_decisions_bytes(root, qualification_id)

    with pytest.raises(QualificationStateError, match="immutable"):
        write_qualification_artifacts(
            root,
            qualification_id,
            decisions=(_row(),),
            manifest={"state": "COMPLETE"},
        )


def test_qualification_runtime_rejects_symlink_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable on this platform")

    with pytest.raises(QualificationStateError, match="must not be a symlink"):
        validate_qualification_root(link)


def test_manifest_detects_decisions_tamper(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    qualification_id = "qual-20260902T120000-test"
    run_dir = create_qualification_run(root, qualification_id)
    write_qualification_artifacts(
        root,
        qualification_id,
        decisions=(_row(),),
        manifest={"state": "COMPLETE", "counts": {"input": 1}, "actionable_ids": []},
    )
    decisions = run_dir / "decisions.jsonl"
    decisions.write_text("{}\n", encoding="utf-8")

    with pytest.raises(QualificationStateError, match="digest"):
        read_qualification_manifest(root, qualification_id)
