from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobsync_quality.avito_source_closeout import (
    AvitoSourceCloseoutError,
    build_closeout,
    validate_anchor,
)
from jobsync_quality.avito_target_accept_readiness import _load_json
from jobsync_quality.br_candidate import jcs_sha256


def _target_event() -> dict:
    return {
        "accepted_at": "2026-09-18T13:50:12.661310Z",
        "seed_validation_expires_at_or_NONE": "2026-09-19T11:45:08.191549Z",
        "seed_max_successful_sweeps_or_NONE": 1,
    }


def _consumer_event() -> dict:
    return {"applied_at": "2026-09-18T20:56:17.832021Z"}


def _consumer_receipt() -> dict:
    return {
        "received_observation_count": 133,
        "passed_to_normalization_count": 133,
    }


def test_historical_closeout_anchor_fails_closed_after_execution_decision_drift() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    anchor = _load_json(
        repo_root
        / "tools/jobsync_quality/fixtures/avito_source_closeout_anchor_v1.json"
    )
    with pytest.raises(
        AvitoSourceCloseoutError,
        match=(
            r"repo binding drifted for research/process/"
            r"JOBSYNC_ACCELERATED_EXECUTION_DECISION_2026-09-19\.md"
        ),
    ):
        validate_anchor(repo_root, anchor)


def test_closeout_reports_stale_revalidation_after_seed_expiry() -> None:
    result = build_closeout(
        _target_event(),
        _consumer_event(),
        _consumer_receipt(),
        datetime(2026, 9, 19, 12, 0, tzinfo=UTC),
    )
    assert result["state"] == "PASS_AVITO_SOURCE_CLOSEOUT"
    assert result["historical_production_chain_status"] == "PASS_AS_OF_CONSUME"
    assert result["current_effective_trust_status"] == "STALE_REVALIDATION"
    assert result["manual_fallback_required"] is True
    assert result["br13_automated_coverage_status"] == (
        "PENDING_CURRENT_TRUST_AND_ACTIVE_BATCH"
    )
    assert result["source_sweep_log_mutation_count"] == 0
    digest = result["payload_digest"]
    preimage = {key: value for key, value in result.items() if key != "payload_digest"}
    assert digest == jcs_sha256(preimage)


def test_closeout_reports_coverage_eligible_while_trust_is_current() -> None:
    result = build_closeout(
        _target_event(),
        _consumer_event(),
        _consumer_receipt(),
        datetime(2026, 9, 19, 10, 0, tzinfo=UTC),
    )
    assert result["current_effective_trust_status"] == "TRUSTED_FOR_COVERAGE"
    assert result["manual_fallback_required"] is False
    assert result["br13_automated_coverage_status"] == (
        "ELIGIBLE_PENDING_ACTIVE_BATCH"
    )


def test_closeout_never_grants_application_or_sweep_log_mutation() -> None:
    result = build_closeout(
        _target_event(),
        _consumer_event(),
        _consumer_receipt(),
        datetime(2026, 9, 19, 12, 0, tzinfo=UTC),
    )
    assert result["source_sweep_log_mutation_count"] == 0
    assert result["pipeline_mutation_count"] == 0
    assert result["application_log_mutation_count"] == 0
    assert result["employer_site_write_count"] == 0
    assert result["external_write_count"] == 0
