"""#137 production-oriented Google Sheets boundary for an authorized HOST connector.

No credential transport, local Sheets client or hidden API key. The host must
supply *connected* Google Drive callbacks and execute this as one logical
semantic_operator.execute run. A synthetic port is never production proof.

All writes target H, S, T only. Q is exclusively formula-owned.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Callable, Mapping, Protocol, Sequence

from .batch_execution import BatchSystemicStop, StagedReadback

SPREADSHEET_ID = "EXAMPLE_PIPELINE_SPREADSHEET_ID"
PIPELINE_SHEET_ID = 860219
PIPELINE = "Pipeline"
READY_FORMULA = "Готова"
_HISTORY_PRE_SEND = frozenset(("", "К отклику"))
_ISO_DATE = re.compile(r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}$")


class ConnectedSheetsPort(Protocol):
    """Only the actual user-connected host adapter may implement this in prod."""

    def read(
        self, *, spreadsheet_id: str, range_a1: str,
        value_render_option: str,
    ) -> Sequence[Sequence[object]]: ...

    def batch_update(
        self, *, spreadsheet_id: str,
        requests: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]: ...


@dataclass(slots=True)
class ConnectedHSTStage:
    port: ConnectedSheetsPort
    max_sheet_row: int = 2000
    allow_replace_prepared: bool = False

    def _read(self, reference: str, rendering: str = "FORMATTED_VALUE"
              ) -> list[list[object]]:
        value = self.port.read(
            spreadsheet_id=SPREADSHEET_ID,
            range_a1=f"{PIPELINE}!{reference}",
            value_render_option=rendering,
        )
        if not isinstance(value, (list, tuple)):
            raise BatchSystemicStop("CONNECTED_SHEETS_READ_INVALID")
        return [list(row) for row in value]

    @staticmethod
    def _cell(row: Sequence[object], index: int) -> str:
        return str(row[index]) if index < len(row) and row[index] is not None else ""

    def _resolve(self, opp: str, expected: Mapping[str, object]) -> int:
        """Lookup by current Y, never trust a stale locally remembered row number."""
        data = self._read(f"Y2:Y{self.max_sheet_row}")
        candidates = [
            idx + 2 for idx, row in enumerate(data)
            if len(row) == 1 and row[0] == opp
        ]
        if len(candidates) != 1:
            raise BatchSystemicStop("CONNECTED_SHEETS_OPP_ROW_NOT_UNIQUE")
        row = self._read(f"A{candidates[0]}:AM{candidates[0]}")
        if len(row) != 1:
            raise BatchSystemicStop("CONNECTED_SHEETS_ROW_NOT_READABLE")
        item = row[0]
        if (self._cell(item, 24) != opp
            or self._cell(item, 1) != expected.get("company")
            or self._cell(item, 2) != expected.get("title")
            or self._cell(item, 6) != expected.get("url")
            or self._cell(item, 20) not in _HISTORY_PRE_SEND
            or self._cell(item, 21)):
            raise BatchSystemicStop("CONNECTED_SHEETS_OPP_OR_HISTORY_DRIFT")
        return candidates[0]

    def stage_hst(
        self, row: dict[str, object], verification_day: str,
        version: str, cover: str,
        *, applicationlog_contains: Callable[[str], bool],
    ) -> StagedReadback:
        opp = str(row.get("opportunity_id", ""))
        if not re.fullmatch(r"OPP-[0-9]{4,}", opp):
            raise BatchSystemicStop("CONNECTED_SHEETS_OPP_INVALID")
        if not isinstance(verification_day, str) or not _ISO_DATE.fullmatch(verification_day):
            raise BatchSystemicStop("CONNECTED_SHEETS_DATE_INVALID")
        try:
            stamp = date.fromisoformat(verification_day)
        except ValueError as exc:
            raise BatchSystemicStop("CONNECTED_SHEETS_DATE_INVALID") from exc
        if stamp > date.today():
            raise BatchSystemicStop("CONNECTED_SHEETS_FUTURE_CHECK_DATE")
        if (not isinstance(version, str) or not version.startswith("HH_POOL | ")
            or len(version) > 1400 or not isinstance(cover, str)
            or not 1 <= len(cover) <= 4500):
            raise BatchSystemicStop("CONNECTED_SHEETS_STAGE_PAYLOAD_INVALID")
        if applicationlog_contains(opp):
            raise BatchSystemicStop("CONNECTED_SHEETS_HISTORICAL_OPP_STOP")
        resolved = self._resolve(opp, row)
        before = self._read(f"A{resolved}:AM{resolved}")
        if len(before) != 1:
            raise BatchSystemicStop("CONNECTED_SHEETS_PRE_WRITE_READ_MISSING")
        b = before[0]
        before_q = self._read(f"Q{resolved}:Q{resolved}", "FORMULA")
        formula = self._cell(before_q[0], 0) if len(before_q) == 1 else ""
        if not formula.startswith("=IF(") or f"Y{resolved}" not in formula:
            raise BatchSystemicStop("CONNECTED_SHEETS_Q_FORMULA_UNPROVEN")
        if (self._cell(b, 16) == "История"
            or self._cell(b, 20) not in _HISTORY_PRE_SEND
            or self._cell(b, 21)):
            raise BatchSystemicStop("CONNECTED_SHEETS_HISTORY_PRE_WRITE_STOP")
        retained_previous = (bool(self._cell(b, 18)) and
                             version.endswith(" | prior=" + self._cell(b, 18)))
        if (((self._cell(b, 18) not in {"", version} and not retained_previous)
             or self._cell(b, 19) not in {"", cover})
            and not self.allow_replace_prepared):
            raise BatchSystemicStop("CONNECTED_SHEETS_OLD_PREPARED_PAYLOAD_HOLD")
        unchanged = (
            self._cell(b, 7) == stamp.strftime("%d.%m.%Y")
            and self._cell(b, 18) == version
            and self._cell(b, 19) == cover
        )
        if not unchanged:
            if applicationlog_contains(opp) or self._resolve(opp, row) != resolved:
                raise BatchSystemicStop("CONNECTED_SHEETS_PRE_COMMIT_RECHECK_DRIFT")
            serial_day = (stamp - date(1899, 12, 30)).days
            requests = [
                {
                    "updateCells": {
                        "start": {
                            "sheetId": PIPELINE_SHEET_ID,
                            "rowIndex": resolved - 1,
                            "columnIndex": column,
                        },
                        "rows": [{"values": [{"userEnteredValue": payload}]}],
                        "fields": "userEnteredValue",
                    }
                }
                for column, payload in (
                    (7, {"numberValue": serial_day}),
                    (18, {"stringValue": version}),
                    (19, {"stringValue": cover}),
                )
            ]
            # A single atomic Sheets batchUpdate; no operation can address Q.
            self.port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=requests)
        after = self._read(f"A{resolved}:AM{resolved}")
        after_q = self._read(f"Q{resolved}:Q{resolved}", "FORMULA")
        after_h = self._read(f"H{resolved}:H{resolved}", "UNFORMATTED_VALUE")
        if len(after) != 1 or len(after_q) != 1 or len(after_h) != 1:
            raise BatchSystemicStop("CONNECTED_SHEETS_POST_WRITE_READ_MISSING")
        a = after[0]
        expected_serial = (stamp - date(1899, 12, 30)).days
        if (self._cell(a, 24) != opp
            or self._cell(a, 1) != row["company"]
            or self._cell(a, 2) != row["title"]
            or self._cell(a, 6) != row["url"]
            or self._cell(a, 18) != version
            or self._cell(a, 19) != cover
            or after_h[0][0] != expected_serial
            or self._cell(after_q[0], 0) != formula
            or any(self._cell(a, idx) != self._cell(b, idx)
                   for idx in (20, 21, 22, 23, 24, 25))
            or applicationlog_contains(opp)
            or self._resolve(opp, row) != resolved):
            raise BatchSystemicStop("CONNECTED_SHEETS_HSTQ_READBACK_OR_HISTORY_DRIFT")
        return StagedReadback(
            opportunity_id=opp, h=verification_day, s=version, t=cover,
            q=self._cell(a, 16), q_formula=formula,
            unchanged_sent_stage=True,
        )
