from __future__ import annotations

import pytest

from resume_adaptation.hh_application_surface import (
    ApplicationCoordinator,
    HHApplicationSurfaceError,
)


def _sample(query: str) -> dict[str, object]:
    return {"query": query, "all_data_qa_tokens": [], "interactive_controls": []}


def test_unfiltered_tree_evidence_is_distinct_from_nonempty_searches() -> None:
    coordinator = ApplicationCoordinator()
    samples = [_sample(""), _sample("first"), _sample("second"), _sample("third")]
    result = coordinator._parse_category_query_results(samples)
    assert [item["query"] for item in result] == ["", "first", "second", "third"]


@pytest.mark.parametrize(
    "samples",
    [
        [_sample(""), _sample("")],
        [_sample(str(index)) for index in range(5)],
        [{**_sample(""), "raw_html": "private"}],
        [_sample("x" * 121)],
        [_sample(None)],
    ],
)
def test_taxonomy_evidence_rejects_ambiguity_overflow_and_unscoped_data(samples) -> None:
    with pytest.raises(HHApplicationSurfaceError, match="CATEGORY_PROBE_INVALID"):
        ApplicationCoordinator()._parse_category_query_results(samples)


@pytest.mark.parametrize("diagnostics", [["cookie=value"], ["<html>private</html>"], ["x" * 241], ["item_count:4"] * 41])
def test_taxonomy_diagnostics_reject_private_or_unbounded_payloads(diagnostics) -> None:
    with pytest.raises(HHApplicationSurfaceError, match="CATEGORY_PROBE_INVALID"):
        ApplicationCoordinator()._parse_category_query_results([{**_sample(""), "diagnostics": diagnostics}])


def test_taxonomy_diagnostics_accept_bounded_structural_evidence() -> None:
    sample = {**_sample(""), "diagnostics": ["tree_count:1", "scroller:DIV:tree-selector-container:188:1560:auto"]}
    result = ApplicationCoordinator()._parse_category_query_results([sample])
    assert result[0]["diagnostics"] == sample["diagnostics"]
