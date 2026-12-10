from hh_retrieval.contracts import FailureKind
from hh_retrieval.synthetic import scenario_catalog


def test_synthetic_catalog_covers_phase0_and_phase6_failure_classes() -> None:
    catalog = scenario_catalog()

    assert {
        "challenge",
        "session_expired",
        "rate_limited",
        "valid_empty",
        "parser_drift",
        "dropped_page",
        "duplicate_page",
        "reordered_page",
        "moving_dataset",
        "inserted_mid_run",
        "deleted_mid_run",
        "stale_boundary",
    }.issubset(catalog)


def test_valid_empty_is_not_encoded_as_failure() -> None:
    scenario = scenario_catalog()["valid_empty"]
    assert scenario.valid_empty is True
    assert scenario.expected_failure is None


def test_challenge_parse_drift_and_session_expiry_are_distinct_failures() -> None:
    catalog = scenario_catalog()
    assert catalog["challenge"].expected_failure is FailureKind.SESSION_CHALLENGED
    assert catalog["parser_drift"].expected_failure is FailureKind.PARSE_DRIFT
    assert catalog["session_expired"].expected_failure is FailureKind.SESSION_EXPIRED


def test_moving_and_boundary_drift_scenarios_are_fail_closed() -> None:
    catalog = scenario_catalog()
    for name in (
        "moving_dataset",
        "inserted_mid_run",
        "deleted_mid_run",
        "stale_boundary",
        "duplicate_page",
        "reordered_page",
    ):
        assert catalog[name].expected_failure is FailureKind.CONVERGENCE_FAILED
