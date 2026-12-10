from __future__ import annotations

from datetime import UTC, datetime, timedelta

from jobsync_quality import avito_generation_revalidation as revalidation
from jobsync_quality.br_candidate import jcs_sha256


def test_revalidation_id_is_deterministic_per_sequence() -> None:
    first = revalidation._revalidation_id(1)
    assert first == revalidation._revalidation_id(1)
    assert first != revalidation._revalidation_id(2)
    assert first.startswith("revalidation-g1-")


def test_fresh_pass_requires_latest_unexpired_pass() -> None:
    now = datetime(2026, 9, 19, 18, 0, tzinfo=UTC)
    event = {
        "status": "PASS",
        "expires_at": (
            (now + timedelta(hours=1))
            .isoformat()
            .replace("+00:00", "Z")
        ),
    }
    assert revalidation._fresh_pass([event], now) is event
    expired = {
        "status": "PASS",
        "expires_at": now.isoformat().replace("+00:00", "Z"),
    }
    assert revalidation._fresh_pass([expired], now) is None
    failed = {**event, "status": "FAIL"}
    assert revalidation._fresh_pass([failed], now) is None


def test_baseline_accounting_distinguishes_change_and_not_observed(
    monkeypatch,
) -> None:
    old_a = {
        "stable_identity": "a",
        "material_projection_digest": "1" * 64,
    }
    old_b = {
        "stable_identity": "b",
        "material_projection_digest": "2" * 64,
    }
    baseline = {
        "stable_identity_count": 2,
        "entries": [old_a, old_b],
    }
    baseline["payload_digest"] = jcs_sha256(baseline)
    monkeypatch.setattr(
        revalidation,
        "_BASELINE_DIGEST",
        baseline["payload_digest"],
    )
    records = [
        {
            "record_id": "a",
            "material_projection_digest": "3" * 64,
        },
        {
            "record_id": "c",
            "material_projection_digest": "4" * 64,
        },
    ]
    result = revalidation._baseline_accounting(baseline, records)
    assert result == {
        "new": 1,
        "changed": 1,
        "unchanged": 0,
        "not_observed": 1,
        "previous_baseline_stable": 2,
    }
