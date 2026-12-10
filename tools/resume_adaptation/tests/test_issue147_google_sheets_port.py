from __future__ import annotations

from copy import deepcopy
from urllib.parse import quote

import pytest

from resume_adaptation.issue147_google_sheets_port import (
    GoogleSheetsPortError, Issue147GoogleSheetsPort,
)
from resume_adaptation.semantic_sheets_host import PIPELINE_SHEET_ID, SPREADSHEET_ID


class Response:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self.payload = {"replies": [{}]} if payload is None else payload

    def json(self):
        return deepcopy(self.payload)


class FakeSession:
    def __init__(self):
        self.gets = []
        self.posts = []
        self.get_response = Response(payload={"values": [["synthetic"]]})
        self.post_response = Response()
        self.raise_get = False
        self.raise_post = False

    def get(self, url, *, params, timeout):
        self.gets.append((url, params, timeout))
        if self.raise_get:
            raise TimeoutError("synthetic timeout")
        return self.get_response

    def post(self, url, *, json, timeout):
        self.posts.append((url, deepcopy(json), timeout))
        if self.raise_post:
            raise TimeoutError("synthetic timeout")
        return self.post_response


def update(col=0, value=None, row=1, sheet=PIPELINE_SHEET_ID):
    if value is None:
        value = {"stringValue": "Synthetic"}
    return {"updateCells": {
        "range": {"sheetId": sheet, "startRowIndex": row, "endRowIndex": row + 1,
                  "startColumnIndex": col, "endColumnIndex": col + 1},
        "rows": [{"values": [{"userEnteredValue": value}]}],
        "fields": "userEnteredValue",
    }}


def test_bounded_get_encodes_range_and_post_sparse_payload():
    session = FakeSession()
    port = Issue147GoogleSheetsPort(session)
    result = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!A2:AN1000",
                       value_render_option="UNFORMATTED_VALUE")
    assert result == [["synthetic"]]
    assert session.gets[0][0] == f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}/values/{quote('Pipeline!A2:AN1000', safe='')}"
    assert session.gets[0][2] == 15.0
    request = update(38, {"boolValue": False})
    assert port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=[request]) == {"replies": [{}]}
    assert session.posts[0][0] == f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}:batchUpdate"
    assert session.posts[0][2] == 20.0
    assert session.posts[0][1] == {"requests": [request]}


@pytest.mark.parametrize("kwargs", [
    {"spreadsheet_id": "wrong", "range_a1": "Pipeline!A1:A1", "value_render_option": "FORMULA"},
    {"spreadsheet_id": SPREADSHEET_ID, "range_a1": "Pipeline!A1:AO1", "value_render_option": "FORMULA"},
    {"spreadsheet_id": SPREADSHEET_ID, "range_a1": "Pipeline!A1:A1001", "value_render_option": "FORMULA"},
    {"spreadsheet_id": SPREADSHEET_ID, "range_a1": "Drive!A1:A1", "value_render_option": "FORMULA"},
])
def test_invalid_reads_are_rejected_before_network(kwargs):
    session = FakeSession()
    with pytest.raises(GoogleSheetsPortError):
        Issue147GoogleSheetsPort(session).read(**kwargs)
    assert session.gets == []


@pytest.mark.parametrize("range_a1", ["SmokeTest v2.1!A1:P1000", "SmokeTest v2.1!A40:P48", "SmokeTest v2.1!A40:Q49"])
def test_smoke_reads_are_restricted_to_accepted_range(range_a1):
    session = FakeSession()
    with pytest.raises(GoogleSheetsPortError):
        Issue147GoogleSheetsPort(session).read(spreadsheet_id=SPREADSHEET_ID,
                                               range_a1=range_a1,
                                               value_render_option="UNFORMATTED_VALUE")
    assert not session.gets


def test_preflight_uses_full_pipeline_and_exact_smoke_ranges_without_writes():
    from resume_adaptation.issue147_google_sheets_port import preflight
    from resume_adaptation.issue147_intake_executor import APPLICATION_LOG_HEADERS, PIPELINE_HEADERS

    class PreflightPort:
        def __init__(self):
            self.ranges = []
            self.posts = 0

        def read(self, *, spreadsheet_id, range_a1, value_render_option):
            self.ranges.append(range_a1)
            if range_a1 == "Pipeline!A1:AN1":
                return [list(PIPELINE_HEADERS)]
            if range_a1 == "ApplicationLog!A1:I1":
                return [list(APPLICATION_LOG_HEADERS)]
            if range_a1 == "SmokeTest v2.1!A40:P49":
                return [["PASS"]]
            return []

        def batch_update(self, **kwargs):
            self.posts += 1
            raise AssertionError("preflight must not write")

    port = PreflightPort()
    preflight(port)
    assert port.ranges == ["Pipeline!A1:AN1", "ApplicationLog!A1:I1",
                           "Pipeline!A2:AN1000", "ApplicationLog!A1:I1000",
                           "SmokeTest v2.1!A40:P49"]
    assert port.posts == 0


@pytest.mark.parametrize("pipeline,expected", [
    ([], "PIPELINE_HEADERS_INVALID"),
    ([["bad"]], "PIPELINE_HEADERS_INVALID"),
    (None, "APPLICATION_LOG_HEADERS_INVALID"),
])
def test_preflight_malformed_headers_raise_sanitized_errors(pipeline, expected):
    from resume_adaptation.issue147_google_sheets_port import preflight
    from resume_adaptation.issue147_intake_executor import APPLICATION_LOG_HEADERS, PIPELINE_HEADERS

    class HeaderPort:
        def read(self, *, spreadsheet_id, range_a1, value_render_option):
            if range_a1 == "Pipeline!A1:AN1":
                return pipeline if pipeline is not None else [list(PIPELINE_HEADERS)]
            if range_a1 == "ApplicationLog!A1:I1":
                return [] if pipeline is None else [list(APPLICATION_LOG_HEADERS)]
            raise AssertionError("preflight continued after invalid header")

    with pytest.raises(GoogleSheetsPortError, match=expected):
        preflight(HeaderPort())


@pytest.mark.parametrize("payload", [
    update(sheet=999), update(col=16), update(col=18), update(col=19),
    update(col=26), update(col=30),
    update(col=0, row=1000),
    {"updateCells": {"range": {"sheetId": PIPELINE_SHEET_ID, "startRowIndex": 1,
       "endRowIndex": 2, "startColumnIndex": 0, "endColumnIndex": 2},
       "rows": [{"values": [{"userEnteredValue": {"stringValue": "x"},
                              "userEnteredValue2": "bad"}]}], "fields": "userEnteredValue"}},
    update(value={"formulaValue": "=1+1"}), update(value={"boolValue": "false"}),
])
def test_invalid_writes_are_rejected_before_network(payload):
    session = FakeSession()
    with pytest.raises(GoogleSheetsPortError):
        Issue147GoogleSheetsPort(session).batch_update(spreadsheet_id=SPREADSHEET_ID, requests=[payload])
    assert session.posts == []


def test_wrong_workbook_and_applicationlog_write_rejected():
    session = FakeSession()
    port = Issue147GoogleSheetsPort(session)
    with pytest.raises(GoogleSheetsPortError):
        port.batch_update(spreadsheet_id="wrong", requests=[update()])
    request = update(sheet=1621650586)
    with pytest.raises(GoogleSheetsPortError):
        port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=[request])
    assert session.posts == []


def test_planner_owned_columns_accept_sparse_payload():
    session = FakeSession()
    session.post_response = Response(payload={"replies": [{}, {}, {}]})
    requests = [update(col=20), update(col=29), update(col=38, value={"boolValue": False})]
    assert Issue147GoogleSheetsPort(session).batch_update(spreadsheet_id=SPREADSHEET_ID, requests=requests) == {"replies": [{}, {}, {}]}


def test_port_executor_planner_positive_integration():
    from resume_adaptation.issue147_intake_executor import (
        ApprovedIntake, Issue147IntakeExecutor, PIPELINE_HEADERS, APPLICATION_LOG_HEADERS,
    )
    from resume_adaptation.issue147_intake_plan import IntakeProposal

    class Session:
        def __init__(self):
            self.grid = [[""] * 40 for _ in range(999)]
            self.grid[0] = list(PIPELINE_HEADERS)
            for row_num, row in enumerate(self.grid[1:], 2):
                row[16] = f'=IF(Y{row_num}="","","Готова")'
            self.grid[1][16] = '=IF(Y2="","","Готова")'
            self.log = [list(APPLICATION_LOG_HEADERS)]
            self.smoke = [[""] * 16 for _ in range(39)] + [["PASS"] + [""] * 15 for _ in range(10)]
            self.posts = 0

        def get(self, url, *, params, timeout):
            from urllib.parse import unquote
            range_a1 = unquote(url.rsplit("/values/", 1)[1])
            tab, address = range_a1.split("!")
            import re
            match = re.fullmatch(r"([A-Z]+)([0-9]+):([A-Z]+)([0-9]+)", address)
            if not match:
                raise AssertionError(range_a1)
            def index(col):
                number = 0
                for char in col:
                    number = number * 26 + ord(char) - 64
                return number - 1
            c1, r1, c2, r2 = match.groups()
            rows = self.grid if tab == "Pipeline" else self.log if tab == "ApplicationLog" else self.smoke
            result = [list(row[index(c1):index(c2) + 1]) for row in rows[int(r1)-1:int(r2)]]
            if params["valueRenderOption"] == "UNFORMATTED_VALUE":
                result = [["" if isinstance(x, str) and x.startswith("=") else x for x in row] for row in result]
            return Response(payload={"values": result})

        def post(self, url, *, json, timeout):
            self.posts += 1
            for request in json["requests"]:
                u = request["updateCells"]
                row = u["range"]["startRowIndex"]
                col = u["range"]["startColumnIndex"]
                self.grid[row][col] = u["rows"][0]["values"][0]["userEnteredValue"].get("boolValue", u["rows"][0]["values"][0]["userEnteredValue"].get("stringValue"))
            return Response(payload={"replies": [{} for _ in json["requests"]]})

    proposal = IntakeProposal(
        batch_id="BATCH-147-01", opportunity_id="OPP-0099", company="Synthetic LLC",
        title="Synthetic Engineer", exact_hh_url="https://hh.ru/vacancy/123456789",
        vacancy_id="123456789", checked_date="2026-10-16", geography="Москва",
        wfr_status="Подтверждено", fit="STRETCH", priority="P2", track="Engineering",
        adaptation="Лёгкая", next_action="Review sourced evidence", notes="Synthetic evidence",
        discovery_date="2026-10-15", source_scope="SOURCE_SPECIFIC/HH",
        source_sha256="sha256:" + "a" * 64, review_binding="synthetic-reviewed-source",
    )
    evidence = {"approved": True, "decision": "STRETCH", "vacancy_id": proposal.vacancy_id,
                "source_sha256": proposal.source_sha256, "fit": "STRETCH",
                "wfr_status": proposal.wfr_status, "critical_unknown": False}
    session = Session()
    executor = Issue147IntakeExecutor(Issue147GoogleSheetsPort(session), accepted_single_writer=True, max_row=2)
    receipt = executor.execute([ApprovedIntake(proposal, evidence)])
    assert receipt.state == "VERIFIED_WRITE"
    assert session.posts == 1
    assert session.grid[1][38] is False
    assert session.grid[1][39] == ""
    assert session.grid[1][20] == "К отклику"
    assert session.grid[1][29] == "2026-10-15"


@pytest.mark.parametrize("requests", [[update(col=0), update(col=0)], [update(row=1), update(col=1, row=2)], [update(col=0, value={"stringValue": "=1+1"})]])
def test_malformed_batches_rejected_before_http(requests):
    session = FakeSession()
    with pytest.raises(GoogleSheetsPortError):
        Issue147GoogleSheetsPort(session).batch_update(spreadsheet_id=SPREADSHEET_ID, requests=requests)
    assert session.posts == []


@pytest.mark.parametrize("kind", ["read_http", "read_timeout", "read_json", "write_http", "write_timeout", "write_json"])
def test_transport_failures_fail_closed_and_never_retry(kind):
    session = FakeSession()
    port = Issue147GoogleSheetsPort(session)
    if kind == "read_http":
        session.get_response = Response(503)
    elif kind == "read_timeout":
        session.raise_get = True
    elif kind == "read_json":
        session.get_response = Response(payload={"values": "not rows"})
    elif kind == "write_http":
        session.post_response = Response(503)
    elif kind == "write_timeout":
        session.raise_post = True
    else:
        session.post_response = Response(payload={"replies": []})
    with pytest.raises(GoogleSheetsPortError):
        if kind.startswith("read"):
            port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!A1:A1",
                      value_render_option="FORMULA")
        else:
            port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=[update()])
    assert len(session.gets) <= 1
    assert len(session.posts) <= 1
