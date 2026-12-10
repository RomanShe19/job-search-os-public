from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from hh_retrieval.cohort_receipt import (
    MAX_RECEIPT_BYTES,
    CohortReceiptError,
    build_cohort_receipt,
    read_cohort_receipt,
    write_cohort_receipt,
)


OPERATION_ID = "op-hh-inc-20260904T120000-test"
DIGEST = "sha256:" + "a" * 64


def _cohort(*, coverage_state: str = "SEMANTIC_COMPLETED") -> dict[str, object]:
    qualification_id = "qual-test" if coverage_state == "SEMANTIC_COMPLETED" else None
    return {
        "cohort_id": OPERATION_ID,
        "source_operation_id": OPERATION_ID,
        "source_retrieval_run_id": "hh-inc-20260904T120000-test",
        "source_epoch_id": "epoch-20260904-test",
        "source_candidate_batch_ref": f"operations/{OPERATION_ID}/candidate_batch.jsonl",
        "source_candidate_batch_digest": DIGEST,
        "operational_contract_ref": DIGEST,
        "lifecycle_state": (
            "SEMANTIC_COMPLETE" if coverage_state != "PENDING" else "ACTIVE"
        ),
        "candidate_versions": [
            {
                "vacancy_id": "123456",
                "fingerprint": DIGEST,
                "disposition": "NEW",
                "coverage_state": coverage_state,
                "qualification_id": qualification_id,
            }
        ],
        "qualification_refs": [] if qualification_id is None else [qualification_id],
        "profile_digest": DIGEST,
        "fact_pack_digest": DIGEST,
        "fact_pack_provenance_digest": DIGEST,
        "policy_digest": DIGEST,
        "adapter_ref": "synthetic-adapter",
        "model_ref": "synthetic-model",
        "legacy_import": False,
    }


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "qualification"
    root.mkdir()
    return root


def test_complete_receipt_has_verified_index_and_immutable_copy(tmp_path: Path) -> None:
    root = _root(tmp_path)
    payload = build_cohort_receipt(
        _cohort(),
        verification_resolved=1,
        verification_pending=0,
        verification_no_target=0,
    )

    written = write_cohort_receipt(root, payload)

    assert written.completed_ref == f"receipts/completed/{OPERATION_ID}.json"
    assert written.receipt_digest == payload["receipt_digest"]
    assert read_cohort_receipt(root, OPERATION_ID, completed=False) == payload
    assert read_cohort_receipt(root, OPERATION_ID, completed=True) == payload
    assert payload["lifecycle_state"] == "COMPLETE"


def test_final_receipt_is_immutable_and_index_is_not_mutated_on_disagreement(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    original = build_cohort_receipt(
        _cohort(),
        verification_resolved=1,
        verification_pending=0,
        verification_no_target=0,
    )
    write_cohort_receipt(root, original)
    proposed = build_cohort_receipt(
        _cohort(),
        verification_resolved=1,
        verification_pending=0,
        verification_no_target=1,
    )

    with pytest.raises(CohortReceiptError, match="Immutable completed"):
        write_cohort_receipt(root, proposed)

    assert read_cohort_receipt(root, OPERATION_ID, completed=False) == original
    assert read_cohort_receipt(root, OPERATION_ID, completed=True) == original


def test_tampered_receipt_fails_digest_validation(tmp_path: Path) -> None:
    root = _root(tmp_path)
    payload = build_cohort_receipt(
        _cohort(),
        verification_resolved=1,
        verification_pending=0,
        verification_no_target=0,
    )
    write_cohort_receipt(root, payload)
    path = root / "receipts" / "completed" / f"{OPERATION_ID}.json"
    tampered = json.loads(path.read_text(encoding="utf-8"))
    tampered["semantic_completed"] = 0
    path.write_text(json.dumps(tampered), encoding="utf-8")

    with pytest.raises(CohortReceiptError, match="semantic conservation|digest"):
        read_cohort_receipt(root, OPERATION_ID, completed=True)


def test_oversized_receipt_fails_closed(tmp_path: Path) -> None:
    root = _root(tmp_path)
    path = root / "receipts" / "index" / f"{OPERATION_ID}.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x" * (MAX_RECEIPT_BYTES + 1))

    with pytest.raises(CohortReceiptError, match="oversized"):
        read_cohort_receipt(root, OPERATION_ID, completed=False)


def test_receipt_write_rejects_symlinked_receipts_root(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, root / "receipts", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable in this environment.")
    payload = build_cohort_receipt(
        _cohort(),
        verification_resolved=1,
        verification_pending=0,
        verification_no_target=0,
    )

    with pytest.raises(CohortReceiptError, match="symlink|escapes qualification root"):
        write_cohort_receipt(root, payload)


def test_pending_verification_is_not_written_as_complete(tmp_path: Path) -> None:
    root = _root(tmp_path)
    payload = build_cohort_receipt(
        _cohort(),
        verification_resolved=0,
        verification_pending=1,
        verification_no_target=0,
        network_blocker_reason="SESSION_CHALLENGED",
    )

    written = write_cohort_receipt(root, payload)

    assert written.completed_ref is None
    assert payload["lifecycle_state"] == "STOPPED_SAFE"
    assert not (root / "receipts" / "completed" / f"{OPERATION_ID}.json").exists()
