"""Local Windows P7 Google Sheets integration, strictly READ-ONLY.

The installed Desktop OAuth credential is reused, never created here. This
entrypoint verifies the real ConnectedP7Sheets owner against one immutable
historic item. No HH transport, user approval, submit, or Sheets write exists.
"""
from __future__ import annotations

import sys
from collections.abc import Sequence

from .semantic_p7_google_desktop import (
    P7DesktopOAuthError, _private_state_dir, verified_session,
)
from .semantic_p7_google_readonly import P7GoogleReadOnlyError, P7GoogleReadOnlyPort
from .semantic_p7_sheets_host import ConnectedP7Sheets
from .semantic_authorized_submit import P7Stop

_HISTORIC_OPP = "OPP-0064"
_HISTORIC_SUB = "SUB-0023"
_HISTORIC_VACANCY = "134674373"
_HISTORIC_DATE = "13.10.2026"
_HISTORIC_BASIS = "HH_AUTHENTICATED_CONFIRMED"


class LocalP7SheetsPreflightError(RuntimeError):
    """Sanitized failure; never include Sheets contents or OAuth materials."""


def _cell(row: Sequence[object], index: int) -> str:
    value = row[index] if index < len(row) else ""
    return "" if value is None else str(value)


def verify_connected_p7_readonly(port: P7GoogleReadOnlyPort) -> None:
    """Exercise the actual ConnectedP7Sheets row locator and log reader.

    Requires only the frozen historic proof; no candidate can be sent or
    reclassified by this function. The legacy capture_basis stays unchanged.
    """
    owner = ConnectedP7Sheets(port)
    try:
        pipeline = owner.current_pipeline(_HISTORIC_OPP)
        if len(pipeline) != 1:
            raise LocalP7SheetsPreflightError("P7_LOCAL_PIPELINE_IDENTITY_DRIFT")
        item = pipeline[0]
        if (item.get("opportunity_id") != _HISTORIC_OPP
            or item.get("vacancy_id") != _HISTORIC_VACANCY
            or item.get("stage") != "Отклик отправлен"
            or item.get("sent_date") != _HISTORIC_DATE):
            raise LocalP7SheetsPreflightError("P7_LOCAL_PIPELINE_IDENTITY_DRIFT")
        index = item.get("sheet_row")
        if type(index) is not int or not 2 <= index <= 996:
            raise LocalP7SheetsPreflightError("P7_LOCAL_PIPELINE_ROW_INVALID")
        if not owner.applicationlog_contains(_HISTORIC_OPP):
            raise LocalP7SheetsPreflightError("P7_LOCAL_HISTORY_MISSING")
        log_rows = owner._read("ApplicationLog!A2:I1000")
        matches = [row for row in log_rows if (
            _cell(row, 0) == _HISTORIC_SUB or _cell(row, 1) == _HISTORIC_OPP
        )]
        if (len(matches) != 1 or _cell(matches[0], 0) != _HISTORIC_SUB
            or _cell(matches[0], 1) != _HISTORIC_OPP
            or _cell(matches[0], 4).startswith(
                "resume-snapshot:v2:OPP-0064:") is not True
            or len(_cell(matches[0], 5)) != 650
            or _cell(matches[0], 7) != _HISTORIC_BASIS):
            raise LocalP7SheetsPreflightError("P7_LOCAL_HISTORY_READBACK_DRIFT")
        formula = owner._read(f"Pipeline!Q{index}:Q{index}", "FORMULA")
        effective = owner._read(f"Pipeline!Q{index}:Q{index}")
        if (len(formula) != 1 or not formula[0]
            or not _cell(formula[0], 0).startswith("=IF(")
            or f"Y{index}" not in _cell(formula[0], 0)
            or len(effective) != 1 or _cell(effective[0], 0) != "История"):
            raise LocalP7SheetsPreflightError("P7_LOCAL_Q_FORMULA_DRIFT")
    except (P7Stop, P7GoogleReadOnlyError) as exc:
        # Do not leak full API responses or Sheets rows into console/logs.
        raise LocalP7SheetsPreflightError("P7_LOCAL_CONNECTED_SHEETS_READ_FAILED") from exc


def main() -> int:
    try:
        state = _private_state_dir()
        session, _credentials, _store = verified_session(
            state=state, client_config=state / "client_oauth_desktop.json",
        )
        port = P7GoogleReadOnlyPort(session)
        verify_connected_p7_readonly(port)
    except (P7DesktopOAuthError, LocalP7SheetsPreflightError) as exc:
        print(f"P7_LOCAL_CONNECTED_READONLY_BLOCKED: {exc}", file=sys.stderr)
        return 2
    print("P7_LOCAL_CONNECTED_P7_SHEETS_READONLY_PASS")
    print("P7_LOCAL_GOOGLE_WRITES_DISABLED")
    print("P7_NO_HH_SUBMIT")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
