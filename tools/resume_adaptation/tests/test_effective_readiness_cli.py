from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from resume_adaptation.effective_readiness_cli import (
    EffectiveReadinessCliError,
    _assert_expected_sha256,
    _assert_runtime_output,
)


def test_expected_m10_hash_is_mandatory(tmp_path: Path) -> None:
    report = tmp_path / "m10.json"
    report.write_text("{}\n", encoding="utf-8")

    with pytest.raises(EffectiveReadinessCliError, match="M11_EXPECTED_M10_SHA256_REQUIRED"):
        _assert_expected_sha256(report, None)


def test_expected_m10_hash_must_match_exact_bytes(tmp_path: Path) -> None:
    report = tmp_path / "m10.json"
    report.write_text("{}\n", encoding="utf-8")
    actual = hashlib.sha256(report.read_bytes()).hexdigest()

    assert _assert_expected_sha256(report, actual) == actual
    with pytest.raises(EffectiveReadinessCliError, match="M11_M10_SHA256_MISMATCH"):
        _assert_expected_sha256(report, "0" * 64)


def test_safe_output_cannot_escape_package_runtime(tmp_path: Path) -> None:
    with pytest.raises(EffectiveReadinessCliError, match="M11_OUTPUT_OUTSIDE_PACKAGE_RUNTIME"):
        _assert_runtime_output(tmp_path / "outside.json")
