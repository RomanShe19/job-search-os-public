from __future__ import annotations

import pytest

import hh_retrieval.operator_service as service
from hh_retrieval.operator_models import ReasonCode


@pytest.mark.parametrize(
    "field",
    [
        "cookie",
        "cookies",
        "authorization",
        "auth_headers",
        "headers",
        "raw_html",
        "authenticated_html",
        "session_secret",
        "ssr",
    ],
)
def test_nested_runtime_or_auth_fields_are_rejected(field: str) -> None:
    value = {"candidate": {"metadata": {field: "redacted-test-value"}}}

    with pytest.raises(service.OperatorServiceError) as exc_info:
        service._assert_safe_candidate_keys(value)

    assert exc_info.value.reason_code is ReasonCode.ARTIFACT_INTEGRITY_FAILED
