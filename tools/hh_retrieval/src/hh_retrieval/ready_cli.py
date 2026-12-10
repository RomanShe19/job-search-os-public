from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Sequence

from .verification_state import (
    VerificationStateError,
    default_verification_root,
    read_pipeline_bytes,
    read_results_bytes,
    read_verification_manifest,
)

_READY_TTL = timedelta(hours=24)
_FUTURE_TOLERANCE = timedelta(minutes=5)
_REQUIRED_FIELDS = (
    "verification_id",
    "vacancy_id",
    "company_name",
    "vacancy_title",
    "exact_url",
    "live_status",
    "verified_at",
    "readiness",
    "fit",
    "cover_letter_draft",
    "final_verifier",
)


class ReadySurfaceError(RuntimeError):
    pass


def load_current_ready_rows(
    verification_root: str | Path | None = None,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, object], ...]:
    """Read validated, still-current READY handoffs without mutating runtime state."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    root = _read_only_root(verification_root)
    if root is None:
        return ()

    runs_root = root / "runs"
    if not runs_root.exists():
        return ()
    if runs_root.is_symlink() or not runs_root.is_dir():
        raise ReadySurfaceError("Verification runs root is unsafe.")

    latest_result: dict[str, tuple[datetime, str, dict[str, object]]] = {}
    ready_handoffs: dict[tuple[str, str], dict[str, object]] = {}

    for child in sorted(runs_root.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir():
            raise ReadySurfaceError("Verification runs contain an unsafe entry.")
        verification_id = child.name
        if not (child / "verification.json").is_file():
            continue
        try:
            manifest = read_verification_manifest(root, verification_id)
        except VerificationStateError as exc:
            raise ReadySurfaceError(
                f"Verification artifact failed integrity validation: {verification_id}."
            ) from exc
        if manifest.get("state") != "COMPLETE":
            continue
        completed_at = _timestamp(manifest.get("completed_at"), label="completed_at")
        _index_results(
            root,
            verification_id=verification_id,
            completed_at=completed_at,
            latest_result=latest_result,
        )
        if manifest.get("pipeline_handoff_ref") is not None:
            _index_handoffs(
                root,
                verification_id=verification_id,
                ready_handoffs=ready_handoffs,
            )

    current_rows: list[tuple[datetime, dict[str, object]]] = []
    for vacancy_id, (_completed_at, verification_id, result_row) in latest_result.items():
        if result_row.get("state") != "READY":
            continue
        handoff = ready_handoffs.get((verification_id, vacancy_id))
        if handoff is None:
            raise ReadySurfaceError("Latest READY result is missing its immutable handoff row.")
        if result_row.get("exact_url") != handoff.get("exact_url"):
            raise ReadySurfaceError("READY result and handoff exact identity disagree.")
        if result_row.get("verified_at") != handoff.get("verified_at"):
            raise ReadySurfaceError("READY result and handoff verification timestamp disagree.")
        verified_at = _timestamp(handoff.get("verified_at"), label="verified_at")
        if verified_at > current + _FUTURE_TOLERANCE or current - verified_at > _READY_TTL:
            continue
        current_rows.append((verified_at, handoff))

    current_rows.sort(
        key=lambda item: (item[0], str(item[1]["vacancy_id"])),
        reverse=True,
    )
    return tuple(dict(row) for _verified_at, row in current_rows)


def _index_results(
    root: Path,
    *,
    verification_id: str,
    completed_at: datetime,
    latest_result: dict[str, tuple[datetime, str, dict[str, object]]],
) -> None:
    try:
        raw = read_results_bytes(root, verification_id).decode("utf-8")
    except (VerificationStateError, UnicodeDecodeError) as exc:
        raise ReadySurfaceError(
            f"Verification results artifact is unreadable: {verification_id}."
        ) from exc
    seen: set[str] = set()
    for line in raw.split("\n"):
        if not line.strip():
            continue
        row = _json_object(line, label="Verification results")
        vacancy_id = _vacancy_id(row.get("vacancy_id"), label="Verification result")
        if vacancy_id in seen:
            raise ReadySurfaceError("Verification results contain duplicate vacancy identity.")
        seen.add(vacancy_id)
        state = row.get("state")
        if not isinstance(state, str) or not state.strip():
            raise ReadySurfaceError("Verification result state is invalid.")
        exact_url = row.get("exact_url")
        if exact_url != f"https://hh.ru/vacancy/{vacancy_id}":
            raise ReadySurfaceError("Verification result exact URL does not match vacancy identity.")
        previous = latest_result.get(vacancy_id)
        ordering = (completed_at, verification_id)
        if previous is None or ordering > (previous[0], previous[1]):
            latest_result[vacancy_id] = (completed_at, verification_id, dict(row))


def _index_handoffs(
    root: Path,
    *,
    verification_id: str,
    ready_handoffs: dict[tuple[str, str], dict[str, object]],
) -> None:
    try:
        raw = read_pipeline_bytes(root, verification_id).decode("utf-8")
    except (VerificationStateError, UnicodeDecodeError) as exc:
        raise ReadySurfaceError(
            f"READY handoff artifact is unreadable: {verification_id}."
        ) from exc
    seen: set[str] = set()
    for line in raw.split("\n"):
        if not line.strip():
            continue
        row = _json_object(line, label="READY handoff")
        _validate_ready_row(row, verification_id=verification_id)
        vacancy_id = str(row["vacancy_id"])
        if vacancy_id in seen:
            raise ReadySurfaceError("READY handoff contains duplicate vacancy identity.")
        seen.add(vacancy_id)
        ready_handoffs[(verification_id, vacancy_id)] = dict(row)


def _json_object(line: str, *, label: str) -> dict[str, object]:
    try:
        row = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ReadySurfaceError(f"{label} artifact contains malformed JSONL.") from exc
    if not isinstance(row, dict):
        raise ReadySurfaceError(f"{label} row must be an object.")
    return row


def _read_only_root(verification_root: str | Path | None) -> Path | None:
    try:
        candidate = Path(verification_root or default_verification_root()).expanduser()
    except VerificationStateError as exc:
        raise ReadySurfaceError(str(exc)) from exc
    if not candidate.exists():
        return None
    if candidate.is_symlink() or not candidate.is_dir():
        raise ReadySurfaceError("Verification runtime root is unsafe.")
    try:
        return candidate.resolve(strict=True)
    except OSError as exc:
        raise ReadySurfaceError("Verification runtime root cannot be resolved safely.") from exc


def _validate_ready_row(row: dict[str, object], *, verification_id: str) -> None:
    for field in _REQUIRED_FIELDS:
        if field not in row:
            raise ReadySurfaceError(f"READY handoff row is missing required field: {field}.")
    if row.get("verification_id") != verification_id:
        raise ReadySurfaceError("READY handoff verification identity mismatch.")
    vacancy_id = _vacancy_id(row.get("vacancy_id"), label="READY handoff")
    if row.get("readiness") != "READY" or row.get("live_status") != "LIVE":
        raise ReadySurfaceError("READY handoff row is not exact-live READY evidence.")
    if row.get("final_verifier") != "PASS":
        raise ReadySurfaceError("READY handoff row lacks final-verifier PASS.")
    if row.get("exact_url") != f"https://hh.ru/vacancy/{vacancy_id}":
        raise ReadySurfaceError("READY handoff exact URL does not match vacancy identity.")
    for field in ("company_name", "vacancy_title", "fit", "cover_letter_draft"):
        value = row.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ReadySurfaceError(f"READY handoff field is empty or invalid: {field}.")
    _timestamp(row.get("verified_at"), label="verified_at")


def _vacancy_id(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.isdigit() or value.startswith("0"):
        raise ReadySurfaceError(f"{label} vacancy_id is invalid.")
    return value


def _timestamp(value: object, *, label: str) -> datetime:
    if not isinstance(value, str):
        raise ReadySurfaceError(f"READY {label} is invalid.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReadySurfaceError(f"READY {label} is invalid.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ReadySurfaceError(f"READY {label} must include timezone.")
    return parsed.astimezone(UTC)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Show current durable HH READY vacancies")
    parser.add_argument("--verification-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        rows = load_current_ready_rows(args.verification_root)
    except ReadySurfaceError:
        if args.json:
            print(json.dumps({"state": "STOPPED_SAFE", "reason_code": "READY_STATE_INVALID"}))
        else:
            print("HH READY read stopped safely")
            print("Reason: READY_STATE_INVALID")
        return 2

    if args.json:
        print(json.dumps({"state": "COMPLETE", "count": len(rows), "rows": rows}, ensure_ascii=False, sort_keys=True))
        return 0
    if not rows:
        print("Нет актуальных HH READY вакансий с exact-live evidence <=24h.")
        return 0
    print(f"HH READY: {len(rows)}")
    for row in rows:
        print(f"{row['company_name']} — {row['vacancy_title']}")
        print(str(row["exact_url"]))
        print(f"fit={row['fit']} verified_at={row['verified_at']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
