from __future__ import annotations

from datetime import UTC, datetime, timedelta

from jobsync_quality import sber_generation_revalidation as revalidation


def test_revalidation_id_is_deterministic_per_sequence() -> None:
    target_event_id = "target-accept-g1-test"
    first = revalidation._revalidation_id(1, target_event_id)
    assert first == revalidation._revalidation_id(1, target_event_id)
    assert first != revalidation._revalidation_id(2, target_event_id)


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


def test_baseline_accounting_is_conservative() -> None:
    baseline = {
        "stable_identity_count": 2,
        "records": [
            {
                "exact_url": (
                    "https://developers.sber.ru/kak-v-sbere/vacancies/a"
                ),
                "material_projection_digest": "1" * 64,
            },
            {
                "exact_url": (
                    "https://developers.sber.ru/kak-v-sbere/vacancies/b"
                ),
                "material_projection_digest": "2" * 64,
            },
        ],
    }
    records = [
        {
            "exact_url": (
                "https://developers.sber.ru/kak-v-sbere/vacancies/a"
            ),
            "material_projection_digest": "3" * 64,
        },
        {
            "exact_url": (
                "https://developers.sber.ru/kak-v-sbere/vacancies/c"
            ),
            "material_projection_digest": "4" * 64,
        },
    ]
    assert revalidation._baseline_accounting(baseline, records) == {
        "new": 1,
        "changed": 1,
        "unchanged": 0,
        "not_observed": 1,
        "previous_baseline_stable": 2,
    }
