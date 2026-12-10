"""P7 post-crash reconciliation audit: READ-ONLY, never retries HH or Sheets.

A durable dispatch-intent is a *no-retry warning*, not a confirmed HH receipt.
The report can classify Google Sheets state; it can never grant write authority.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from .semantic_p7_sheets_host import ConnectedP7Sheets, _cell, _vacancy_id

_OPP = re.compile(r"OPP-[0-9]{4,}")
_SUB = re.compile(r"SUB-[0-9]{4,}")
_V2 = re.compile(
    r"resume-snapshot:v2:(OPP-[0-9]{4,}):RSNAP2-[a-f0-9]{64}:sha256:[a-f0-9]{64}"
)
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
_NOTE = re.compile(
    r"vacancy_id=([1-9][0-9]{5,15}); cover_sha256=(sha256:[a-f0-9]{64}); no_retry=true"
)
_INTENT_KEYS = frozenset({
    "schema_version", "opportunity_id", "vacancy_id", "submission_id",
    "snapshot_reference", "hh_resume_fingerprint", "cover_sha256",
    "irreversible_dispatch_or_unknown_after_crash", "created_at",
})
_SHEET_DAY = ZoneInfo("Europe/Moscow")


class P7RecoveryAuditStop(RuntimeError):
    """Stable sanitized stop: never includes Sheet contents or OAuth material."""


class _ReadOnlyPort(Protocol):
    def read(self, *, spreadsheet_id: str, range_a1: str,
             value_render_option: str) -> Sequence[Sequence[object]]: ...


def _read_json_regular(path: Path) -> dict[str, object]:
    if path.is_symlink() or not path.is_file():
        raise P7RecoveryAuditStop("P7_RECOVERY_INTENT_OR_CLAIM_UNSAFE")
    if path.stat().st_size > 16384:
        raise P7RecoveryAuditStop("P7_RECOVERY_INTENT_OR_CLAIM_UNSAFE")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise P7RecoveryAuditStop("P7_RECOVERY_INTENT_OR_CLAIM_INVALID") from exc
    if not isinstance(data, dict):
        raise P7RecoveryAuditStop("P7_RECOVERY_INTENT_OR_CLAIM_INVALID")
    return data


def _intent(state_root: Path, opp: str) -> dict[str, object]:
    if not _OPP.fullmatch(opp):
        raise P7RecoveryAuditStop("P7_RECOVERY_OPP_INVALID")
    if state_root.is_symlink() or not state_root.is_dir():
        raise P7RecoveryAuditStop("P7_RECOVERY_ROOT_INVALID")
    folder = state_root / opp
    claim_dir = state_root / "submission-claims"
    if folder.is_symlink() or claim_dir.is_symlink():
        raise P7RecoveryAuditStop("P7_RECOVERY_INTENT_OR_CLAIM_UNSAFE")
    record = _read_json_regular(folder / "dispatch-intent.json")
    if set(record) != _INTENT_KEYS or type(record["schema_version"]) is not int:
        raise P7RecoveryAuditStop("P7_RECOVERY_INTENT_SCHEMA_INVALID")
    sub, ref, vacancy = (record.get(k) for k in (
        "submission_id", "snapshot_reference", "vacancy_id"))
    if (record["schema_version"] != 1 or record["opportunity_id"] != opp
        or not isinstance(sub, str) or not _SUB.fullmatch(sub)
        or not isinstance(ref, str) or not _V2.fullmatch(ref)
        or _V2.fullmatch(ref).group(1) != opp
        or not isinstance(vacancy, str)
        or not re.fullmatch(r"[1-9][0-9]{5,15}", vacancy)
        or record["irreversible_dispatch_or_unknown_after_crash"] is not True
        or not isinstance(record["hh_resume_fingerprint"], str)
        or not _DIGEST.fullmatch(record["hh_resume_fingerprint"])
        or not isinstance(record["cover_sha256"], str)
        or not _DIGEST.fullmatch(record["cover_sha256"])):
        raise P7RecoveryAuditStop("P7_RECOVERY_INTENT_SCHEMA_INVALID")
    try:
        instant = datetime.fromisoformat(str(record["created_at"]).replace("Z", "+00:00"))
        if instant.utcoffset() is None:
            raise ValueError("naive")
    except (ValueError, TypeError) as exc:
        raise P7RecoveryAuditStop("P7_RECOVERY_INTENT_TIMESTAMP_INVALID") from exc
    claim = _read_json_regular(claim_dir / f"{sub}.json")
    if claim != record:
        raise P7RecoveryAuditStop("P7_RECOVERY_CLAIM_MISMATCH")
    return record


def _log_row_matches(row: Sequence[object], record: Mapping[str, object]) -> str:
    if len(row) < 8 or len(row) > 9:
        raise P7RecoveryAuditStop("P7_RECOVERY_LOG_SCHEMA_DRIFT")
    data = tuple(_cell(row, i) for i in range(9))
    sub, opp, timestamp, channel, reference, cover, note, basis, extra = data
    if (sub != record["submission_id"] or opp != record["opportunity_id"]
        or reference != record["snapshot_reference"]
        or channel != "HEADHUNTER" or basis != "CONFIRMED_EXACT" or extra
        or "sha256:" + hashlib.sha256(cover.encode("utf-8")).hexdigest()
            != record["cover_sha256"]):
        raise P7RecoveryAuditStop("P7_RECOVERY_LOG_IDENTITY_DRIFT")
    note_match = _NOTE.fullmatch(note)
    if (not note_match or note_match.group(1) != record["vacancy_id"]
        or note_match.group(2) != record["cover_sha256"]):
        raise P7RecoveryAuditStop("P7_RECOVERY_LOG_RECEIPT_DRIFT")
    try:
        stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if stamp.utcoffset() is None:
            raise ValueError("naive")
    except ValueError as exc:
        raise P7RecoveryAuditStop("P7_RECOVERY_LOG_TIMESTAMP_INVALID") from exc
    return timestamp


def audit_recovery_readonly(
    *, state_root: Path, opportunity_id: str, port: _ReadOnlyPort,
) -> str:
    """Classify durable intent vs live Sheets; never infer an HH submission.

    No code path calls batch_update, session.post, NativeP7HH, or a writer.
    An intent alone is explicitly NOT an HH confirmation.
    """
    record = _intent(state_root, opportunity_id)
    if (opportunity_id == "OPP-0064"
        or record["submission_id"] in {"SUB-0022", "SUB-0023"}):
        raise P7RecoveryAuditStop("P7_RECOVERY_HISTORICAL_IMMUTABLE")
    sheets = ConnectedP7Sheets(port)
    index, row = sheets._locate(opportunity_id)
    if _vacancy_id(_cell(row, 6)) != record["vacancy_id"]:
        raise P7RecoveryAuditStop("P7_RECOVERY_PIPELINE_TARGET_DRIFT")
    formula = sheets._read(f"Pipeline!Q{index}:Q{index}", "FORMULA")
    if (len(formula) != 1 or not _cell(formula[0], 0).startswith("=IF(")
        or f"Y{index}" not in _cell(formula[0], 0)):
        raise P7RecoveryAuditStop("P7_RECOVERY_Q_FORMULA_DRIFT")
    matches = [r for r in sheets._log() if (
        _cell(r, 0) == record["submission_id"]
        or _cell(r, 1) == opportunity_id
    )]
    if len(matches) > 1:
        raise P7RecoveryAuditStop("P7_RECOVERY_DUPLICATE_LOG_STOP")
    stage, sent_date, next_action = (_cell(row, j) for j in (20, 21, 22))
    if not matches:
        if stage == "Отклик отправлен" or sent_date or "SUB-" in next_action:
            raise P7RecoveryAuditStop("P7_RECOVERY_SENT_WITHOUT_LOG_STOP")
        return "P7_RECOVERY_INTENT_PRESENT_HH_OUTCOME_UNKNOWN_NO_RETRY"
    timestamp = _log_row_matches(matches[0], record)
    if stage in ("", "К отклику") and not sent_date:
        return "P7_RECOVERY_LOG_PRESENT_PIPELINE_PENDING_MANUAL_REVIEW"
    if stage != "Отклик отправлен" or next_action != (
        f"Ожидать ответа работодателя (HH {record['submission_id']})"
    ):
        raise P7RecoveryAuditStop("P7_RECOVERY_PIPELINE_LOG_DRIFT")
    stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    day = stamp.astimezone(_SHEET_DAY).date()
    expected_serial = (day - date(1899, 12, 30)).days
    numeric = sheets._read(f"Pipeline!V{index}:V{index}", "UNFORMATTED_VALUE")
    effective = sheets._read(f"Pipeline!Q{index}:Q{index}")
    if (len(numeric) != 1 or len(numeric[0]) != 1
        or numeric[0][0] != expected_serial
        or sent_date != day.strftime("%d.%m.%Y")
        or len(effective) != 1 or _cell(effective[0], 0) != "История"):
        raise P7RecoveryAuditStop("P7_RECOVERY_PIPELINE_LOG_READBACK_DRIFT")
    return "P7_RECOVERY_SHEETS_CONSISTENT_HH_RECEIPT_NOT_REATTESTED"


def main(argv: Sequence[str] | None = None) -> int:
    """One-item diagnostic; the output is not write/send authority."""
    import argparse

    parser = argparse.ArgumentParser(description="Read-only P7 crash reconciliation")
    parser.add_argument("--state-root", required=True, type=Path)
    parser.add_argument("--opportunity-id", required=True)
    args = parser.parse_args(argv)
    try:
        from .semantic_p7_google_desktop import _private_state_dir, verified_session
        from .semantic_p7_google_readonly import P7GoogleReadOnlyPort
        from .semantic_p7_windows_consent import _interactive_windows_session
        name, session_id = _interactive_windows_session()
        if not name or type(session_id) is not int or session_id < 0:
            raise P7RecoveryAuditStop("P7_LOCAL_WINDOWS_SESSION_UNVERIFIED")
        state = _private_state_dir()
        session, _creds, _store = verified_session(
            state=state, client_config=state / "client_oauth_desktop.json")
        result = audit_recovery_readonly(
            state_root=args.state_root, opportunity_id=args.opportunity_id,
            port=P7GoogleReadOnlyPort(session),
        )
        print(result)
        print("P7_RECOVERY_READONLY_NO_SEND_NO_SHEETS_WRITE")
        return 0
    except Exception as exc:
        # No OAuth, Sheets, or HH content should be printed on any failure.
        code = str(exc) if isinstance(exc, P7RecoveryAuditStop) else "P7_RECOVERY_UNVERIFIED_STOP"
        print(f"P7_RECOVERY_BLOCKED: {code}", file=sys.stderr)
        print("P7_RECOVERY_READONLY_NO_SEND_NO_SHEETS_WRITE")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
