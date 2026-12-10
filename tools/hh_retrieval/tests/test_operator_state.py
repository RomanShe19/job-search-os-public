from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hh_retrieval.operator_models import CandidateBatchItem, EpochManifest
from hh_retrieval.operator_state import (
    OperatorBusyError,
    OperatorLock,
    OperatorStateError,
    atomic_write_json,
    create_epoch,
    create_operation,
    operation_dir,
    read_candidate_batch_bytes,
    read_operation,
    validate_runtime_root,
    write_candidate_batch,
    write_epoch_manifest,
    write_operation,
)

CONTRACT_REF = "sha256:" + "a" * 64


def batch_item(operation_id: str = "op-test") -> CandidateBatchItem:
    return CandidateBatchItem(
        operator_batch_schema_version=1,
        operation_id=operation_id,
        retrieval_run_id="run-test",
        operational_contract_ref=CONTRACT_REF,
        disposition="NEW",
        current_fingerprint="sha256:" + "b" * 64,
        previous_fingerprint=None,
        candidate={
            "vacancy_id": "101",
            "title": "Project Manager",
            "company_name": "Example",
            "exact_url": "https://hh.ru/vacancy/101",
        },
    )


def test_candidate_batch_is_immutable_deterministic_and_digest_verified(tmp_path: Path) -> None:
    root = validate_runtime_root(tmp_path / "runtime")
    create_operation(root, "op-test")

    artifact_ref, digest = write_candidate_batch(root, "op-test", (batch_item(),))
    raw = read_candidate_batch_bytes(root, "op-test")

    assert artifact_ref == "operations/op-test/candidate_batch.jsonl"
    assert raw.endswith(b"\n")
    assert digest == "sha256:" + hashlib.sha256(raw).hexdigest()
    with pytest.raises(OperatorStateError, match="immutable"):
        write_candidate_batch(root, "op-test", (batch_item(),))


def test_zero_delta_does_not_create_candidate_batch_artifact(tmp_path: Path) -> None:
    root = validate_runtime_root(tmp_path / "runtime")
    create_operation(root, "op-zero")

    artifact_ref, digest = write_candidate_batch(root, "op-zero", ())

    assert artifact_ref is None
    assert digest is None
    assert not (operation_dir(root, "op-zero") / "candidate_batch.jsonl").exists()


def test_operation_contract_must_match_owning_epoch(tmp_path: Path) -> None:
    root = validate_runtime_root(tmp_path / "runtime")
    epoch_id = "epoch-test"
    run_id = "run-test"
    operation_id = f"op-{run_id}"
    create_epoch(root, epoch_id)
    write_epoch_manifest(
        root,
        EpochManifest(
            schema_version=1,
            epoch_id=epoch_id,
            state="TRUSTED",
            operational_contract_ref=CONTRACT_REF,
            created_at="2026-09-02T00:00:00Z",
            activated_at="2026-09-02T00:00:01Z",
            baseline_run_id=None,
            baseline_output_digest=None,
        ),
    )
    create_operation(root, operation_id)
    write_operation(
        root,
        operation_id,
        {
            "mode": "ROUTINE",
            "state": "RUNNING",
            "epoch_id": epoch_id,
            "retrieval_run_id": run_id,
            "operational_contract_ref": CONTRACT_REF,
            "started_at": "2026-09-02T00:00:02Z",
            "reason_code": "NONE",
        },
    )
    tampered = read_operation(root, operation_id)
    tampered["operational_contract_ref"] = "sha256:" + "c" * 64
    atomic_write_json(root, operation_dir(root, operation_id) / "operation.json", tampered)

    with pytest.raises(OperatorStateError, match="disagrees with its epoch"):
        read_operation(root, operation_id)


def test_operator_lock_rejects_second_writer_then_releases(tmp_path: Path) -> None:
    root = validate_runtime_root(tmp_path / "runtime")

    with OperatorLock(root):
        with pytest.raises(OperatorBusyError):
            with OperatorLock(root):
                pass

    with OperatorLock(root):
        pass


def test_crashed_writer_releases_os_lock_without_stale_corruption(tmp_path: Path) -> None:
    root = validate_runtime_root(tmp_path / "runtime")
    source_root = Path(__file__).resolve().parents[1] / "src"
    env = dict(os.environ)
    env["HH_OPERATOR_TEST_ROOT"] = str(root)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(source_root), env.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    code = (
        "import os; from pathlib import Path; "
        "from hh_retrieval.operator_state import OperatorLock; "
        "lock=OperatorLock(Path(os.environ['HH_OPERATOR_TEST_ROOT'])); "
        "lock.__enter__(); os._exit(0)"
    )

    subprocess.run([sys.executable, "-c", code], env=env, check=True)

    with OperatorLock(root):
        pass  # Acquisition proves the crashed process released its OS lock.
    assert (root / "operator.lock").read_bytes() == b"0"


def test_runtime_root_symlink_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable on this test host.")

    with pytest.raises(OperatorStateError, match="symlink"):
        validate_runtime_root(link)


def test_nested_operation_symlink_escape_is_rejected(tmp_path: Path) -> None:
    root = validate_runtime_root(tmp_path / "runtime")
    outside = tmp_path / "outside"
    outside.mkdir()
    operations = root / "operations"
    operations.mkdir()
    link = operations / "op-test"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable on this test host.")

    with pytest.raises(OperatorStateError, match="symlink|escapes"):
        create_operation(root, "op-test")


def test_lock_file_contains_no_process_or_secret_metadata(tmp_path: Path) -> None:
    root = validate_runtime_root(tmp_path / "runtime")
    with OperatorLock(root):
        pass
    # Windows byte-range locks also deny a second local read while held.
    raw = (root / "operator.lock").read_bytes()

    assert raw == b"0"
    assert str(os.getpid()).encode() not in raw
