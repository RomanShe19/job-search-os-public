from __future__ import annotations

import pytest

from resume_adaptation.current_native_mapping_enrichment import (
    _MAX_HTML_DEPTH,
    _MAX_JSON_DEPTH,
    CurrentNativeMappingEnrichmentError,
    _json_schema_entries,
    _rich_structure,
)


def _nested_html(depth: int) -> str:
    opening = "".join('<div data-qa="resume-container">' for _ in range(depth))
    closing = "</div>" * depth
    return opening + closing


def test_html_depth_budget_allows_realistic_deep_dom_beyond_old_limit() -> None:
    depth = 64
    assert depth > 32
    assert depth < _MAX_HTML_DEPTH

    result = _rich_structure(_nested_html(depth), resume_ids=("aaaaaaaa",))

    assert result["structure_sha256"].startswith("sha256:")


def test_html_depth_budget_remains_bounded() -> None:
    with pytest.raises(CurrentNativeMappingEnrichmentError, match="M25_HTML_DEPTH_BUDGET_EXCEEDED"):
        _rich_structure(_nested_html(_MAX_HTML_DEPTH + 1), resume_ids=("aaaaaaaa",))


def test_json_depth_budget_stays_strict_and_independent() -> None:
    value: object = "leaf"
    for index in range(_MAX_JSON_DEPTH + 1):
        value = {f"level_{index}": value}

    with pytest.raises(CurrentNativeMappingEnrichmentError, match="M25_JSON_DEPTH_BUDGET_EXCEEDED"):
        _json_schema_entries(value, resume_ids=("aaaaaaaa",))
