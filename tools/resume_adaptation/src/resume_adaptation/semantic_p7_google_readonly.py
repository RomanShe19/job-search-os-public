"""P7 local Google Sheets ADC discovery + read-only transport.

This module intentionally cannot send HH applications or mutate Google Sheets.
It accepts only an existing user Application Default Credential (ADC); it never
starts a Google OAuth flow, creates a token or logs credential material.

A successful probe proves ONLY that local user ADC can read the expected workbook.
It does not authorize production Google writes or establish P7 send authority.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence
from urllib.parse import quote

from .semantic_sheets_host import SPREADSHEET_ID

_SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
_READONLY_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
_ALLOWED_RENDER = frozenset({"FORMATTED_VALUE", "UNFORMATTED_VALUE", "FORMULA"})
_A1 = re.compile(r"^(Pipeline|ApplicationLog)!([A-Z]{1,2})([1-9][0-9]{0,3}):([A-Z]{1,2})([1-9][0-9]{0,3})$")


class P7GoogleReadOnlyError(RuntimeError):
    """Sanitized fail-closed local Google transport error."""


class _Session(Protocol):
    def get(self, url: str, *, params: Mapping[str, str], timeout: float) -> Any: ...


def _col_number(col: str) -> int:
    num = 0
    for char in col:
        num = num * 26 + ord(char) - ord("A") + 1
    return num


def _validate_read(spreadsheet_id: str, range_a1: str, render: str) -> None:
    if spreadsheet_id != SPREADSHEET_ID:
        raise P7GoogleReadOnlyError("P7_GOOGLE_WORKBOOK_OUTSIDE_SCOPE")
    if render not in _ALLOWED_RENDER:
        raise P7GoogleReadOnlyError("P7_GOOGLE_RENDER_FORBIDDEN")
    if not isinstance(range_a1, str) or not (m := _A1.fullmatch(range_a1)):
        raise P7GoogleReadOnlyError("P7_GOOGLE_RANGE_FORBIDDEN")
    sheet, first, start, last, end = m.groups()
    max_col = 39 if sheet == "Pipeline" else 9
    if not (1 <= _col_number(first) <= _col_number(last) <= max_col
            and 1 <= int(start) <= int(end) <= 1000):
        raise P7GoogleReadOnlyError("P7_GOOGLE_RANGE_FORBIDDEN")


@dataclass(slots=True)
class P7GoogleReadOnlyPort:
    """Minimal ConnectedSheetsPort-compatible read side; writes always denied."""

    session: _Session

    def read(
        self, *, spreadsheet_id: str, range_a1: str,
        value_render_option: str,
    ) -> Sequence[Sequence[object]]:
        _validate_read(spreadsheet_id, range_a1, value_render_option)
        url = f"{_SHEETS_API}/{SPREADSHEET_ID}/values/{quote(range_a1, safe='')}"
        try:
            response = self.session.get(
                url,
                params={"valueRenderOption": value_render_option, "majorDimension": "ROWS"},
                timeout=15.0,
            )
        except Exception as exc:
            # No body / token / URL with query string is included in exception text.
            raise P7GoogleReadOnlyError("P7_GOOGLE_READ_TRANSPORT_FAILED") from exc
        code = getattr(response, "status_code", None)
        if code != 200:
            if code in (401, 403):
                raise P7GoogleReadOnlyError("P7_GOOGLE_AUTH_OR_SCOPE_DENIED")
            raise P7GoogleReadOnlyError("P7_GOOGLE_READ_HTTP_FAILED")
        try:
            body = response.json()
        except (ValueError, TypeError) as exc:
            raise P7GoogleReadOnlyError("P7_GOOGLE_READ_JSON_INVALID") from exc
        if not isinstance(body, dict):
            raise P7GoogleReadOnlyError("P7_GOOGLE_READ_RESULT_INVALID")
        values = body.get("values", [])
        if (not isinstance(values, list)
            or any(not isinstance(row, list) for row in values)
            or any(any(not isinstance(cell, (str, int, float, bool)) for cell in row)
                   for row in values)):
            raise P7GoogleReadOnlyError("P7_GOOGLE_READ_RESULT_INVALID")
        return values

    def batch_update(
        self, *, spreadsheet_id: str, requests: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]:
        # No write-capable credential or HTTP POST ever exists in this adapter.
        raise P7GoogleReadOnlyError("P7_GOOGLE_PRODUCTION_WRITES_NOT_AUTHORIZED")


def existing_user_adc_session() -> _Session:
    """Use existing local user ADC only; do not create or refresh-token-persist files."""
    try:
        import google.auth
        from google.auth.exceptions import DefaultCredentialsError
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials as UserCredentials
    except ImportError as exc:
        raise P7GoogleReadOnlyError("P7_GOOGLE_PYTHON_DEPENDENCIES_MISSING") from exc

    try:
        credentials, _ = google.auth.default(scopes=(_READONLY_SCOPE,))
    except DefaultCredentialsError as exc:
        raise P7GoogleReadOnlyError("P7_GOOGLE_EXISTING_USER_ADC_MISSING") from exc
    if not isinstance(credentials, UserCredentials):
        raise P7GoogleReadOnlyError("P7_GOOGLE_NON_USER_ADC_REFUSED")
    # An explicitly obtained scope is not assumed until a live read succeeds.
    return AuthorizedSession(credentials)


def probe_existing_user_adc() -> None:
    port = P7GoogleReadOnlyPort(existing_user_adc_session())
    # Historical SENT scope: safe read-only, no cover text or personal data printed.
    opp = port.read(spreadsheet_id=SPREADSHEET_ID,
                    range_a1="Pipeline!Y157:Y157", value_render_option="FORMATTED_VALUE")
    sent = port.read(spreadsheet_id=SPREADSHEET_ID,
                     range_a1="Pipeline!U157:W157", value_render_option="FORMATTED_VALUE")
    formula = port.read(spreadsheet_id=SPREADSHEET_ID,
                        range_a1="Pipeline!Q157:Q157", value_render_option="FORMULA")
    log = port.read(spreadsheet_id=SPREADSHEET_ID,
                    range_a1="ApplicationLog!A23:I23", value_render_option="FORMATTED_VALUE")
    if (opp != [["OPP-0064"]] or not sent or len(sent[0]) < 3
        or sent[0][0] != "Отклик отправлен"
        or not formula or not formula[0] or not isinstance(formula[0][0], str)
        or not formula[0][0].startswith("=IF(")
        or not log or not log[0] or log[0][:2] != ["SUB-0023", "OPP-0064"]):
        raise P7GoogleReadOnlyError("P7_GOOGLE_HISTORICAL_READBACK_MISMATCH")
    print("P7_GOOGLE_EXISTING_USER_ADC_READONLY_PASS")
    print("P7_GOOGLE_PRODUCTION_WRITES_DISABLED")
    print("P7_NO_HH_SUBMIT")


def main() -> int:
    try:
        probe_existing_user_adc()
    except P7GoogleReadOnlyError as exc:
        # Print only stable, deliberately non-secret diagnostic codes.
        print(f"P7_GOOGLE_READONLY_BLOCKED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
