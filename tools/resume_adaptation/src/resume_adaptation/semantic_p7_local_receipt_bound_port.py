"""Unwired offline-only P7 local Google writer guarded by native HH evidence.

No credential creation, host launcher, consent popup or submit operation exists
here. Only a separately reviewed local trusted runner may bind its existing
ConnectedP7Backend after a real Windows consent and HH native confirmation.
The read-only production preflight remains unchanged.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from .semantic_p7_google_write_transport import (
    P7GoogleWriteError, P7GoogleWriteTransport, _classify, _update,
)
from .semantic_sheets_host import SPREADSHEET_ID

_MOSCOW = ZoneInfo("Europe/Moscow")


class _NativeOwner(Protocol):
    """Backend-owned in-memory results, never accepted from CLI/packet flags."""

    _confirmed_native: Mapping[str, tuple[object, str, str, str]]
    _proof: Mapping[str, object]
    sheets: Any


class P7LocalReceiptBoundPort:
    """Compose a restricted batchUpdate with exact native-confirmed state.

    This is a preparatory integration component, NOT a production runner.
    PREPARE_HST is intentionally excluded; staging uses existing reviewed H/S/T.
    """

    def __init__(self, session: Any) -> None:
        self._owner: _NativeOwner | None = None
        self._scope: str | None = None
        self._writer = P7GoogleWriteTransport(session=session, approve=self._approve)

    def bind_native_owner(self, owner: _NativeOwner) -> None:
        """Bind once, from the trusted runtime that owns native.submit_once()."""
        if self._owner is not None or self._scope is not None:
            raise P7GoogleWriteError("P7_LOCAL_RECEIPT_OWNER_ALREADY_BOUND")
        if not hasattr(owner, "_confirmed_native") or not hasattr(owner, "sheets"):
            raise P7GoogleWriteError("P7_LOCAL_RECEIPT_OWNER_INVALID")
        self._owner = owner

    def _approve(self, operation: str) -> bool:
        # Never accept a caller-supplied True or a packet-derived authorization.
        return self._owner is not None and self._scope == operation

    def read(
        self, *, spreadsheet_id: str, range_a1: str, value_render_option: str,
    ) -> Sequence[Sequence[object]]:
        return self._writer.read(
            spreadsheet_id=spreadsheet_id,
            range_a1=range_a1,
            value_render_option=value_render_option,
        )

    def _receipt(self, opp: str, sub: str, reference: str, cover: str) -> object:
        owner = self._owner
        if owner is None or opp in {"OPP-0064"} or sub in {"SUB-0022", "SUB-0023"}:
            raise P7GoogleWriteError("P7_LOCAL_NATIVE_RECEIPT_REQUIRED")
        native = owner._confirmed_native.get(opp)
        proof = owner._proof.get(opp)
        if native is None or proof is None or len(native) != 4:
            raise P7GoogleWriteError("P7_LOCAL_NATIVE_RECEIPT_REQUIRED")
        target, actual_sub, actual_ref, cover_hash = native
        digest = "sha256:" + hashlib.sha256(cover.encode("utf-8")).hexdigest()
        if (getattr(target, "opportunity_id", None) != opp
            or getattr(target, "vacancy_id", None) is None
            or getattr(target, "company", None) is None
            or getattr(target, "vacancy_title", None) is None
            or (actual_sub, actual_ref, cover_hash) != (sub, reference, digest)
            or getattr(proof, "opportunity_id", None) != opp
            or getattr(proof, "vacancy_id", None) != target.vacancy_id
            or getattr(proof, "company", None) != target.company
            or getattr(proof, "vacancy_title", None) != target.vacancy_title
            or getattr(proof, "cover_sha256", None) != digest):
            raise P7GoogleWriteError("P7_LOCAL_NATIVE_RECEIPT_MISMATCH")
        return target

    def _check_log(self, log: tuple[str, ...]) -> None:
        if len(log) != 9:
            raise P7GoogleWriteError("P7_LOCAL_NATIVE_RECEIPT_REQUIRED")
        sub, opp, _timestamp, _channel, ref, cover, note, _basis, _extra = log
        target = self._receipt(opp, sub, ref, cover)
        if not note.startswith(f"vacancy_id={target.vacancy_id}; "):
            raise P7GoogleWriteError("P7_LOCAL_LOG_VACANCY_MISMATCH")
        if self._owner is None or opp in self._owner.sheets._pending_log:
            raise P7GoogleWriteError("P7_LOCAL_LOG_ALREADY_PENDING")

    def _check_sent(self, sub: str, requests: Sequence[Mapping[str, object]]) -> None:
        if self._owner is None:
            raise P7GoogleWriteError("P7_LOCAL_NATIVE_RECEIPT_REQUIRED")
        found = [opp for opp, receipt in self._owner._confirmed_native.items()
                 if receipt[1] == sub]
        if len(found) != 1:
            raise P7GoogleWriteError("P7_LOCAL_SENT_NATIVE_RECEIPT_NOT_UNIQUE")
        opp = found[0]
        log = self._owner.sheets._pending_log.get(opp)
        if log is None:
            raise P7GoogleWriteError("P7_LOCAL_SENT_LOG_NOT_CONFIRMED")
        target = self._receipt(opp, sub, log[4], log[5])
        if not self._writer._log_observed or self._writer._last_log != log:
            raise P7GoogleWriteError("P7_LOCAL_SENT_READBACK_NOT_PROVEN")
        if self._owner.sheets.readback_log(target, sub, log[4], log[5]) is not True:
            raise P7GoogleWriteError("P7_LOCAL_SENT_READBACK_NOT_PROVEN")
        row, _column, values = _update(requests[0])
        resolved, live_row = self._owner.sheets._locate(opp)
        if (row != resolved - 1
            or not self._owner.sheets._exact_target(live_row, target)):
            raise P7GoogleWriteError("P7_LOCAL_SENT_PIPELINE_TARGET_DRIFT")
        try:
            stamp = datetime.fromisoformat(log[2].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("timestamp timezone")
            expected = (stamp.astimezone(_MOSCOW).date() - date(1899, 12, 30)).days
        except (ValueError, TypeError) as exc:
            raise P7GoogleWriteError("P7_LOCAL_SENT_LOG_DATE_INVALID") from exc
        serial = values[1]["userEnteredValue"]["numberValue"]
        if serial != expected:
            raise P7GoogleWriteError("P7_LOCAL_SENT_LOG_DATE_DRIFT")

    def batch_update(
        self, *, spreadsheet_id: str, requests: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]:
        if spreadsheet_id != SPREADSHEET_ID:
            raise P7GoogleWriteError("P7_GOOGLE_WORKBOOK_OUTSIDE_SCOPE")
        if self._scope is not None:
            raise P7GoogleWriteError("P7_LOCAL_NESTED_WRITE_FORBIDDEN")
        operation, marker = _classify(requests)
        if operation == "PREPARE_HST":
            raise P7GoogleWriteError("P7_LOCAL_PREPARE_NOT_AUTHORIZED")
        if operation == "APPEND_CONFIRMED_LOG":
            self._check_log(marker)
        elif operation == "MARK_SENT_UVW":
            self._check_sent(marker, requests)
        else:
            raise P7GoogleWriteError("P7_LOCAL_WRITE_OPERATION_FORBIDDEN")
        self._scope = operation
        try:
            return self._writer.batch_update(
                spreadsheet_id=spreadsheet_id, requests=requests,
            )
        finally:
            self._scope = None
