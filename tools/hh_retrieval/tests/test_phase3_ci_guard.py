from __future__ import annotations

import pytest

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.phase3 import TransportAClient
from hh_retrieval.runtime import RuntimePolicy


def test_phase3_test_harness_forbids_default_live_opener() -> None:
    material = parse_session_input("Cookie: hhtoken=fake-test-token")
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )

    with pytest.raises(AssertionError, match="fake opener"):
        TransportAClient(material, policy=policy)
