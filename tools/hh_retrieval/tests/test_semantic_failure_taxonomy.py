from __future__ import annotations

import pytest

from hh_retrieval.qualification_semantic import (
    GENERIC_SEMANTIC_FAILURE_CODE,
    SemanticAdapterError,
    parse_semantic_failure_marker,
    safe_semantic_failure_code,
    semantic_failure_marker,
)


@pytest.mark.parametrize(
    ("message", "code"),
    [
        (
            "Semantic response contains duplicate vacancy identities.",
            "SEMANTIC_RESPONSE_IDENTITY_DUPLICATE",
        ),
        (
            "Semantic response identity set is incomplete.",
            "SEMANTIC_RESPONSE_IDENTITY_INCOMPLETE",
        ),
        (
            "Semantic response contains an unexpected vacancy identity.",
            "SEMANTIC_RESPONSE_IDENTITY_UNEXPECTED",
        ),
        (
            "Semantic response evidence_fields contains duplicates.",
            "SEMANTIC_RESPONSE_EVIDENCE_FIELDS_DUPLICATE",
        ),
        (
            "Semantic response reason is empty or unsafe.",
            "SEMANTIC_RESPONSE_REASON_INVALID",
        ),
        ("Duplicate JSON key.", "SEMANTIC_DUPLICATE_JSON_KEY"),
    ],
)
def test_reviewed_semantic_validation_failures_get_safe_durable_codes(
    message: str,
    code: str,
) -> None:
    error = SemanticAdapterError(message)
    assert safe_semantic_failure_code(error) == code
    marker = semantic_failure_marker(code).encode("ascii")
    assert parse_semantic_failure_marker(marker) == code


def test_unreviewed_semantic_failure_remains_generic() -> None:
    assert safe_semantic_failure_code("arbitrary model prose") == GENERIC_SEMANTIC_FAILURE_CODE
