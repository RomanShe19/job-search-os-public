import pytest

from hh_retrieval.runtime import (
    LiveNetworkDenied,
    RuntimePolicy,
    is_allowed_hh_host,
    is_ci_environment,
    require_live_hh_allowed,
)


@pytest.mark.parametrize(
    "env",
    [
        {"CI": "1"},
        {"GITHUB_ACTIONS": "true"},
        {"GITLAB_CI": "yes"},
    ],
)
def test_ci_detection_is_fail_closed(env: dict[str, str]) -> None:
    assert is_ci_environment(env)


def test_live_hh_is_blocked_without_r0_ack() -> None:
    policy = RuntimePolicy(execution_mode="local", live_hh_enabled=True)
    with pytest.raises(LiveNetworkDenied, match="Gate R0"):
        require_live_hh_allowed(policy, environ={})


def test_live_hh_is_blocked_when_disabled_even_after_ack() -> None:
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=False,
        platform_risk_acknowledged=True,
    )
    with pytest.raises(LiveNetworkDenied, match="disabled"):
        require_live_hh_allowed(policy, environ={})


def test_live_hh_is_blocked_in_ci_even_with_explicit_flags() -> None:
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )
    with pytest.raises(LiveNetworkDenied, match="CI/cloud"):
        require_live_hh_allowed(policy, environ={"GITHUB_ACTIONS": "true"})


def test_live_hh_can_only_pass_explicit_local_policy() -> None:
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )
    require_live_hh_allowed(policy, environ={})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("hh.ru", True),
        ("https://hh.ru/search/vacancy", True),
        ("spb.hh.ru", True),
        ("api.hh.ru", False),
        ("evilhh.ru", False),
        ("hh.ru.evil.example", False),
    ],
)
def test_hh_host_allowlist(value: str, expected: bool) -> None:
    assert is_allowed_hh_host(value) is expected
