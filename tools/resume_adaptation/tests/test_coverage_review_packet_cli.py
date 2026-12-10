from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import resume_adaptation.coverage_review_packet_cli as packet_cli


def test_private_output_requires_runtime_and_local_suffix(tmp_path: Path) -> None:
    runtime_root = tmp_path / ".runtime"
    runtime_root.mkdir()

    with pytest.raises(ValueError, match="M7_PRIVATE_OUTPUT_SUFFIX_REQUIRED"):
        packet_cli._assert_private_output_path(
            runtime_root / "packet.json",
            runtime_root=runtime_root,
        )
    with pytest.raises(ValueError, match="M7_PRIVATE_OUTPUT_RUNTIME_REQUIRED"):
        packet_cli._assert_private_output_path(
            tmp_path / "outside" / "packet.local.json",
            runtime_root=runtime_root,
        )

    packet_cli._assert_private_output_path(
        runtime_root / "private" / "packet.local.json",
        runtime_root=runtime_root,
    )


def test_cli_writes_private_packet_then_only_hashes_it_into_safe_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    m1_path = tmp_path / "m1.json"
    input_path = tmp_path / "input.json"
    verification_root = tmp_path / "verification"
    runtime_root = tmp_path / ".runtime"
    private_path = runtime_root / "private" / "packet.local.json"
    safe_path = runtime_root / "safe.json"
    m1_path.write_text("{}", encoding="utf-8")
    input_path.write_text("{}", encoding="utf-8")

    def _run(*args, **kwargs):
        return (
            {
                "schema_version": 1,
                "state": "PASS",
                "write_mode": "READ_ONLY",
                "authorization_state": "ZERO_WRITE_ONLY",
                "external_write_count": 0,
                "materialization_authority": False,
                "human_approval_authority": False,
                "review_case_count": 1,
                "triggering_operation_count": 1,
                "pending_review_case_count": 1,
                "items": [{"opportunity_id": "OPP-1"}],
            },
            {
                "schema_version": 1,
                "classification": "LOCAL_PRIVATE_HUMAN_REVIEW",
                "review_state": "PENDING_HUMAN_REVIEW",
                "private_text": "candidate private prose",
            },
        )

    monkeypatch.setattr(packet_cli, "run", _run)
    monkeypatch.setattr(packet_cli, "_runtime_root", lambda: runtime_root)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "resume-adaptation-hh-coverage-review-packet",
            str(m1_path),
            str(input_path),
            "--verification-root",
            str(verification_root),
            "--private-output",
            str(private_path),
            "--output",
            str(safe_path),
        ],
    )

    assert packet_cli.main() == 0
    private = json.loads(private_path.read_text(encoding="utf-8"))
    safe = json.loads(safe_path.read_text(encoding="utf-8"))
    assert private["private_text"] == "candidate private prose"
    assert "candidate private prose" not in safe_path.read_text(encoding="utf-8")
    assert len(safe["private_packet_sha256"]) == 64
    assert safe["private_packet_sha256"] == packet_cli._file_sha256(private_path)
    assert safe["private_packet_persisted_under_runtime"] is True


def test_cli_failure_is_stopped_safe_without_private_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    m1_path = tmp_path / "m1.json"
    input_path = tmp_path / "input.json"
    runtime_root = tmp_path / ".runtime"
    private_path = runtime_root / "private" / "packet.local.json"
    m1_path.write_text("{}", encoding="utf-8")
    input_path.write_text("{}", encoding="utf-8")

    def _blocked(*args, **kwargs):
        raise ValueError("M7_TEST_BLOCKED")

    monkeypatch.setattr(packet_cli, "run", _blocked)
    monkeypatch.setattr(packet_cli, "_runtime_root", lambda: runtime_root)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "resume-adaptation-hh-coverage-review-packet",
            str(m1_path),
            str(input_path),
            "--verification-root",
            str(tmp_path / "verification"),
            "--private-output",
            str(private_path),
        ],
    )

    assert packet_cli.main() == 2
    error = json.loads(capsys.readouterr().err)
    assert error["state"] == "STOPPED_SAFE"
    assert error["error"] == "M7_TEST_BLOCKED"
    assert error["external_write_count"] == 0
    assert error["materialization_authority"] is False
    assert error["human_approval_authority"] is False
    assert not private_path.exists()


def test_cli_rejects_private_path_outside_exact_runtime_before_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime_root = tmp_path / "package" / ".runtime"
    outside = tmp_path / "other" / ".runtime" / "packet.local.json"
    called = False

    def _run(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("run must not be called")

    monkeypatch.setattr(packet_cli, "run", _run)
    monkeypatch.setattr(packet_cli, "_runtime_root", lambda: runtime_root)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "resume-adaptation-hh-coverage-review-packet",
            str(tmp_path / "m1.json"),
            str(tmp_path / "input.json"),
            "--verification-root",
            str(tmp_path / "verification"),
            "--private-output",
            str(outside),
        ],
    )

    assert packet_cli.main() == 2
    assert called is False
    error = json.loads(capsys.readouterr().err)
    assert error["error"] == "M7_PRIVATE_OUTPUT_RUNTIME_REQUIRED"
    assert not outside.exists()
