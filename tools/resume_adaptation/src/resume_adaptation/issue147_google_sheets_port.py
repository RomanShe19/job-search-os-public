"""Narrow authorized-session Google Sheets v4 port for Issue 147 intake.

The caller supplies an already-authorized session. This module never obtains or
refreshes credentials, and performs no automatic retries or post-write verification.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Protocol
from urllib.parse import quote

from .issue147_intake_executor import APPLICATION_LOG_HEADERS, MAX_ROW, PIPELINE_HEADERS
from .issue147_intake_plan import _PROTECTED as PLANNER_PROTECTED
from .semantic_sheets_host import PIPELINE_SHEET_ID, SPREADSHEET_ID

_API = "https://sheets.googleapis.com/v4/spreadsheets"
_ALLOWED = {"Pipeline", "ApplicationLog", "SmokeTest v2.1"}


class GoogleSheetsPortError(RuntimeError):
    """Sanitized bounded Google Sheets transport failure."""


class _Session(Protocol):
    def get(self, url: str, *, params: Mapping[str, str], timeout: float) -> Any: ...
    def post(self, url: str, *, json: object, timeout: float) -> Any: ...


def _validate_range(range_a1: str) -> None:
    if range_a1 == "SmokeTest v2.1!A40:P49":
        return
    match = re.fullmatch(r"(Pipeline|ApplicationLog|SmokeTest v2\.1)!([A-Z]{1,2})([1-9][0-9]{0,3}):([A-Z]{1,2})([1-9][0-9]{0,3})", range_a1)
    if not match:
        raise GoogleSheetsPortError("SHEETS_RANGE_FORBIDDEN")
    tab, first, start, last, end = match.groups()
    def number(col: str) -> int:
        result = 0
        for char in col:
            result = result * 26 + ord(char) - 64
        return result
    if tab == "SmokeTest v2.1":
        raise GoogleSheetsPortError("SHEETS_RANGE_FORBIDDEN")
    max_col = 40 if tab == "Pipeline" else 9
    if number(first) < 1 or number(last) > max_col or number(first) > number(last) or int(end) > 1000 or int(start) > int(end):
        raise GoogleSheetsPortError("SHEETS_RANGE_FORBIDDEN")


def _validate_requests(requests: Sequence[Mapping[str, object]]) -> None:
    if not isinstance(requests, (list, tuple)) or not 1 <= len(requests) <= len(PIPELINE_HEADERS) - len(PLANNER_PROTECTED):
        raise GoogleSheetsPortError("SHEETS_BATCH_FORBIDDEN")
    seen: set[tuple[int, int]] = set()
    target_row: int | None = None
    for request in requests:
        if not isinstance(request, Mapping) or set(request) != {"updateCells"}:
            raise GoogleSheetsPortError("SHEETS_REQUEST_FORBIDDEN")
        update = request["updateCells"]
        if not isinstance(update, Mapping) or set(update) != {"range", "rows", "fields"} or update["fields"] != "userEnteredValue":
            raise GoogleSheetsPortError("SHEETS_REQUEST_FORBIDDEN")
        region = update["range"]
        if not isinstance(region, Mapping) or set(region) != {"sheetId", "startRowIndex", "endRowIndex", "startColumnIndex", "endColumnIndex"}:
            raise GoogleSheetsPortError("SHEETS_REQUEST_FORBIDDEN")
        row, col = region["startRowIndex"], region["startColumnIndex"]
        if (region["sheetId"] != PIPELINE_SHEET_ID or type(row) is not int or not 1 <= row < MAX_ROW
            or region["endRowIndex"] != row + 1 or type(col) is not int or not 0 <= col < 40
            or region["endColumnIndex"] != col + 1 or col in PLANNER_PROTECTED):
            raise GoogleSheetsPortError("SHEETS_REQUEST_OUTSIDE_SCOPE")
        if target_row is not None and row != target_row:
            raise GoogleSheetsPortError("SHEETS_REQUEST_OUTSIDE_SCOPE")
        if (row, col) in seen:
            raise GoogleSheetsPortError("SHEETS_REQUEST_FORBIDDEN")
        target_row = row
        seen.add((row, col))
        body = update["rows"]
        if not isinstance(body, list) or len(body) != 1 or not isinstance(body[0], Mapping) or set(body[0]) != {"values"}:
            raise GoogleSheetsPortError("SHEETS_REQUEST_FORBIDDEN")
        cells = body[0]["values"]
        if not isinstance(cells, list) or len(cells) != 1 or not isinstance(cells[0], Mapping) or set(cells[0]) != {"userEnteredValue"}:
            raise GoogleSheetsPortError("SHEETS_REQUEST_FORBIDDEN")
        value = cells[0]["userEnteredValue"]
        if not isinstance(value, Mapping) or len(value) != 1:
            raise GoogleSheetsPortError("SHEETS_VALUE_FORBIDDEN")
        if "stringValue" in value and not isinstance(value["stringValue"], str):
            raise GoogleSheetsPortError("SHEETS_VALUE_FORBIDDEN")
        if "stringValue" in value and value["stringValue"].startswith("="):
            raise GoogleSheetsPortError("SHEETS_FORMULA_INJECTION_FORBIDDEN")
        if "boolValue" in value and type(value["boolValue"]) is not bool:
            raise GoogleSheetsPortError("SHEETS_VALUE_FORBIDDEN")
        if not set(value) <= {"stringValue", "boolValue"}:
            raise GoogleSheetsPortError("SHEETS_VALUE_FORBIDDEN")


class Issue147GoogleSheetsPort:
    def __init__(self, session: _Session):
        self.session = session

    def read(self, *, spreadsheet_id: str, range_a1: str, value_render_option: str) -> Sequence[Sequence[object]]:
        if spreadsheet_id != SPREADSHEET_ID or value_render_option not in {"UNFORMATTED_VALUE", "FORMULA"}:
            raise GoogleSheetsPortError("SHEETS_READ_OUTSIDE_SCOPE")
        _validate_range(range_a1)
        url = f"{_API}/{SPREADSHEET_ID}/values/{quote(range_a1, safe='')}"
        try:
            response = self.session.get(url, params={"valueRenderOption": value_render_option, "majorDimension": "ROWS"}, timeout=15.0)
            if response.status_code != 200:
                raise GoogleSheetsPortError("SHEETS_READ_UNCONFIRMED")
            payload = response.json()
            values = payload.get("values", []) if isinstance(payload, dict) else None
            if not isinstance(values, list) or any(not isinstance(row, list) for row in values):
                raise GoogleSheetsPortError("SHEETS_READ_INVALID")
            return values
        except GoogleSheetsPortError:
            raise
        except Exception:
            raise GoogleSheetsPortError("SHEETS_READ_UNCONFIRMED") from None

    def batch_update(self, *, spreadsheet_id: str, requests: Sequence[Mapping[str, object]]) -> Mapping[str, object]:
        if spreadsheet_id != SPREADSHEET_ID:
            raise GoogleSheetsPortError("SHEETS_WORKBOOK_OUTSIDE_SCOPE")
        _validate_requests(requests)
        try:
            response = self.session.post(f"{_API}/{SPREADSHEET_ID}:batchUpdate", json={"requests": list(requests)}, timeout=20.0)
            if response.status_code != 200:
                raise GoogleSheetsPortError("SHEETS_WRITE_UNCONFIRMED_NO_RETRY")
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("replies"), list) or len(payload["replies"]) != len(requests):
                raise GoogleSheetsPortError("SHEETS_WRITE_UNCONFIRMED_NO_RETRY")
            return payload
        except GoogleSheetsPortError:
            raise
        except Exception:
            raise GoogleSheetsPortError("SHEETS_WRITE_OUTCOME_UNKNOWN_NO_RETRY") from None


def preflight(port: Issue147GoogleSheetsPort) -> None:
    """Read-only structural preflight; does not submit a probe mutation."""
    pipeline_headers = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!A1:AN1", value_render_option="UNFORMATTED_VALUE")
    if (not pipeline_headers or not isinstance(pipeline_headers[0], (list, tuple))
        or tuple(pipeline_headers[0]) != PIPELINE_HEADERS):
        raise GoogleSheetsPortError("PIPELINE_HEADERS_INVALID")
    log_headers = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="ApplicationLog!A1:I1", value_render_option="UNFORMATTED_VALUE")
    if (not log_headers or not isinstance(log_headers[0], (list, tuple))
        or tuple(log_headers[0]) != APPLICATION_LOG_HEADERS):
        raise GoogleSheetsPortError("APPLICATION_LOG_HEADERS_INVALID")
    port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="Pipeline!A2:AN1000", value_render_option="UNFORMATTED_VALUE")
    port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="ApplicationLog!A1:I1000", value_render_option="UNFORMATTED_VALUE")
    smoke = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1="SmokeTest v2.1!A40:P49", value_render_option="UNFORMATTED_VALUE")
    if not smoke or any(any(str(cell).strip().upper() == "FAIL" for cell in row) for row in smoke):
        raise GoogleSheetsPortError("SMOKETEST_FAIL_OR_UNAVAILABLE")
