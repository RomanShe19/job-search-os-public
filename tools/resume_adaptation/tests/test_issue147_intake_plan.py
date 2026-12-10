from __future__ import annotations

from copy import deepcopy

import pytest

from resume_adaptation.issue147_intake_plan import (
    IntakePlanError,
    IntakeProposal,
    build_intake_plan,
)
from resume_adaptation.semantic_sheets_host import PIPELINE_SHEET_ID


PROPOSAL = IntakeProposal(
    batch_id="BATCH-147-01",
    opportunity_id="OPP-0099",
    company="Example LLC",
    title="Engineer",
    exact_hh_url="https://hh.ru/vacancy/123456789",
    vacancy_id="123456789",
    checked_date="2026-10-16",
    geography="Москва",
    wfr_status="Подтверждено",
    fit="STRETCH",
    priority="P2",
    track="Engineering",
    adaptation="Лёгкая",
    next_action="Review sourced evidence",
    notes="Recorded source and review bindings supplied by caller",
    discovery_date="2026-10-15",
    source_scope="SOURCE_SPECIFIC/HH",
    source_sha256="sha256:" + "a" * 64,
    review_binding="review-binding-1",
    review_url="https://example.test/review/1",
)


def _values(request: dict[str, object]) -> dict[str, object]:
    body = request["updateCells"]
    return body["rows"][0]["values"][0]["userEnteredValue"]


def test_builds_deterministic_sparse_cells_for_exact_identity() -> None:
    plan = build_intake_plan(PROPOSAL, 7)
    assert plan == build_intake_plan(PROPOSAL, 7)
    assert len(plan) == 25
    by_column = {r["updateCells"]["range"]["startColumnIndex"]: _values(r)
                 for r in plan}
    assert by_column[0] == {"stringValue": "BATCH-147-01"}
    assert by_column[14] == {"stringValue": "С натяжкой"}
    assert by_column[20] == {"stringValue": "К отклику"}
    assert by_column[24] == {"stringValue": "OPP-0099"}
    assert PROPOSAL.opportunity_id[4:] != PROPOSAL.vacancy_id  # old coupling rejects this valid case
    assert by_column[38] == {"boolValue": False}
    assert by_column[39] == {"stringValue": "https://example.test/review/1"}
    assert all(r["updateCells"]["range"]["sheetId"] == PIPELINE_SHEET_ID for r in plan)
    assert all(r["updateCells"]["fields"] == "userEnteredValue" for r in plan)
    assert all(r["updateCells"]["range"]["endColumnIndex"] -
               r["updateCells"]["range"]["startColumnIndex"] == 1 for r in plan)
    assert all(r["updateCells"]["range"]["startRowIndex"] == 6 for r in plan)


def test_omits_every_protected_column_and_never_emits_none() -> None:
    plan = build_intake_plan(PROPOSAL, 2)
    columns = {r["updateCells"]["range"]["startColumnIndex"] for r in plan}
    assert columns.isdisjoint({16, 18, 19, 21, 26, 27, 28, *range(30, 38)})
    assert all(value is not None for r in plan
               for value in (r["updateCells"]["rows"][0]["values"][0]["userEnteredValue"].values()))


def test_apply_and_boolean_and_blank_review_url() -> None:
    proposal = IntakeProposal(**{
        **{field: getattr(PROPOSAL, field) for field in PROPOSAL.__dataclass_fields__},
        "fit": "APPLY", "review_url": "",
    })
    plan = build_intake_plan(proposal, 2)
    by_column = {r["updateCells"]["range"]["startColumnIndex"]: _values(r) for r in plan}
    assert by_column[14] == {"stringValue": "Откликаться"}
    assert by_column[38] == {"boolValue": False}
    assert by_column[39] == {"stringValue": ""}
    assert "boolValue" not in by_column[39]


@pytest.mark.parametrize("changes", [
    {"opportunity_id": "OPP-123"},
    {"opportunity_id": "INVALID-01235"},
    {"exact_hh_url": "https://hh.ru/vacancy/987654321"},
    {"exact_hh_url": "https://hh.ru.evil.test/vacancy/123456789"},
    {"exact_hh_url": "https://user@hh.ru/vacancy/123456789"},
    {"exact_hh_url": "https://hh.ru:443/vacancy/01234"},
    {"exact_hh_url": "https://hh.ru/vacancy/123456789#fragment"},
    {"exact_hh_url": "https://hh.ru/vacancy/123456789/malicious"},
    {"checked_date": "2026-02-30"},
    {"discovery_date": "not-a-date"},
    {"fit": "HOLD"},
    {"priority": "P3"},
    {"wfr_status": "unknown"},
    {"critical_unknown": True},
    {"source_sha256": "not-a-hash"},
])
def test_rejects_invalid_identity_date_url_and_enums(changes: dict[str, object]) -> None:
    proposal = deepcopy(PROPOSAL)
    proposal = IntakeProposal(**{
        **{field: getattr(proposal, field) for field in proposal.__dataclass_fields__},
        **changes,
    })
    with pytest.raises(IntakePlanError):
        build_intake_plan(proposal, 2)


def test_rejects_invalid_target_row() -> None:
    with pytest.raises(IntakePlanError):
        build_intake_plan(PROPOSAL, 1)
