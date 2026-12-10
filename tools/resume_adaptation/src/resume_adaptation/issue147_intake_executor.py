"""Fail-closed Action 1 new-OPP Sheets intake executor.

Only injected ports are used; this module never discovers credentials or performs
network access itself. The provider must be the authorized Sheets owner. Because
Google Sheets has no compare-and-swap, callers must explicitly accept single-writer
operation. No preparation, readiness promotion, ApplicationLog, or HH calls exist.
"""
from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from typing import Protocol

from .issue147_intake_plan import IntakePlanError, IntakeProposal, build_intake_plan
from .semantic_sheets_host import SPREADSHEET_ID

PIPELINE_HEADERS = (
    "ID пакета", "Компания", "Вакансия", "Карьерный трек", "Источник", "Класс источника",
    "Ссылка на вакансию", "Дата проверки", "География / формат", "География подходит",
    "Работа из России", "Статус вакансии", "В рамках поиска", "Допуск",
    "Решение по соответствию", "Проверка дубля", "Готовность", "Адаптация резюме",
    "Резюме / версия", "Сопроводительное письмо", "Этап", "Дата отклика",
    "Следующее действие / результат", "Заметки", "Opportunity ID", "Приоритет",
    "Последнее касание", "Срок следующего действия", "Ближайшее интервью",
    "Дата обнаружения", "Дата ответа", "Дата HR", "Дата интервью с руководителем",
    "Дата финала", "Дата оффера", "Дата закрытия", "Outcome", "Причина закрытия",
    "Критическое неизвестное", "Ссылка на разбор",
)
APPLICATION_LOG_HEADERS = (
    "submission_id", "opportunity_id", "submitted_at", "channel", "resume_version",
    "cover_payload", "extra_payload", "capture_basis", "supersedes_submission_id",
)
MAX_ROW = 1000
MAX_BATCH = 10
_ALLOWED_COLUMNS = frozenset({0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13,
                              14, 15, 17, 20, 22, 23, 24, 25, 29, 38, 39})
_PROTECTED = frozenset({16, 18, 19, 21, 26, 27, 28, *range(30, 38)})
_lock = threading.RLock()


class IntakeExecutorError(RuntimeError):
    """Sanitized fail-closed intake error."""


class SheetsPort(Protocol):
    def read(self, *, spreadsheet_id: str, range_a1: str,
             value_render_option: str) -> Sequence[Sequence[object]]: ...
    def batch_update(self, *, spreadsheet_id: str,
                     requests: Sequence[Mapping[str, object]]) -> Mapping[str, object]: ...


@dataclass(frozen=True, slots=True)
class ApprovedIntake:
    proposal: IntakeProposal
    evidence: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class IntakeReceipt:
    state: str
    opportunity_ids: tuple[str, ...]
    rows: tuple[int, ...]
    target_values: tuple[tuple[tuple[int, object], ...], ...] = ()


def _text(row: Sequence[object], index: int) -> str:
    return "" if index >= len(row) or row[index] is None else str(row[index]).strip()


def _has_non_q_content(row: Sequence[object]) -> bool:
    """Treat only the exact AM checkbox default False as blank-like."""
    return any(
        _text(row, c) and not (c == 38 and row[c] is False)
        for c in range(40) if c != 16
    )


def _pad(row: Sequence[object], size: int) -> list[object]:
    return list(row[:size]) + [""] * max(0, size - len(row))


def _canonical_rows(rows: Sequence[Sequence[object]], size: int) -> list[list[object]]:
    return [_pad(row, size) for row in rows]


def _same_pipeline_content(expected: list[list[object]], observed: list[list[object]]) -> bool:
    # Q is derived and can recalculate after a verified write. Trailing empty
    # rows can be omitted by the provider, so compare their logical cell values.
    return all(
        type(left) is type(right) and left == right
        for wanted, actual in zip_longest(expected, observed, fillvalue=[""] * 40)
        for column, (left, right) in enumerate(zip(wanted, actual))
        if column != 16
    )


def _hh_id(url: str) -> str | None:
    import re
    from urllib.parse import urlsplit
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in {"hh.ru", "www.hh.ru"}:
            return None
        match = re.fullmatch(r"/vacancy/([0-9]+)", parsed.path)
        return match.group(1) if match else None
    except ValueError:
        return None


def _validate_approval(item: ApprovedIntake) -> None:
    p, e = item.proposal, item.evidence
    required = {"decision", "vacancy_id", "source_sha256", "fit", "wfr_status",
                "critical_unknown", "approved"}
    if (not isinstance(e, Mapping) or not required.issubset(e)
        or e.get("approved") is not True or e.get("decision") not in {"APPLY", "STRETCH"}
        or e.get("vacancy_id") != p.vacancy_id or e.get("source_sha256") != p.source_sha256
        or e.get("fit") != p.fit or e.get("wfr_status") != p.wfr_status
        or e.get("critical_unknown") is not False):
        raise IntakeExecutorError("UPSTREAM_APPROVED_EVIDENCE_MISSING_OR_MISMATCHED")
    if e.get("decision") != p.fit:
        raise IntakeExecutorError("UPSTREAM_FIT_DECISION_MISMATCH")


class Issue147IntakeExecutor:
    """Bounded serialized executor over the existing authorized Sheets port."""

    def __init__(self, port: SheetsPort, *, accepted_single_writer: bool = False,
                 max_row: int = MAX_ROW):
        if accepted_single_writer is not True:
            raise IntakeExecutorError("SINGLE_WRITER_ACCEPTANCE_REQUIRED_NO_PROVIDER_CAS")
        if type(max_row) is not int or not 2 <= max_row <= MAX_ROW:
            raise IntakeExecutorError("SHEET_ROW_BOUND_INVALID")
        self.port, self.max_row = port, max_row
        self._uncertain = False

    def _read(self, tab: str, cells: str, render: str = "UNFORMATTED_VALUE") -> list[list[object]]:
        if tab not in {"Pipeline", "ApplicationLog", "SmokeTest v2.1"}:
            raise IntakeExecutorError("SHEET_OUTSIDE_SCOPE")
        try:
            value = self.port.read(spreadsheet_id=SPREADSHEET_ID,
                                   range_a1=f"{tab}!{cells}", value_render_option=render)
        except Exception:
            raise IntakeExecutorError("SHEETS_PREFLIGHT_READ_FAILED") from None
        if not isinstance(value, (list, tuple)) or any(not isinstance(r, (list, tuple)) for r in value):
            raise IntakeExecutorError("SHEETS_READ_INVALID")
        return [list(r) for r in value]

    def _snapshot(self) -> tuple[list[list[object]], list[list[object]], list[list[object]], list[list[object]]]:
        headers = self._read("Pipeline", "A1:AN1")
        pipeline = self._read("Pipeline", f"A2:AN{self.max_row}")
        history = self._read("ApplicationLog", "A1:I1000")
        smoke = self._read("SmokeTest v2.1", "A40:P49")
        if len(headers) != 1 or len(headers[0]) != 40 or any(not _text(headers[0], i) for i in range(40)):
            raise IntakeExecutorError("PIPELINE_HEADERS_INVALID")
        if len(set(map(str, headers[0]))) != 40:
            raise IntakeExecutorError("PIPELINE_HEADERS_DUPLICATED")
        if tuple(map(str, headers[0])) != PIPELINE_HEADERS:
            raise IntakeExecutorError("PIPELINE_CANONICAL_HEADERS_MISMATCH")
        if not history or tuple(map(str, history[0])) != APPLICATION_LOG_HEADERS:
            raise IntakeExecutorError("APPLICATION_LOG_HEADERS_INVALID")
        if not smoke or any(any("FAIL" == str(c).strip().upper() for c in row) for row in smoke):
            raise IntakeExecutorError("SMOKETEST_FAIL_OR_UNAVAILABLE")
        return headers, pipeline, history, smoke

    def preflight(self) -> None:
        """Perform bounded read-only structural preflight; never issue a probe write."""
        self._snapshot()

    def execute(self, items: Sequence[ApprovedIntake]) -> IntakeReceipt:
        with _lock:
            if self._uncertain:
                raise IntakeExecutorError("UNCERTAIN_PRIOR_WRITE_RECONCILIATION_REQUIRED")
            if not isinstance(items, (list, tuple)) or not items or len(items) > MAX_BATCH:
                raise IntakeExecutorError("BATCH_SIZE_OUTSIDE_BOUNDS")
            if any(not isinstance(item, ApprovedIntake) for item in items):
                raise IntakeExecutorError("EXPLICIT_APPROVED_INTAKE_REQUIRED")
            for item in items:
                _validate_approval(item)
            headers, pipeline, history, smoke = self._snapshot()
            pipeline = _canonical_rows(pipeline, 40)
            planned: list[tuple[ApprovedIntake, int, list[dict[str, object]], str]] = []
            opps: set[str] = set()
            vacancy_ids: set[str] = set()
            for item in items:
                p = item.proposal
                try:
                    build_intake_plan(p, 2)
                except (IntakePlanError, TypeError):
                    raise IntakeExecutorError("INTAKE_PROPOSAL_INVALID") from None
                if p.opportunity_id in opps or p.vacancy_id in vacancy_ids:
                    raise IntakeExecutorError("BATCH_DUPLICATE_IDENTITY")
                opps.add(p.opportunity_id)
                vacancy_ids.add(p.vacancy_id)
                for row in pipeline:
                    if _text(row, 24) == p.opportunity_id:
                        raise IntakeExecutorError("DUPLICATE_OPPORTUNITY_ID")
                    prior_url = _text(row, 6)
                    prior_identity = _hh_id(prior_url)
                    if prior_identity == p.vacancy_id:
                        raise IntakeExecutorError("DUPLICATE_HH_VACANCY_ID")
                    if prior_url and "hh.ru" in prior_url.lower() and prior_identity is None:
                        raise IntakeExecutorError("UNKNOWN_EXISTING_HH_IDENTITY")
                if any(len(r) > 1 and str(r[1]).strip() == p.opportunity_id for r in history[1:]):
                    raise IntakeExecutorError("HISTORICAL_OPPORTUNITY_BLOCK")
            occupied = {i + 2 for i, row in enumerate(pipeline)
                        if _has_non_q_content(row)}
            targets = [r for r in range(2, self.max_row + 1) if r not in occupied]
            if len(targets) < len(items):
                raise IntakeExecutorError("NO_BLANK_USER_OWNED_TARGET_ROW")
            baseline_pipeline, baseline_history, baseline_smoke = pipeline, history, smoke
            for item, rownum in zip(items, targets):
                row = pipeline[rownum - 2] if rownum - 2 < len(pipeline) else []
                q_before = self._read("Pipeline", f"Q{rownum}:Q{rownum}", "FORMULA")
                if _has_non_q_content(row):
                    raise IntakeExecutorError("TARGET_ROW_NOT_BLANK")
                if len(q_before) != 1 or not _text(q_before[0], 0).startswith("="):
                    raise IntakeExecutorError("PROTECTED_Q_NOT_FORMULA")
                plan = build_intake_plan(item.proposal, rownum)
                planned.append((item, rownum, plan, _text(q_before[0], 0)))
            completed: list[int] = []
            verified_values: list[tuple[tuple[int, object], ...]] = []
            for item, rownum, plan, q_formula in planned:
                latest = self._snapshot()
                if latest[0] != headers or latest[2] != baseline_history or latest[3] != baseline_smoke:
                    raise IntakeExecutorError("STALE_SNAPSHOT_BEFORE_WRITE")
                current_pipeline = _canonical_rows(latest[1], 40)
                if current_pipeline != baseline_pipeline:
                    raise IntakeExecutorError("STALE_SNAPSHOT_BEFORE_WRITE")
                before_all = self._read("Pipeline", f"A{rownum}:AN{rownum}", "FORMULA")
                if len(before_all) != 1:
                    raise IntakeExecutorError("STALE_SNAPSHOT_BEFORE_WRITE")
                before_row = _pad(before_all[0], 40)
                before_history = self._read("ApplicationLog", "A1:I1000")
                if (_has_non_q_content(before_row) or _text(before_row, 16) != q_formula
                    or before_history != baseline_history):
                    raise IntakeExecutorError("STALE_SNAPSHOT_BEFORE_WRITE")
                request_cells = []
                intended = {}
                for request in plan:
                    u = request["updateCells"]
                    col = u["range"]["startColumnIndex"]
                    if col not in _ALLOWED_COLUMNS or col in _PROTECTED or col == 16:
                        raise IntakeExecutorError("PLAN_CELL_OUTSIDE_INTAKE_SCOPE")
                    intended[col] = u["rows"][0]["values"][0]["userEnteredValue"]
                    request_cells.append(request)
                if any(c in intended for c in _PROTECTED):
                    raise IntakeExecutorError("PROTECTED_CELL_IN_PLAN")
                try:
                    self.port.batch_update(spreadsheet_id=SPREADSHEET_ID, requests=request_cells)
                except Exception:
                    self._uncertain = True
                    raise IntakeExecutorError("WRITE_OUTCOME_UNKNOWN_RECONCILE_REQUIRED") from None
                completed.append(rownum)
                try:
                    after = self._read("Pipeline", f"A{rownum}:AN{rownum}")
                    after_all = self._read("Pipeline", f"A{rownum}:AN{rownum}", "FORMULA")
                    after_history = self._read("ApplicationLog", "A1:I1000")
                    after_smoke = self._read("SmokeTest v2.1", "A40:P49")
                except IntakeExecutorError:
                    self._uncertain = True
                    raise IntakeExecutorError("READBACK_UNCERTAIN_RECONCILE_REQUIRED") from None
                if len(after) != 1:
                    self._uncertain = True
                    raise IntakeExecutorError("READBACK_MISSING_RECONCILE_REQUIRED")
                after[0] = _pad(after[0], 40)
                after_all = [_pad(after_all[0], 40)] if after_all else []
                for col, value in intended.items():
                    expected = next(iter(value.values()))
                    observed = after[0][col]
                    if type(expected) is bool:
                        matches = observed is expected
                    else:
                        matches = str(observed) == str(expected)
                    if not matches:
                        self._uncertain = True
                        raise IntakeExecutorError("READBACK_MISMATCH_RECONCILE_REQUIRED")
                if (_text(after[0], 24) != item.proposal.opportunity_id
                    or _text(after[0], 6) != item.proposal.exact_hh_url
                    or not after_all
                    or any(before_row[c] != after_all[0][c]
                           for c in range(40) if c not in intended)
                    or before_history != after_history
                    or not after_smoke
                    or any(any("FAIL" == str(c).strip().upper() for c in r) for r in after_smoke)):
                    self._uncertain = True
                    raise IntakeExecutorError("PROTECTED_OR_SMOKE_READBACK_DRIFT_RECONCILE_REQUIRED")
                # The next baseline must contain only this executor's verified
                # write. Do not accept intervening edits as part of the batch.
                expected_pipeline = baseline_pipeline.copy()
                expected_pipeline.extend([[""] * 40] * max(0, rownum - 1 - len(expected_pipeline)))
                expected_pipeline[rownum - 2] = after[0]
                try:
                    accepted_snapshot = self._snapshot()
                except IntakeExecutorError:
                    self._uncertain = True
                    raise IntakeExecutorError("READBACK_BASELINE_UNCONFIRMED_RECONCILE_REQUIRED") from None
                accepted_pipeline = _canonical_rows(accepted_snapshot[1], 40)
                if (accepted_snapshot[0] != headers or accepted_snapshot[2] != before_history
                    or not _same_pipeline_content(expected_pipeline, accepted_pipeline)):
                    self._uncertain = True
                    raise IntakeExecutorError("READBACK_BASELINE_UNCONFIRMED_RECONCILE_REQUIRED")
                baseline_pipeline = accepted_pipeline
                baseline_history = accepted_snapshot[2]
                baseline_smoke = accepted_snapshot[3]
                verified_values.append(tuple((col, _text(after[0], col)) for col in sorted(_ALLOWED_COLUMNS)))
            return IntakeReceipt(
                "VERIFIED_WRITE", tuple(i.proposal.opportunity_id for i in items),
                tuple(completed),
                tuple(verified_values),
            )
