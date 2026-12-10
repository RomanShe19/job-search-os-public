from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from hh_retrieval.qualification_attempt import (
    PROCESS_FAILURE_FILE,
    create_process_attempt,
    is_incomplete_process_attempt,
    read_process_failure,
)
from hh_retrieval.qualification_chunk_service import qualify_candidate_chunk
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_inputs import TextContext, load_latest_candidate_batch
from hh_retrieval.qualification_models import QualificationReasonCode
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_semantic import (
    GENERIC_SEMANTIC_FAILURE_CODE,
    SemanticAdapterConfig,
    SemanticAdapterError,
    SubprocessSemanticAdapter,
)
from hh_retrieval.qualification_service import QualificationServiceError
from hh_retrieval.qualification_state import QualificationStateError

from tests.qualification_helpers import NOW, establish_operator_batch, normalized_candidate
from tests.test_qualification_process import _setup_structured


def _candidate(tmp_path: Path):
    root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("101"),)
    )
    return load_latest_candidate_batch(root).candidates[0]


def _contexts() -> tuple[TextContext, TextContext]:
    return (
        TextContext(digest="sha256:" + "a" * 64, text="policy"),
        TextContext(digest="sha256:" + "b" * 64, text="profile"),
    )


def _child_pythonpath() -> dict[str, str]:
    """Make the src-layout package explicit for child Python processes under pytest."""
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[1] / "src")
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = src if not existing else src + os.pathsep + existing
    return env


def test_codex_child_emits_only_safe_failure_token_for_invalid_request() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "hh_retrieval.qualification_codex"],
        input=b"{}",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=10,
        env=_child_pythonpath(),
    )

    assert completed.returncode == 3
    assert completed.stdout == b""
    assert completed.stderr.decode("ascii").strip() == (
        "SEMANTIC_CODEX_FAILED_CLOSED:REQUEST_SCHEMA_INVALID"
    )


def test_subprocess_adapter_extracts_strict_safe_child_failure_code(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path)
    policy, profile = _contexts()
    code = (
        "import sys; "
        "print('SEMANTIC_CODEX_FAILED_CLOSED:RUNTIME_TIMEOUT', file=sys.stderr); "
        "raise SystemExit(3)"
    )
    adapter = SubprocessSemanticAdapter(
        SemanticAdapterConfig(command=(sys.executable, "-c", code), timeout_seconds=10)
    )

    with pytest.raises(SemanticAdapterError, match=r"^RUNTIME_TIMEOUT$"):
        adapter.evaluate(candidates=(candidate,), policy=policy, profile=profile)


def test_subprocess_adapter_never_surfaces_arbitrary_child_stderr(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path)
    policy, profile = _contexts()
    secret = "UNTRUSTED_MODEL_OR_PROVIDER_PROSE_MUST_NOT_SURFACE"
    code = f"import sys; print({secret!r}, file=sys.stderr); raise SystemExit(3)"
    adapter = SubprocessSemanticAdapter(
        SemanticAdapterConfig(command=(sys.executable, "-c", code), timeout_seconds=10)
    )

    with pytest.raises(SemanticAdapterError) as caught:
        adapter.evaluate(candidates=(candidate,), policy=policy, profile=profile)

    assert str(caught.value) == "Semantic adapter returned a non-zero exit status."
    assert secret not in str(caught.value)


def test_subprocess_adapter_rejects_unreviewed_prefixed_failure_code(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path)
    policy, profile = _contexts()
    secret = "UNREVIEWED_SECRET_TOKEN"
    code = (
        "import sys; "
        f"print('SEMANTIC_CODEX_FAILED_CLOSED:{secret}', file=sys.stderr); "
        "raise SystemExit(3)"
    )
    adapter = SubprocessSemanticAdapter(
        SemanticAdapterConfig(command=(sys.executable, "-c", code), timeout_seconds=10)
    )

    with pytest.raises(SemanticAdapterError) as caught:
        adapter.evaluate(candidates=(candidate,), policy=policy, profile=profile)

    assert str(caught.value) == "Semantic adapter returned a non-zero exit status."
    assert secret not in str(caught.value)


class _UnsafeFailureEvaluator:
    def evaluate(self, *, candidates, policy, profile):
        del candidates, policy, profile
        raise SemanticAdapterError("provider prose with candidate-sensitive details")


class _SafeFailureEvaluator:
    def evaluate(self, *, candidates, policy, profile):
        del candidates, policy, profile
        raise SemanticAdapterError("RUNTIME_FAILED")


@pytest.mark.parametrize(
    ("evaluator", "expected_detail"),
    (
        (_SafeFailureEvaluator(), "RUNTIME_FAILED"),
        (_UnsafeFailureEvaluator(), GENERIC_SEMANTIC_FAILURE_CODE),
    ),
)
def test_process_chunk_persists_only_bounded_safe_failure_marker(
    tmp_path: Path,
    evaluator,
    expected_detail: str,
) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 1)
    source = load_latest_candidate_batch(operator_root)

    with pytest.raises(QualificationServiceError) as caught:
        qualify_candidate_chunk(
            source=source,
            candidate_ids=("100000",),
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )

    assert caught.value.reason_code is QualificationReasonCode.SEMANTIC_ADAPTER_FAILED
    assert str(caught.value) == expected_detail

    run_dirs = [
        child
        for child in (qroot / "runs").iterdir()
        if child.is_dir() and (child / "process_attempt.json").is_file()
    ]
    assert len(run_dirs) == 1
    qualification_id = run_dirs[0].name
    assert not (run_dirs[0] / "qualification.json").exists()
    assert (run_dirs[0] / PROCESS_FAILURE_FILE).is_file()

    failure = read_process_failure(qroot, qualification_id)
    assert failure["qualification_reason_code"] == "SEMANTIC_ADAPTER_FAILED"
    assert failure["safe_detail_code"] == expected_detail
    assert failure["source_operation_id"] == operation_id
    assert str(failure["candidate_ids_digest"]).startswith("sha256:")
    assert is_incomplete_process_attempt(qroot, qualification_id)

    raw = (run_dirs[0] / PROCESS_FAILURE_FILE).read_text(encoding="utf-8")
    assert "provider prose" not in raw
    assert "candidate-sensitive" not in raw

    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    coverage = Counter(row["coverage_state"] for row in cohort["candidate_versions"])
    assert coverage == Counter({"PENDING": 1})
    assert cohort["qualification_refs"] == []


def test_legacy_incomplete_attempt_without_failure_marker_remains_recoverable(
    tmp_path: Path,
) -> None:
    operator_root, operation_id, qroot, _config = _setup_structured(tmp_path, 1)
    source = load_latest_candidate_batch(operator_root)
    assert source.candidate_batch_digest is not None
    qualification_id = "qual-20260905T100000-legacy0001"

    create_process_attempt(
        qroot,
        qualification_id,
        source_operation_id=operation_id,
        source_candidate_batch_digest=source.candidate_batch_digest,
        created_at=NOW,
    )

    assert is_incomplete_process_attempt(qroot, qualification_id)
    assert not (qroot / "runs" / qualification_id / PROCESS_FAILURE_FILE).exists()

    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    assert Counter(row["coverage_state"] for row in cohort["candidate_versions"]) == Counter(
        {"PENDING": 1}
    )


def test_corrupt_failure_marker_fails_closed(tmp_path: Path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 1)
    source = load_latest_candidate_batch(operator_root)

    with pytest.raises(QualificationServiceError):
        qualify_candidate_chunk(
            source=source,
            candidate_ids=("100000",),
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=_SafeFailureEvaluator(),
        )

    run_dir = next(child for child in (qroot / "runs").iterdir() if child.is_dir())
    path = run_dir / PROCESS_FAILURE_FILE
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["safe_detail_code"] = "unsafe free text"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(QualificationStateError):
        is_incomplete_process_attempt(qroot, run_dir.name)
