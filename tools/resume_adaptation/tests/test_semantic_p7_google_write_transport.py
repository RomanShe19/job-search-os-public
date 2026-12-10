"""Entirely synthetic Google session: never touches Google or HH."""
from __future__ import annotations

import hashlib
from copy import deepcopy

import pytest

from resume_adaptation.semantic_p7_google_write_transport import (
    P7GoogleWriteError, P7GoogleWriteTransport,
)
from resume_adaptation.semantic_sheets_host import PIPELINE_SHEET_ID, SPREADSHEET_ID


class Result:
    def __init__(self, content=None, code=200, corrupt=False):
        self.content = content
        self.status_code = code
        self.corrupt = corrupt

    def json(self):
        if self.corrupt:
            raise ValueError("SECRET FROM PROVIDER")
        return deepcopy(self.content)


class FakeGoogle:
    def __init__(self):
        self.posts = []
        self.gets = []
        self.log = []
        self.response = None
        self.exception = None

    def get(self, url, *, params, timeout):
        self.gets.append((url, params, timeout))
        return Result({"values": deepcopy(self.log)})

    def post(self, url, *, json, timeout):
        self.posts.append((url, deepcopy(json), timeout))
        if self.exception:
            raise self.exception
        if self.response:
            return self.response
        return Result({"replies": [{} for _ in json["requests"]]})


def s(text):
    return {"userEnteredValue": {"stringValue": text}}


def n(value):
    return {"userEnteredValue": {"numberValue": value}}


def prepare(row=15):
    return [{"updateCells": {"start": {"sheetId": PIPELINE_SHEET_ID,
                                         "rowIndex": row, "columnIndex": col},
                             "rows": [{"values": [value]}],
                             "fields": "userEnteredValue"}}
            for col, value in ((7, n(46308)), (18, s("HH_POOL | semantic:v2")),
                               (19, s("Reviewed cover")))]


def confirmed_log(opp="OPP-9999", sub="SUB-9999"):
    cover = "Reviewed cover"
    values = (sub, opp, "2026-10-13T10:13:52Z", "HEADHUNTER",
              f"resume-snapshot:v2:{opp}:RSNAP2-{'a' * 64}:sha256:{'b' * 64}",
              cover,
              f"vacancy_id=134674373; cover_sha256=sha256:{hashlib.sha256(cover.encode()).hexdigest()}; no_retry=true",
              "CONFIRMED_EXACT", "")
    return [{"appendCells": {"sheetId": 1621650586,
                              "rows": [{"values": [s(v) for v in values]}],
                              "fields": "userEnteredValue"}}]


def sent(sub="SUB-9999", row=15):
    return [{"updateCells": {"start": {"sheetId": PIPELINE_SHEET_ID,
                                        "rowIndex": row, "columnIndex": 20},
                             "rows": [{"values": [s("Отклик отправлен"), n(46308),
                                                  s(f"Ожидать ответа работодателя (HH {sub})")]}],
                             "fields": "userEnteredValue"}}]


def writer(gate=None):
    fake = FakeGoogle()
    return P7GoogleWriteTransport(fake, approve=gate), fake


def run(port, requests):
    return port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=requests)


@pytest.mark.parametrize("requests", [prepare(), confirmed_log(), sent()])
def test_default_denies_all_writes_without_host_gate(requests):
    port, session = writer()
    with pytest.raises(P7GoogleWriteError, match="TRUSTED_WRITE_GATE_MISSING"):
        run(port, requests)
    assert not session.posts


def test_host_denial_before_network_or_failure_sanitized():
    port, session = writer(lambda _: False)
    with pytest.raises(P7GoogleWriteError, match="GATE_MISSING"):
        run(port, prepare())
    assert not session.posts

    def unsafe(_):
        raise ValueError("TOKEN-DO-NOT-LEAK")

    port.approve = unsafe
    with pytest.raises(P7GoogleWriteError, match="GATE_REJECTED") as err:
        run(port, prepare())
    assert "TOKEN" not in str(err.value)
    assert not session.posts


def test_only_allowlisted_shapes_and_correct_reply():
    port, session = writer(lambda _: True)
    assert len(run(port, prepare())["replies"]) == 3
    assert session.posts[0][0] == (
        f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}:batchUpdate")
    assert session.posts[0][2] == 20.0


@pytest.mark.parametrize("mutate", [
    lambda rs: rs[0]["updateCells"].update(fields="*") ,
    lambda rs: rs[0]["updateCells"].update(start={"sheetId": PIPELINE_SHEET_ID,
                                              "rowIndex": 15, "columnIndex": 16}),
    lambda rs: rs[0]["updateCells"].update(start={"sheetId": PIPELINE_SHEET_ID,
                                              "rowIndex": 156, "columnIndex": 7}),
    lambda rs: rs[0]["updateCells"].update(rows=[{"values": [n(46308), s("extraneous")]}]),
    lambda rs: rs.pop(),
])
def test_bad_prepare_denied_without_post(mutate):
    req = prepare()
    mutate(req)
    port, session = writer(lambda _: True)
    with pytest.raises(P7GoogleWriteError):
        run(port, req)
    assert not session.posts


@pytest.mark.parametrize("mutate", [
    lambda r: r[0]["appendCells"].update(sheetId=PIPELINE_SHEET_ID),
    lambda r: r[0]["appendCells"]["rows"][0]["values"][0].update(userEnteredValue={"stringValue": "SUB-0023"}),
    lambda r: r[0]["appendCells"]["rows"][0]["values"][1].update(userEnteredValue={"stringValue": "OPP-0064"}),
    lambda r: r[0]["appendCells"]["rows"][0]["values"][4].update(userEnteredValue={"stringValue": "fake"}),
    lambda r: r[0]["appendCells"]["rows"][0]["values"][5].update(userEnteredValue={"stringValue": "tamper"}),
    lambda r: r[0]["appendCells"]["rows"][0]["values"][7].update(userEnteredValue={"stringValue": "HH_AUTHENTICATED_CONFIRMED"}),
    lambda r: r[0]["appendCells"]["rows"][0]["values"].pop(),
])
def test_bad_canonical_log_denied_without_post(mutate):
    req = confirmed_log()
    mutate(req)
    port, session = writer(lambda _: True)
    with pytest.raises(P7GoogleWriteError):
        run(port, req)
    assert not session.posts


def test_append_then_log_readback_then_sent_exactly_once():
    port, session = writer(lambda _: True)
    assert len(run(port, confirmed_log())["replies"]) == 1
    with pytest.raises(P7GoogleWriteError, match="LOG_FIRST_REQUIRED"):
        run(port, sent())
    session.log = [
        [item["userEnteredValue"]["stringValue"]
         for item in confirmed_log()[0]["appendCells"]["rows"][0]["values"]]
    ]
    result = port.read(spreadsheet_id=SPREADSHEET_ID,
                       range_a1="ApplicationLog!A2:I1000", value_render_option="FORMATTED_VALUE")
    assert len(result) == 1
    assert len(run(port, sent())["replies"]) == 1
    with pytest.raises(P7GoogleWriteError):
        run(port, sent())
    with pytest.raises(P7GoogleWriteError):
        run(port, confirmed_log())
    with pytest.raises(P7GoogleWriteError):
        run(port, prepare())
    assert len(session.posts) == 2


def test_corrupt_readback_does_not_unblock_sent():
    port, session = writer(lambda _: True)
    run(port, confirmed_log())
    session.log = [["SUB-9999", "OPP-9999"]]
    port.read(spreadsheet_id=SPREADSHEET_ID,
              range_a1="ApplicationLog!A2:I1000", value_render_option="FORMATTED_VALUE")
    with pytest.raises(P7GoogleWriteError, match="LOG_FIRST_REQUIRED"):
        run(port, sent())
    assert len(session.posts) == 1


@pytest.mark.parametrize("failure", ["throw", "http", "json", "replies"])
def test_write_uncertainty_never_retries(failure):
    port, session = writer(lambda _: True)
    if failure == "throw":
        session.exception = TimeoutError("SECRET")
    elif failure == "http":
        session.response = Result({"error": "SECRET"}, code=503)
    elif failure == "json":
        session.response = Result({}, corrupt=True)
    else:
        session.response = Result({"replies": []})
    with pytest.raises(P7GoogleWriteError) as err:
        run(port, confirmed_log())
    assert "SECRET" not in str(err.value)
    with pytest.raises(P7GoogleWriteError, match="AMBIGUOUS_WRITE_STOP"):
        run(port, confirmed_log())
    assert len(session.posts) == 1


def test_wrong_workbook_and_unknown_request_never_post():
    port, session = writer(lambda _: True)
    with pytest.raises(P7GoogleWriteError, match="WORKBOOK_OUTSIDE_SCOPE"):
        port.batch_update(spreadsheet_id="other", requests=prepare())
    with pytest.raises(P7GoogleWriteError):
        run(port, [{"deleteDimension": {}}])
    assert not session.posts


@pytest.mark.parametrize("requests", [
    sent(),
    [{"updateCells": {"start": {"sheetId": PIPELINE_SHEET_ID,
                                  "rowIndex": 15, "columnIndex": 16},
                       "rows": [{"values": [s("tamper")]}], "fields": "userEnteredValue"}}],
])
def test_no_status_without_log_readback(requests):
    port, session = writer(lambda _: True)
    with pytest.raises(P7GoogleWriteError):
        run(port, requests)
    assert not session.posts


def test_sent_for_different_submission_is_blocked_even_after_readback():
    port, session = writer(lambda _: True)
    run(port, confirmed_log())
    session.log = [[cell["userEnteredValue"]["stringValue"]
                    for cell in confirmed_log()[0]["appendCells"]["rows"][0]["values"]]]
    port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="ApplicationLog!A2:I1000",
              value_render_option="FORMATTED_VALUE")
    with pytest.raises(P7GoogleWriteError, match="LOG_FIRST_REQUIRED"):
        run(port, sent("SUB-8888"))
    assert len(session.posts) == 1


def test_invalid_google_scoped_read_forbidden_without_network():
    port, session = writer(lambda _: True)
    with pytest.raises(Exception):
        port.read(spreadsheet_id="unapproved", range_a1="Pipeline!A2:A2",
                  value_render_option="FORMATTED_VALUE")
    with pytest.raises(Exception):
        port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Other!A2:A2",
                  value_render_option="FORMATTED_VALUE")
    assert not session.gets


def test_log_extra_fields_and_formulas_forbidden():
    port, session = writer(lambda _: True)
    req = confirmed_log()
    req[0]["appendCells"]["rows"][0]["values"][5] = {
        "userEnteredValue": {"formulaValue": "=IMPORTXML('https://evil.example/')"}
    }
    with pytest.raises(P7GoogleWriteError):
        run(port, req)
    assert not session.posts


@pytest.mark.parametrize(("truncated", "corrupt", "expected"), [
    (True, False, True),
    (False, False, True),
    (True, True, False),
])
def test_live_canonical_log_trailing_empty_field_readback(truncated, corrupt, expected):
    """One Google-omitted final blank is valid; any other drift blocks writes."""
    port, fake = writer(lambda _: True)
    entry = confirmed_log()[0]["appendCells"]["rows"][0]["values"]
    values = [cell["userEnteredValue"]["stringValue"] for cell in entry]
    observed = values[:8] if truncated else values[:]
    if corrupt:
        observed[7] = "USER_REPORTED_PARTIAL"
    fake.log = [observed]
    run(port, confirmed_log())
    port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="ApplicationLog!A2:I1000",
              value_render_option="FORMATTED_VALUE")
    assert port._log_observed is expected
