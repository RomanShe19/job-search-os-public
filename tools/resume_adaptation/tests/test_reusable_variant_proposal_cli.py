from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from resume_adaptation.reusable_variant_proposal_cli import (
    ReusableVariantProposalCliError,
    _assert_expected_sha256,
    _assert_runtime_output,
)


def test_expected_source_hash_is_mandatory(tmp_path: Path) -> None:
    report = tmp_path / "source.json"
    report.write_text("{}\n", encoding="utf-8")

    with pytest.raises(
        ReusableVariantProposalCliError,
        match="M12_EXPECTED_SHA256_REQUIRED:M11_REPORT",
    ):
        _assert_expected_sha256(report, None, "M11_REPORT")


def test_expected_source_hash_must_match_exact_bytes(tmp_path: Path) -> None:
    report = tmp_path / "source.json"
    report.write_text("{}\n", encoding="utf-8")
    actual = hashlib.sha256(report.read_bytes()).hexdigest()

    assert _assert_expected_sha256(report, actual, "M1_REPORT") == actual
    with pytest.raises(
        ReusableVariantProposalCliError,
        match="M12_SHA256_MISMATCH:M1_REPORT",
    ):
        _assert_expected_sha256(report, "0" * 64, "M1_REPORT")


def test_safe_output_cannot_escape_package_runtime(tmp_path: Path) -> None:
    with pytest.raises(
        ReusableVariantProposalCliError,
        match="M12_OUTPUT_OUTSIDE_PACKAGE_RUNTIME",
    ):
        _assert_runtime_output(tmp_path / "outside.json")
