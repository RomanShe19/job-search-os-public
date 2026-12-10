"""P7 connected-Sheets post-confirmation adapter.

No credentials, HTTP client, HH submit, or user authority. This adapter may be
called only by the trusted coordinator AFTER an authenticated HH confirmation.
ApplicationLog must read back exactly once before Pipeline U/V/W is changed.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from jobsync_quality.application_state import SubmissionRow, validate_application_log
from jobsync_quality.contracts import QualityContractError
from typing import Mapping, Sequence
from urllib.parse import urlparse

from .semantic_authorized_submit import ApprovedTarget, P7Stop
from .semantic_sheets_host import ConnectedSheetsPort, PIPELINE_SHEET_ID, SPREADSHEET_ID

_LOG_SHEET_ID = 1621650586
_SENT_STAGE = "Отклик отправлен"
_SHEET_TIMEZONE = ZoneInfo("Europe/Moscow")
_OPP = re.compile(r"OPP-[0-9]{4,}")
_SUB = re.compile(r"SUB-[0-9]{4,}")
_SNAPSHOT = re.compile(r"resume-snapshot:v2:OPP-[0-9]{4,}:RSNAP2-[a-f0-9]{64}:sha256:[a-f0-9]{64}")


def _cell(row: Sequence[object], idx: int) -> str:
    value = row[idx] if idx < len(row) else ""
    return "" if value is None else str(value)


def _vacancy_id(url: str) -> str:
    parsed = urlparse(url)
    match = re.fullmatch(r"/vacancy/([1-9][0-9]{5,15})/?", parsed.path)
    if (parsed.scheme != "https" or parsed.hostname != "hh.ru"
        or parsed.username or parsed.password or parsed.fragment or not match):
        raise P7Stop("P7_PIPELINE_HH_VACANCY_URL_INVALID")
    return match.group(1)


@dataclass(slots=True)
class ConnectedP7Sheets:
    port: ConnectedSheetsPort
    snapshot_resolver: object | None = None
    max_sheet_row: int = 996
    _pending_log: dict[str, tuple[str, ...]] = field(default_factory=dict, init=False)
    _pending_sent: dict[str, tuple[int, int, str]] = field(default_factory=dict, init=False)

    def _read(self, sheet_range: str, render: str = "FORMATTED_VALUE") -> list[list[object]]:
        values = self.port.read(spreadsheet_id=SPREADSHEET_ID,
                                range_a1=sheet_range, value_render_option=render)
        if not isinstance(values, (list, tuple)) or any(not isinstance(row, (list, tuple)) for row in values):
            raise P7Stop("P7_SHEETS_READ_INVALID")
        return [list(row) for row in values]

    def _locate(self, opp: str) -> tuple[int, list[object]]:
        if not _OPP.fullmatch(opp):
            raise P7Stop("P7_OPP_ID_INVALID")
        found = [i + 2 for i, row in enumerate(self._read(f"Pipeline!Y2:Y{self.max_sheet_row}"))
                 if len(row) == 1 and row[0] == opp]
        if len(found) != 1:
            raise P7Stop("P7_PIPELINE_OPP_NOT_UNIQUE")
        index = found[0]
        rows = self._read(f"Pipeline!A{index}:AM{index}")
        if len(rows) != 1 or _cell(rows[0], 24) != opp:
            raise P7Stop("P7_PIPELINE_ROW_UNREADABLE")
        if _cell(rows[0], 38).upper() not in ("", "FALSE"):
            raise P7Stop("P7_PIPELINE_CRITICAL_UNKNOWN")
        return index, rows[0]

    @staticmethod
    def _exact_target(row: Sequence[object], target: ApprovedTarget) -> bool:
        return (_cell(row, 1) == target.company
                and _cell(row, 2) == target.vacancy_title
                and _vacancy_id(_cell(row, 6)) == target.vacancy_id)

    def current_pipeline(self, opp: str) -> list[Mapping[str, object]]:
        index, row = self._locate(opp)
        return [{
            "opportunity_id": opp,
            "company": _cell(row, 1), "title": _cell(row, 2),
            "vacancy_id": _vacancy_id(_cell(row, 6)),
            "stage": _cell(row, 20), "sent_date": _cell(row, 21),
            "sheet_row": index,
        }]

    def _log(self) -> list[list[object]]:
        return self._read("ApplicationLog!A2:I1000")

    def applicationlog_contains(self, opp: str) -> bool:
        if not _OPP.fullmatch(opp):
            raise P7Stop("P7_OPP_ID_INVALID")
        return any(_cell(row, 1) == opp for row in self._log())

    def append_confirmed_log(
        self, target: ApprovedTarget, submission_id: str,
        reference: str, cover: str,
    ) -> None:
        target.validate()
        if not _SUB.fullmatch(submission_id) or not _SNAPSHOT.fullmatch(reference):
            raise P7Stop("P7_LOG_SUBMISSION_OR_V2_REFERENCE_INVALID")
        if reference.split(":")[2] != target.opportunity_id:
            raise P7Stop("P7_LOG_CROSS_OPP_SNAPSHOT")
        if not isinstance(cover, str) or not 1 <= len(cover) <= 4500:
            raise P7Stop("P7_LOG_COVER_INVALID")
        if target.opportunity_id in self._pending_log:
            raise P7Stop("P7_LOG_SECOND_APPEND_REFUSED")
        history = self._log()
        if (any(_cell(row, 1) == target.opportunity_id
                or _cell(row, 0) == submission_id for row in history)
            or sum(bool(_cell(row, 0)) for row in history) >= 999):
            raise P7Stop("P7_LOG_HISTORY_DUPLICATE_OR_FULL")
        _, pipeline = self._locate(target.opportunity_id)
        if (not self._exact_target(pipeline, target)
            or _cell(pipeline, 20) not in ("", "К отклику")
            or _cell(pipeline, 21)):
            raise P7Stop("P7_LOG_PIPELINE_PRECOMMIT_DRIFT")
        content = (
            submission_id, target.opportunity_id,
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "HEADHUNTER", reference, cover,
            f"vacancy_id={target.vacancy_id}; cover_sha256=sha256:{hashlib.sha256(cover.encode('utf-8')).hexdigest()}; no_retry=true",
            "CONFIRMED_EXACT", "",
        )
        # Require the canonical complete-row validator and the real v2 resolver.
        # Historical noncanonical rows remain untouched, for explicit review.
        if self.snapshot_resolver is None:
            raise P7Stop("P7_LOG_V2_RESOLVER_MISSING")
        try:
            validate_application_log(
                [SubmissionRow(*content)],
                resume_version_resolver=self.snapshot_resolver,
            )
        except QualityContractError as exc:
            raise P7Stop("P7_LOG_CANONICAL_PREAPPEND_REJECTED") from exc
        # Sheets appendCells appends, rather than overwriting a guessed row.
        self.port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=[{
            "appendCells": {
                "sheetId": _LOG_SHEET_ID,
                "rows": [{"values": [
                    {"userEnteredValue": {"stringValue": value}} for value in content
                ]}],
                "fields": "userEnteredValue",
            }
        }])
        self._pending_log[target.opportunity_id] = content

    def readback_log(
        self, target: ApprovedTarget, submission_id: str,
        reference: str, cover: str,
    ) -> bool:
        expected = self._pending_log.get(target.opportunity_id)
        if (expected is None or expected[0] != submission_id
            or expected[4] != reference or expected[5] != cover):
            return False
        matched = [row for row in self._log()
                   if _cell(row, 0) == submission_id
                   or _cell(row, 1) == target.opportunity_id]
        if (len(matched) != 1 or self.snapshot_resolver is None
            or any(_cell(matched[0], i) != value for i, value in enumerate(expected))):
            return False
        try:
            actual = SubmissionRow(*(_cell(matched[0], i) for i in range(9)))
            validate_application_log(
                [actual], resume_version_resolver=self.snapshot_resolver,
            )
        except QualityContractError:
            return False
        return True

    def mark_sent_pipeline(self, target: ApprovedTarget, submitted_at: str) -> None:
        if target.opportunity_id in self._pending_sent:
            raise P7Stop("P7_PIPELINE_SECOND_SENT_WRITE_REFUSED")
        log = self._pending_log.get(target.opportunity_id)
        if log is None or not self.readback_log(target, log[0], log[4], log[5]):
            raise P7Stop("P7_PIPELINE_LOG_READBACK_REQUIRED")
        try:
            instant = datetime.fromisoformat(submitted_at.replace("Z", "+00:00"))
            if instant.tzinfo is None:
                raise ValueError("timezone")
            d = instant.astimezone(_SHEET_TIMEZONE).date()
        except (ValueError, AttributeError) as exc:
            raise P7Stop("P7_PIPELINE_SENT_TIMESTAMP_INVALID") from exc
        index, row = self._locate(target.opportunity_id)
        if (not self._exact_target(row, target)
            or _cell(row, 20) not in ("", "К отклику") or _cell(row, 21)):
            raise P7Stop("P7_PIPELINE_SENT_PRECOMMIT_DRIFT")
        q = self._read(f"Pipeline!Q{index}:Q{index}", "FORMULA")
        if len(q) != 1 or not _cell(q[0], 0).startswith("=IF(") or f"Y{index}" not in _cell(q[0], 0):
            raise P7Stop("P7_PIPELINE_Q_FORMULA_UNPROVEN")
        if _cell(row, 16) != "Готова":
            raise P7Stop("P7_PIPELINE_Q_NOT_READY")
        serial = (d - date(1899, 12, 30)).days
        next_action = f"Ожидать ответа работодателя (HH {log[0]})"
        # Only U/V/W; Q stays entirely formula-owned.
        self.port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=[{
            "updateCells": {
                "start": {"sheetId": PIPELINE_SHEET_ID,
                          "rowIndex": index - 1, "columnIndex": 20},
                "rows": [{"values": [
                    {"userEnteredValue": {"stringValue": _SENT_STAGE}},
                    {"userEnteredValue": {"numberValue": serial}},
                    {"userEnteredValue": {"stringValue": next_action}},
                ]}],
                "fields": "userEnteredValue",
            }
        }])
        self._pending_sent[target.opportunity_id] = (index, serial, next_action)

    def readback_pipeline(self, target: ApprovedTarget, submitted_at: str) -> bool:
        receipt = self._pending_sent.get(target.opportunity_id)
        if receipt is None:
            return False
        index, serial, next_action = receipt
        check_index, row = self._locate(target.opportunity_id)
        if check_index != index or not self._exact_target(row, target):
            return False
        log = self._pending_log.get(target.opportunity_id)
        if log is None:
            return False
        try:
            instant = datetime.fromisoformat(submitted_at.replace("Z", "+00:00"))
            if instant.tzinfo is None:
                return False
            expected_serial = (instant.astimezone(_SHEET_TIMEZONE).date()
                               - date(1899, 12, 30)).days
        except (ValueError, AttributeError):
            return False
        numeric = self._read(f"Pipeline!V{index}:V{index}", "UNFORMATTED_VALUE")
        return (
            serial == expected_serial
            and _cell(row, 20) == _SENT_STAGE
            and _cell(row, 22) == next_action
            and len(numeric) == 1 and len(numeric[0]) == 1
            and numeric[0][0] == serial
            and self.readback_log(target, log[0], log[4], log[5])
        )
