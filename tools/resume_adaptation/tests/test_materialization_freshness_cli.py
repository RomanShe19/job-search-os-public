from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from resume_adaptation import materialization_freshness_cli as freshness_cli
from resume_adaptation.errors import HHVerificationAdapterError
from resume_adaptation.hh_verification_adapter import HHVerificationContract
from resume_adaptation.materialization_freshness_cli import (
    MaterializationFreshnessCliError,
    _assert_expected_sha256,
    _assert_runtime_output,
    _load_current_evidence,
    _parse_as_of,
)


def _contract() -> HHVerificationContract:
    return HHVerificationContract(
        qualification_adapter_ref="q-adapter",
        qualification_model_ref="q-model",
        qualification_contract_digest="sha256:" + "1" * 64,
        verification_adapter_ref="v-adapter",
        verification_model_ref="v-model",
        verification_contract_digest="sha256:" + "2" * 64,
        final_verifier_adapter_ref="f-adapter",
        final_verifier_contract_digest="sha256:" + "3" * 64,
        exact_reuse_ttl_hours=24,
    )


def test_expected_source_hash_is_mandatory(tmp_path: Path) -> None:
    report = tmp_path / "source.json"
    report.write_text("{}\n", encoding="utf-8")

    with pytest.raises(
        MaterializationFreshnessCliError,
        match="M13_EXPECTED_SHA256_REQUIRED:M11_REPORT",
    ):
        _assert_expected_sha256(report, None, "M11_REPORT")


def test_expected_source_hash_must_match_exact_bytes(tmp_path: Path) -> None:
    report = tmp_path / "source.json"
    report.write_text("{}\n", encoding="utf-8")
    actual = hashlib.sha256(report.read_bytes()).hexdigest()

    assert _assert_expected_sha256(report, actual, "M1_REPORT") == actual
    with pytest.raises(
        MaterializationFreshnessCliError,
        match="M13_SHA256_MISMATCH:M1_REPORT",
    ):
        _assert_expected_sha256(report, "0" * 64, "M1_REPORT")


def test_as_of_requires_explicit_timezone_when_supplied() -> None:
    with pytest.raises(
        MaterializationFreshnessCliError,
        match="M13_AS_OF_OFFSET_REQUIRED",
    ):
        _parse_as_of("2026-09-14T10:00:00")

    parsed, normalized = _parse_as_of("2026-09-14T13:00:00+03:00")
    assert parsed.isoformat() == "2026-09-14T10:00:00+00:00"
    assert normalized == "2026-09-14T10:00:00+00:00"


def test_safe_output_cannot_escape_package_runtime(tmp_path: Path) -> None:
    with pytest.raises(
        MaterializationFreshnessCliError,
        match="M13_OUTPUT_OUTSIDE_PACKAGE_RUNTIME",
    ):
        _assert_runtime_output(tmp_path / "outside.json")


def test_missing_current_contract_run_becomes_empty_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(*args: object, **kwargs: object) -> tuple[()]:
        raise HHVerificationAdapterError("HH_CURRENT_CONTRACT_VERIFICATION_RUN_NOT_FOUND")

    monkeypatch.setattr(freshness_cli, "load_hh_verification_evidence", missing)

    assert _load_current_evidence(
        tmp_path,
        contract=_contract(),
        now=datetime(2026, 9, 14, 11, 0, tzinfo=UTC),
    ) == ()


def test_nonabsence_verification_error_remains_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: object, **kwargs: object) -> tuple[()]:
        raise HHVerificationAdapterError("HH_VERIFICATION_RESULTS_DIGEST_MISMATCH:verify-x")

    monkeypatch.setattr(freshness_cli, "load_hh_verification_evidence", broken)

    with pytest.raises(
        HHVerificationAdapterError,
        match="HH_VERIFICATION_RESULTS_DIGEST_MISMATCH:verify-x",
    ):
        _load_current_evidence(
            tmp_path,
            contract=_contract(),
            now=datetime(2026, 9, 14, 11, 0, tzinfo=UTC),
        )
