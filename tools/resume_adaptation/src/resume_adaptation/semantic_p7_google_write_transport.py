"""Unwired, fail-closed local Sheets batchUpdate transport for P7.

The ONLY production writer must be composed by a separately reviewed trusted
Windows runner. Neither this module nor the read-only CLI supplies that runner,
write consent, an HH receipt, a write-enabled entrypoint or an implicit permit.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from .semantic_p7_google_readonly import P7GoogleReadOnlyPort
from .semantic_sheets_host import PIPELINE_SHEET_ID, SPREADSHEET_ID

_API = f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}:batchUpdate"
_LOG_SHEET_ID = 1621650586
_OPP = re.compile(r"OPP-[0-9]{4,}")
_SUB = re.compile(r"SUB-[0-9]{4,}")
_SNAPSHOT = re.compile(
    r"resume-snapshot:v2:(OPP-[0-9]{4,}):RSNAP2-[a-f0-9]{64}:sha256:[a-f0-9]{64}"
)
_SENT_STAGE = "Отклик отправлен"


class P7GoogleWriteError(RuntimeError):
    """Stable non-sensitive error. Uncertain POST outcomes must not be retried."""


class _WritableSession(Protocol):
    def get(self, url: str, *, params: Mapping[str, str], timeout: float) -> Any: ...
    def post(self, url: str, *, json: object, timeout: float) -> Any: ...


def _string_value(item: object) -> str | None:
    if not isinstance(item, dict) or set(item) != {"userEnteredValue"}:
        return None
    value = item.get("userEnteredValue")
    if not isinstance(value, dict) or set(value) != {"stringValue"}:
        return None
    text = value["stringValue"]
    return text if isinstance(text, str) else None


def _number_value(item: object) -> int | None:
    if not isinstance(item, dict) or set(item) != {"userEnteredValue"}:
        return None
    value = item.get("userEnteredValue")
    if not isinstance(value, dict) or set(value) != {"numberValue"}:
        return None
    number = value["numberValue"]
    return number if type(number) is int and 44000 <= number <= 60000 else None


def _update(request: object) -> tuple[int, int, list[object]]:
    if not isinstance(request, dict) or set(request) != {"updateCells"}:
        raise P7GoogleWriteError("P7_GOOGLE_WRITE_SHAPE_FORBIDDEN")
    update = request["updateCells"]
    if not isinstance(update, dict) or set(update) != {"start", "rows", "fields"}:
        raise P7GoogleWriteError("P7_GOOGLE_WRITE_SHAPE_FORBIDDEN")
    start = update["start"]
    rows = update["rows"]
    if (not isinstance(start, dict) or set(start) != {"sheetId", "rowIndex", "columnIndex"}
        or start["sheetId"] != PIPELINE_SHEET_ID
        or type(start["rowIndex"]) is not int
        or not 1 <= start["rowIndex"] <= 995
        or start["rowIndex"] == 156  # immutable historical OPP-0064
        or type(start["columnIndex"]) is not int
        or update["fields"] != "userEnteredValue"
        or not isinstance(rows, list) or len(rows) != 1
        or not isinstance(rows[0], dict) or set(rows[0]) != {"values"}
        or not isinstance(rows[0]["values"], list)):
        raise P7GoogleWriteError("P7_GOOGLE_WRITE_SHAPE_FORBIDDEN")
    return start["rowIndex"], start["columnIndex"], rows[0]["values"]


def _check_prepare(requests: Sequence[Mapping[str, object]]) -> tuple[str, None]:
    if len(requests) != 3:
        raise P7GoogleWriteError("P7_GOOGLE_WRITE_SHAPE_FORBIDDEN")
    values = [_update(r) for r in requests]
    if (len({x[0] for x in values}) != 1
        or [x[1] for x in values] != [7, 18, 19]
        or any(len(x[2]) != 1 for x in values)
        or _number_value(values[0][2][0]) is None):
        raise P7GoogleWriteError("P7_GOOGLE_PREPARE_SHAPE_FORBIDDEN")
    version = _string_value(values[1][2][0])
    cover = _string_value(values[2][2][0])
    if (version is None or not version.startswith("HH_POOL | ")
        or not 1 <= len(version) <= 1400
        or cover is None or not 1 <= len(cover) <= 4500):
        raise P7GoogleWriteError("P7_GOOGLE_PREPARE_PAYLOAD_FORBIDDEN")
    return "PREPARE_HST", None


def _check_log(request: Mapping[str, object]) -> tuple[str, tuple[str, ...]]:
    if set(request) != {"appendCells"} or not isinstance(request["appendCells"], dict):
        raise P7GoogleWriteError("P7_GOOGLE_LOG_SHAPE_FORBIDDEN")
    append = request["appendCells"]
    if (set(append) != {"sheetId", "rows", "fields"}
        or append["sheetId"] != _LOG_SHEET_ID
        or append["fields"] != "userEnteredValue"
        or not isinstance(append["rows"], list) or len(append["rows"]) != 1
        or not isinstance(append["rows"][0], dict)
        or set(append["rows"][0]) != {"values"}
        or not isinstance(append["rows"][0]["values"], list)
        or len(append["rows"][0]["values"]) != 9):
        raise P7GoogleWriteError("P7_GOOGLE_LOG_SHAPE_FORBIDDEN")
    content = [_string_value(cell) for cell in append["rows"][0]["values"]]
    if any(value is None for value in content):
        raise P7GoogleWriteError("P7_GOOGLE_LOG_CONTENT_FORBIDDEN")
    sub, opp, timestamp, channel, snapshot, cover, receipt, basis, extra = content
    try:
        dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise P7GoogleWriteError("P7_GOOGLE_LOG_TIMESTAMP_INVALID") from exc
    match = _SNAPSHOT.fullmatch(snapshot)
    if (not _SUB.fullmatch(sub) or sub in {"SUB-0022", "SUB-0023"}
        or not _OPP.fullmatch(opp) or opp == "OPP-0064"
        or dt.tzinfo is None or dt.utcoffset() != timezone.utc.utcoffset(dt)
        or channel != "HEADHUNTER" or basis != "CONFIRMED_EXACT" or extra != ""
        or match is None or match.group(1) != opp
        or not 1 <= len(cover) <= 4500
        or not receipt.startswith("vacancy_id=") or "no_retry=true" not in receipt
        or not re.fullmatch(
            r"vacancy_id=[1-9][0-9]{5,15}; cover_sha256=sha256:[a-f0-9]{64}; no_retry=true",
            receipt,
        )
        or f"cover_sha256=sha256:{hashlib.sha256(cover.encode('utf-8')).hexdigest()}"
        not in receipt):
        raise P7GoogleWriteError("P7_GOOGLE_LOG_CONTENT_FORBIDDEN")
    return "APPEND_CONFIRMED_LOG", tuple(content)


def _check_sent(request: Mapping[str, object]) -> tuple[str, str]:
    row, column, values = _update(request)
    if column != 20 or len(values) != 3:
        raise P7GoogleWriteError("P7_GOOGLE_SENT_SHAPE_FORBIDDEN")
    stage = _string_value(values[0])
    serial = _number_value(values[1])
    action = _string_value(values[2])
    if stage != _SENT_STAGE or serial is None or action is None:
        raise P7GoogleWriteError("P7_GOOGLE_SENT_PAYLOAD_FORBIDDEN")
    match = re.fullmatch(r"Ожидать ответа работодателя \(HH (SUB-[0-9]{4,})\)", action)
    if not match or match.group(1) in {"SUB-0022", "SUB-0023"}:
        raise P7GoogleWriteError("P7_GOOGLE_SENT_PAYLOAD_FORBIDDEN")
    return "MARK_SENT_UVW", match.group(1)


def _classify(requests: Sequence[Mapping[str, object]]) -> tuple[str, object]:
    if not isinstance(requests, (list, tuple)) or not requests:
        raise P7GoogleWriteError("P7_GOOGLE_WRITE_SHAPE_FORBIDDEN")
    if len(requests) == 3:
        return _check_prepare(requests)
    if len(requests) != 1 or not isinstance(requests[0], dict):
        raise P7GoogleWriteError("P7_GOOGLE_WRITE_SHAPE_FORBIDDEN")
    if "appendCells" in requests[0]:
        return _check_log(requests[0])
    if "updateCells" in requests[0]:
        return _check_sent(requests[0])
    raise P7GoogleWriteError("P7_GOOGLE_WRITE_SHAPE_FORBIDDEN")


@dataclass(slots=True)
class P7GoogleWriteTransport:
    """Low-level restricted transport; NOT a source of send/write authorization.

    No script instantiates this class. A future independent host must supply
    a callback based on actual authenticated HH evidence, not a CLI flag.
    """

    session: _WritableSession
    approve: Callable[[str], bool] | None = None
    _last_log: tuple[str, ...] | None = field(default=None, init=False)
    _log_observed: bool = field(default=False, init=False)
    _sent: bool = field(default=False, init=False)
    _write_pending: bool = field(default=False, init=False)

    def read(
        self, *, spreadsheet_id: str, range_a1: str,
        value_render_option: str,
    ) -> Sequence[Sequence[object]]:
        values = P7GoogleReadOnlyPort(self.session).read(
            spreadsheet_id=spreadsheet_id,
            range_a1=range_a1, value_render_option=value_render_option,
        )
        if (self._last_log is not None
            and range_a1 == "ApplicationLog!A2:I1000"
            and value_render_option == "FORMATTED_VALUE"):
            matches = [row for row in values if row and row[0] == self._last_log[0]]
            # Google values.get drops trailing empty cells. The canonical
            # ninth field (supersedes) is empty; never ignore nonempty fields.
            if len(matches) == 1 and len(matches[0]) in (8, 9):
                actual = list(matches[0])
                if len(actual) == 8 and self._last_log[8] == "":
                    actual.append("")
                if len(actual) == 9 and all(
                    str(actual[i]) == self._last_log[i] for i in range(9)
                ):
                    self._log_observed = True
        return values

    def batch_update(
        self, *, spreadsheet_id: str, requests: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]:
        if spreadsheet_id != SPREADSHEET_ID:
            raise P7GoogleWriteError("P7_GOOGLE_WORKBOOK_OUTSIDE_SCOPE")
        kind, marker = _classify(requests)
        if self._write_pending:
            raise P7GoogleWriteError("P7_GOOGLE_AMBIGUOUS_WRITE_STOP")
        try:
            approved = self.approve is not None and self.approve(kind) is True
        except Exception:
            raise P7GoogleWriteError("P7_GOOGLE_TRUSTED_WRITE_GATE_REJECTED") from None
        if not approved:
            raise P7GoogleWriteError("P7_GOOGLE_TRUSTED_WRITE_GATE_MISSING")
        if kind == "PREPARE_HST" and self._last_log is not None:
            raise P7GoogleWriteError("P7_GOOGLE_PREPARE_AFTER_LOG_STOP")
        if kind == "APPEND_CONFIRMED_LOG" and self._last_log is not None:
            raise P7GoogleWriteError("P7_GOOGLE_DUPLICATE_LOG_STOP")
        if kind == "MARK_SENT_UVW":
            if (self._last_log is None or self._log_observed is not True
                or self._sent or marker != self._last_log[0]):
                raise P7GoogleWriteError("P7_GOOGLE_LOG_FIRST_REQUIRED")
        # Reserve before POST; if it times out or is ambiguous, do not retry.
        self._write_pending = True
        try:
            response = self.session.post(_API, json={"requests": list(requests)}, timeout=20.0)
        except Exception:
            raise P7GoogleWriteError("P7_GOOGLE_WRITE_OUTCOME_UNKNOWN_STOP") from None
        if getattr(response, "status_code", None) != 200:
            raise P7GoogleWriteError("P7_GOOGLE_WRITE_HTTP_UNCONFIRMED_STOP")
        try:
            body = response.json()
        except (ValueError, TypeError):
            raise P7GoogleWriteError("P7_GOOGLE_WRITE_RESPONSE_INVALID_STOP") from None
        if (not isinstance(body, dict)
            or not isinstance(body.get("replies"), list)
            or len(body["replies"]) != len(requests)):
            raise P7GoogleWriteError("P7_GOOGLE_WRITE_RESPONSE_UNCONFIRMED_STOP")
        self._write_pending = False
        if kind == "APPEND_CONFIRMED_LOG":
            self._last_log = marker  # exact 9-field content
            self._log_observed = False
        elif kind == "MARK_SENT_UVW":
            self._sent = True
        return body
