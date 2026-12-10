"""#137 Google Drive host-connector boundary tests (FAKE ONLY).

Production cannot claim H/S/T/Q without real connected callbacks and readback.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from resume_adaptation.batch_execution import BatchSystemicStop, verify_staging
from resume_adaptation.semantic_sheets_host import (
    ConnectedHSTStage, PIPELINE_SHEET_ID, SPREADSHEET_ID,
)


def row(opp: str = "OPP-0042") -> dict[str, object]:
    return {
        "opportunity_id": opp,
        "company": "Employer",
        "title": "Project Manager",
        "url": "https://hh.ru/vacancy/136958019",
    }


class FakeHost:
    def __init__(self) -> None:
        self.rows: list[list[object]] = [[] for _ in range(200)]
        self.rows[134] = [""] * 39  # A135:AM135, zero-based
        for col, value in [(1, "Employer"), (2, "Project Manager"),
                           (6, "https://hh.ru/vacancy/136958019"),
                           (16, "Не готова"), (20, "К отклику"),
                           (24, "OPP-0042")]:
            self.rows[134][col] = value
        self.formula = '=IF(Y135<>"";"Готова";"Не готова")'
        self.requests: list[list[dict]] = []
        self.wrong_sheet = False

    def read(self, *, spreadsheet_id: str, range_a1: str,
             value_render_option: str) -> list[list[object]]:
        assert spreadsheet_id == SPREADSHEET_ID
        assert range_a1.startswith("Pipeline!")
        req = range_a1.split("!", 1)[1]
        if req == "Y2:Y2000":
            return [[r[24]] if len(r) > 24 and r[24] else []
                    for r in self.rows[1:]]
        if req == "Q135:Q135" and value_render_option == "FORMULA":
            return [[self.formula]]
        if req == "H135:H135" and value_render_option == "UNFORMATTED_VALUE":
            return [[self.rows[134][7]]]
        if req == "A135:AM135":
            # The live Sheets formatted-value read formats a date serial
            # as dd.mm.yyyy; preserve this provider contract during replay.
            result = list(self.rows[134])
            if isinstance(result[7], int):
                result[7] = (date(1899, 12, 30) + timedelta(days=result[7])).strftime("%d.%m.%Y")
            return [result]
        raise AssertionError(req)

    def batch_update(self, *, spreadsheet_id: str,
                     requests: list[dict]) -> dict[str, object]:
        assert spreadsheet_id == SPREADSHEET_ID
        self.requests.append(requests)
        if self.wrong_sheet:
            return {}
        for request in requests:
            c = request["updateCells"]
            assert c["start"]["sheetId"] == PIPELINE_SHEET_ID
            assert c["start"]["rowIndex"] == 134
            assert c["fields"] == "userEnteredValue"
            column = c["start"]["columnIndex"]
            assert column in {7, 18, 19}, "Writing Q or any other cell is forbidden"
            raw = c["rows"][0]["values"][0]["userEnteredValue"]
            self.rows[134][column] = next(iter(raw.values()))
        self.rows[134][16] = "Готова"
        return {"spreadsheetId": spreadsheet_id}


def test_connected_host_only_hst_atomic_write_and_true_q_formula():
    host = FakeHost()
    stage = ConnectedHSTStage(host)
    iso = date.today().isoformat()
    version = "HH_POOL | it_delivery:v1 | exact"
    cover = "Unique reviewed letter for this vacancy."
    got = stage.stage_hst(
        row(), iso, version, cover, applicationlog_contains=lambda opp: False)
    assert got.q == "Готова"
    assert got.q_formula.startswith("=IF(")
    assert got.unchanged_sent_stage
    assert len(host.requests) == 1
    assert {q["updateCells"]["start"]["columnIndex"]
            for q in host.requests[0]} == {7, 18, 19}
    assert host.rows[134][20] == "К отклику"
    verify_staging(got, "OPP-0042", iso, version, cover)


def test_connected_replay_of_same_exact_hst_is_write_free():
    host = FakeHost()
    stage = ConnectedHSTStage(host)
    day = date.today().isoformat()
    version = "HH_POOL | it_delivery:v1 | exact"
    cover = "Unique reviewed letter for this vacancy."
    first = stage.stage_hst(
        row(), day, version, cover, applicationlog_contains=lambda _: False)
    assert first.q == "Готова"
    assert len(host.requests) == 1

    again = stage.stage_hst(
        row(), day, version, cover, applicationlog_contains=lambda _: False)
    assert again.q == "Готова"
    assert again == first
    assert len(host.requests) == 1, "Replay must not repeat an H/S/T batch"


def test_partial_prior_sheets_stage_fail_closed_without_overwrite():
    host = FakeHost()
    host.rows[134][18] = "HH_POOL | wrong-id:legacy"
    host.rows[134][19] = ""
    with pytest.raises(BatchSystemicStop, match="OLD_PREPARED_PAYLOAD_HOLD"):
        ConnectedHSTStage(host).stage_hst(
            row(), date.today().isoformat(),
            "HH_POOL | it_delivery:v1 | exact",
            "Unique reviewed letter for this vacancy.",
            applicationlog_contains=lambda _: False)
    assert host.requests == []


def test_document_reference_retained_verbatim_and_replay_write_free():
    host = FakeHost()
    original = "OPP-0042@v01 | https://docs.google.com/document/d/accepted/edit | rev=accepted"
    host.rows[134][18] = original
    version = "HH_POOL | it_delivery:v1 | exact | prior=" + original
    stage = ConnectedHSTStage(host)
    first = stage.stage_hst(row(), date.today().isoformat(), version, "Cover",
                            applicationlog_contains=lambda _: False)
    assert first.s.endswith(original)
    second = stage.stage_hst(row(), date.today().isoformat(), version, "Cover",
                             applicationlog_contains=lambda _: False)
    assert second == first
    assert len(host.requests) == 1


def test_retaining_document_cannot_replace_existing_different_cover():
    host = FakeHost()
    host.rows[134][18] = "accepted_reference"
    host.rows[134][19] = "Existing accepted cover"
    with pytest.raises(BatchSystemicStop, match="OLD_PREPARED_PAYLOAD_HOLD"):
        ConnectedHSTStage(host).stage_hst(row(), date.today().isoformat(),
            "HH_POOL | v1 | prior=accepted_reference", "Different cover",
            applicationlog_contains=lambda _: False)
    assert host.requests == []


def test_missing_or_changed_identity_fails_before_any_write():
    host = FakeHost()
    host.rows[134][24] = "OPP-0049"
    with pytest.raises(BatchSystemicStop, match="NOT_UNIQUE"):
        ConnectedHSTStage(host).stage_hst(
            row(), date.today().isoformat(), "HH_POOL | v1", "A cover",
            applicationlog_contains=lambda _: False)
    assert host.requests == []


def test_historical_application_never_written():
    host = FakeHost()
    with pytest.raises(BatchSystemicStop, match="HISTORICAL_OPP"):
        ConnectedHSTStage(host).stage_hst(
            row(), date.today().isoformat(), "HH_POOL | v1", "Cover",
            applicationlog_contains=lambda _: True)
    assert host.requests == []


def test_nonempty_old_s_and_t_stop_without_overwrite():
    host = FakeHost()
    host.rows[134][18] = "OLD_ACCEPTED_RESUME"
    with pytest.raises(BatchSystemicStop, match="OLD_PREPARED_PAYLOAD_HOLD"):
        ConnectedHSTStage(host).stage_hst(
            row(), date.today().isoformat(), "HH_POOL | v1", "Cover",
            applicationlog_contains=lambda _: False)
    assert host.requests == []


def test_formula_missing_stops_before_write():
    host = FakeHost()
    host.formula = "Готова"
    with pytest.raises(BatchSystemicStop, match="Q_FORMULA_UNPROVEN"):
        ConnectedHSTStage(host).stage_hst(
            row(), date.today().isoformat(), "HH_POOL | v1", "Cover",
            applicationlog_contains=lambda _: False)
    assert host.requests == []


def test_ambiguous_write_no_false_success():
    host = FakeHost()
    host.wrong_sheet = True
    with pytest.raises(BatchSystemicStop, match="HSTQ_READBACK_OR_HISTORY_DRIFT"):
        ConnectedHSTStage(host).stage_hst(
            row(), date.today().isoformat(), "HH_POOL | v1", "Cover",
            applicationlog_contains=lambda _: False)
    assert len(host.requests) == 1
    assert host.rows[134][18] == ""
