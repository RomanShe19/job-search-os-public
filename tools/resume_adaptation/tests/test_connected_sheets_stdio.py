import io
import json
from pathlib import Path

import pytest

from resume_adaptation.batch_execution import BatchSystemicStop
from resume_adaptation.connected_sheets_stdio import StdioSheetsPort
from resume_adaptation.semantic_sheets_host import SPREADSHEET_ID


def test_exact_connected_host_round_trip() -> None:
    output = io.StringIO()
    port = StdioSheetsPort(io.StringIO(json.dumps({"host_response": 1, "ok": True,
                                                 "result": [["OPP-0064"]]}) + "\n"), output)
    assert port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!Y157",
                     value_render_option="FORMATTED_VALUE") == [["OPP-0064"]]
    request = json.loads(output.getvalue())
    assert request["args"]["range_a1"] == "Pipeline!Y157"


@pytest.mark.parametrize("response", ["", "not json", "[]",
    '{"host_response":true,"ok":true,"result":[]}',
    '{"host_response":2,"ok":true,"result":[]}',
    '{"host_response":1,"ok":false,"result":[]}',
    '{"host_response":1,"ok":true,"result":{}}'])
def test_provider_failure_cannot_become_readback(response: str) -> None:
    port = StdioSheetsPort(io.StringIO(response), io.StringIO())
    with pytest.raises(BatchSystemicStop):
        port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!Q157",
                  value_render_option="FORMATTED_VALUE")


def test_wrong_workbook_is_rejected_before_dispatch() -> None:
    output = io.StringIO()
    port = StdioSheetsPort(io.StringIO(), output)
    with pytest.raises(BatchSystemicStop):
        port.read(spreadsheet_id="another", range_a1="Pipeline!Q157",
                  value_render_option="FORMATTED_VALUE")
    assert output.getvalue() == ""


def test_file_callback_keeps_private_payload_out_of_terminal(tmp_path: Path) -> None:
    directory = tmp_path / "rpc"
    output = io.StringIO()
    port = StdioSheetsPort(io.StringIO("1\n"), output, directory=directory)
    (directory / "response-1.json").write_text(json.dumps(
        {"host_response": 1, "ok": True, "result": [["private cover"]]}), encoding="utf-8")
    result = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!T157",
                       value_render_option="FORMATTED_VALUE")
    assert result == [["private cover"]]
    assert json.loads(output.getvalue()) == {"host_request": 1}
    assert json.loads((directory / "request-1.json").read_text())["args"]["range_a1"] == "Pipeline!T157"


def test_file_callback_rejects_reused_directory(tmp_path: Path) -> None:
    with pytest.raises(FileExistsError):
        StdioSheetsPort(io.StringIO(), io.StringIO(), directory=tmp_path)
