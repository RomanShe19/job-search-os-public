from __future__ import annotations

from pathlib import Path

import pytest

from hh_retrieval.runtime import CI_ENV_KEYS


@pytest.fixture(autouse=True)
def fake_transport_tests_run_as_local(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulate local runtime only for tests that inject fake HH transports.

    Phase 3 additionally replaces its default opener with a fail-closed stub, so clearing
    CI environment variables for policy tests can never turn pytest into a live HH runner.
    """
    filename = Path(str(request.node.fspath)).name
    is_phase1 = filename.startswith("test_phase1")
    is_phase3 = filename.startswith("test_phase3")
    if not (is_phase1 or is_phase3):
        return

    for key in CI_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)

    if is_phase3:
        def deny_default_opener() -> object:
            raise AssertionError(
                "Phase 3 tests must inject a fake opener; live opener is forbidden."
            )

        monkeypatch.setattr("hh_retrieval.phase3._build_validation_opener", deny_default_opener)
