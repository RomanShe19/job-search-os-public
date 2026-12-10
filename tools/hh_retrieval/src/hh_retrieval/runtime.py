from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse


CI_ENV_KEYS = (
    "CI",
    "GITHUB_ACTIONS",
    "GITLAB_CI",
    "BUILDKITE",
    "CIRCLECI",
    "JENKINS_URL",
    "TF_BUILD",
)
_GITHUB_ACTIONS_KEY = "GITHUB_ACTIONS"
_RUNNER_ENVIRONMENT_KEY = "RUNNER_ENVIRONMENT"
_SELF_HOSTED_RUNNER_ENVIRONMENT = "self-hosted"


class LiveNetworkDenied(RuntimeError):
    """Raised when live HH network access is not allowed by local safety policy."""


@dataclass(frozen=True, slots=True)
class RuntimePolicy:
    execution_mode: str = "local"
    live_hh_enabled: bool = False
    platform_risk_acknowledged: bool = False
    self_hosted_actions_allowed: bool = False


def is_ci_environment(environ: dict[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return any(_is_truthy(env.get(key)) for key in CI_ENV_KEYS if key in env)


def is_allowed_hh_host(url_or_host: str) -> bool:
    candidate = url_or_host.strip().lower()
    if "://" in candidate:
        candidate = (urlparse(candidate).hostname or "").lower()
    else:
        candidate = candidate.split(":", 1)[0]

    if candidate == "api.hh.ru":
        return False
    return candidate == "hh.ru" or candidate.endswith(".hh.ru")


def require_live_hh_allowed(
    policy: RuntimePolicy,
    *,
    environ: dict[str, str] | None = None,
) -> None:
    env = os.environ if environ is None else environ

    if policy.execution_mode == "self_hosted_actions":
        if not policy.self_hosted_actions_allowed:
            raise LiveNetworkDenied("Self-hosted Actions live HH access was not explicitly enabled.")
        if not _is_truthy(env.get(_GITHUB_ACTIONS_KEY)):
            raise LiveNetworkDenied("Self-hosted Actions mode requires the GitHub Actions runtime.")
        runner_environment = env.get(_RUNNER_ENVIRONMENT_KEY, "").strip().lower()
        if runner_environment != _SELF_HOSTED_RUNNER_ENVIRONMENT:
            raise LiveNetworkDenied("Self-hosted Actions mode requires GitHub's self-hosted runner environment.")
    else:
        if is_ci_environment(env):
            raise LiveNetworkDenied("Live HH access is forbidden in CI/cloud execution.")
        if policy.execution_mode != "local":
            raise LiveNetworkDenied("Live HH access is allowed only in user-local execution mode.")

    if not policy.platform_risk_acknowledged:
        raise LiveNetworkDenied("Gate R0 is not acknowledged; live HH access is blocked.")
    if not policy.live_hh_enabled:
        raise LiveNetworkDenied("Live HH access is disabled by default.")


def _is_truthy(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() not in {"", "0", "false", "no", "off"}
