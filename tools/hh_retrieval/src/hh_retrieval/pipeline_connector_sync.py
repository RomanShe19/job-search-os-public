from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Mapping, Sequence

from .process_pipeline_context import inspect_pipeline_process_context
from .qualification_config import QualificationConfigError, load_qualification_config
from .qualification_inputs import QualificationInputError, load_pipeline_snapshot
from .qualification_state import (
    QualificationStateError,
    default_qualification_root,
    validate_qualification_root,
)

_SCHEMA_VERSION = 1
_SOURCE_KIND = "CHATGPT_GOOGLE_SHEETS_CONNECTOR"
_EXPECTED_SHEET = "Pipeline"
_MAX_INPUT_BYTES = 10 * 1024 * 1024
_MAX_ROWS = 10_000
_MAX_FUTURE_SKEW_SECONDS = 300.0
_SPREADSHEET_ID = re.compile(r"^[A-Za-z0-9_-]{10,256}$")
_OUTPUT_HEADERS = (
    "ID пакета",
    "Компания",
    "Вакансия",
    "Ссылка на вакансию",
    "Готовность",
    "Этап",
    "Дата отклика",
    "Opportunity ID",
)
_ALLOWED_KEYS = frozenset(
    {
        "schema_version",
        "source_kind",
        "spreadsheet_id",
        "sheet_name",
        "observed_at",
        "headers",
        "rows",
    }
)


class PipelineConnectorSyncError(RuntimeError):
    pass


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Materialize a fresh online Pipeline connector read for local HH consumption"
    )
    parser.add_argument("--qualification-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--qualification-config", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        qroot = validate_qualification_root(args.qualification_root or default_qualification_root())
        context = inspect_pipeline_process_context(qualification_root=qroot)
        if context.semantic_pending or context.verification_pending:
            raise PipelineConnectorSyncError(
                "Saved HH backlog owns the current qualification context; resume it before online Pipeline sync."
            )
        try:
            config = load_qualification_config(qroot, args.qualification_config)
        except QualificationConfigError as exc:
            raise PipelineConnectorSyncError(str(exc)) from exc
        envelope = _read_envelope(sys.stdin.buffer)
        result = materialize_connector_snapshot(
            envelope,
            target=config.pipeline_snapshot,
            max_age_hours=config.pipeline_snapshot_max_age_hours,
        )
        _emit_success(result, machine=args.json)
        return 0
    except (PipelineConnectorSyncError, QualificationStateError, QualificationInputError):
        return _emit_failure(machine=args.json)
    except Exception:
        return _emit_failure(machine=args.json, unexpected=True)


def materialize_connector_snapshot(
    envelope: Mapping[str, object],
    *,
    target: Path,
    max_age_hours: float,
    now: datetime | None = None,
) -> dict[str, object]:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    observed_at, spreadsheet_id, headers, rows = _validate_envelope(
        envelope,
        now=current,
        max_age_hours=max_age_hours,
    )
    target = target.expanduser()
    if target.suffix.casefold() != ".csv":
        raise PipelineConnectorSyncError("Online Pipeline materialization requires a CSV target.")
    if target.exists() and (target.is_symlink() or not target.is_file()):
        raise PipelineConnectorSyncError("Pipeline snapshot target is unsafe.")
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    if parent.is_symlink() or not parent.is_dir():
        raise PipelineConnectorSyncError("Pipeline snapshot parent is unsafe.")

    raw, row_count = _render_csv(headers, rows)
    digest = _publish_validated_snapshot(
        target,
        raw,
        mtime=observed_at,
        now=current,
        max_age_hours=max_age_hours,
    )
    snapshot = load_pipeline_snapshot(target, now=current, max_age_hours=max_age_hours)
    if snapshot.digest != digest:
        raise PipelineConnectorSyncError("Pipeline connector snapshot digest read-back failed.")
    expected_mtime_ns = int(observed_at.timestamp() * 1_000_000_000)
    actual_mtime_ns = target.stat().st_mtime_ns
    if abs(actual_mtime_ns - expected_mtime_ns) > 1_000_000:
        raise PipelineConnectorSyncError("Pipeline connector snapshot timestamp read-back failed.")

    provenance = {
        "schema_version": _SCHEMA_VERSION,
        "source_kind": _SOURCE_KIND,
        "spreadsheet_id": spreadsheet_id,
        "sheet_name": _EXPECTED_SHEET,
        "observed_at": observed_at.isoformat(),
        "row_count": row_count,
        "snapshot_digest": digest,
    }
    sidecar = target.with_name(target.name + ".connector.json")
    _atomic_write(
        sidecar,
        (json.dumps(provenance, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
            "utf-8"
        ),
        mtime=observed_at,
    )
    read_back = json.loads(sidecar.read_text(encoding="utf-8"))
    if read_back != provenance:
        raise PipelineConnectorSyncError("Pipeline connector provenance read-back failed.")

    return {
        "state": "PIPELINE_ONLINE_SYNCED",
        "source_kind": _SOURCE_KIND,
        "spreadsheet_id": spreadsheet_id,
        "sheet_name": _EXPECTED_SHEET,
        "observed_at": observed_at.isoformat(),
        "row_count": row_count,
        "snapshot_digest": digest,
    }


def _read_envelope(stream) -> Mapping[str, object]:
    raw = stream.read(_MAX_INPUT_BYTES + 1)
    if not raw or len(raw) > _MAX_INPUT_BYTES:
        raise PipelineConnectorSyncError("Pipeline connector envelope is empty or too large.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelineConnectorSyncError("Pipeline connector envelope must be UTF-8 JSON.") from exc
    if not isinstance(payload, Mapping):
        raise PipelineConnectorSyncError("Pipeline connector envelope root must be an object.")
    return payload


def _validate_envelope(
    envelope: Mapping[str, object],
    *,
    now: datetime,
    max_age_hours: float,
) -> tuple[datetime, str, tuple[str, ...], tuple[tuple[str, ...], ...]]:
    if set(envelope) != _ALLOWED_KEYS:
        raise PipelineConnectorSyncError("Pipeline connector envelope fields are not canonical.")
    if envelope.get("schema_version") != _SCHEMA_VERSION:
        raise PipelineConnectorSyncError("Unsupported Pipeline connector envelope schema.")
    if envelope.get("source_kind") != _SOURCE_KIND:
        raise PipelineConnectorSyncError("Pipeline source must be the ChatGPT Google Sheets connector.")
    spreadsheet_id = envelope.get("spreadsheet_id")
    if not isinstance(spreadsheet_id, str) or not _SPREADSHEET_ID.fullmatch(spreadsheet_id):
        raise PipelineConnectorSyncError("Pipeline spreadsheet identity is invalid.")
    if envelope.get("sheet_name") != _EXPECTED_SHEET:
        raise PipelineConnectorSyncError("Pipeline connector envelope must target the Pipeline sheet.")

    observed_at = _parse_timestamp(envelope.get("observed_at"))
    age_seconds = (now - observed_at).total_seconds()
    if age_seconds < -_MAX_FUTURE_SKEW_SECONDS:
        raise PipelineConnectorSyncError("Pipeline connector observation is implausibly future-dated.")
    if age_seconds > max_age_hours * 3600.0:
        raise PipelineConnectorSyncError("Pipeline connector observation is older than the freshness window.")

    raw_headers = envelope.get("headers")
    if not isinstance(raw_headers, list) or not raw_headers:
        raise PipelineConnectorSyncError("Pipeline connector headers are missing.")
    headers: list[str] = []
    for item in raw_headers:
        if not isinstance(item, str) or not item.strip() or len(item) > 256:
            raise PipelineConnectorSyncError("Pipeline connector header is invalid.")
        headers.append(item)
    if len(set(headers)) != len(headers):
        raise PipelineConnectorSyncError("Pipeline connector headers must be unique.")
    if any(required not in headers for required in _OUTPUT_HEADERS):
        raise PipelineConnectorSyncError("Pipeline connector read is missing required columns.")

    raw_rows = envelope.get("rows")
    if not isinstance(raw_rows, list) or len(raw_rows) > _MAX_ROWS:
        raise PipelineConnectorSyncError("Pipeline connector row set is invalid or too large.")
    rows: list[tuple[str, ...]] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, list) or len(raw_row) > len(headers):
            raise PipelineConnectorSyncError("Pipeline connector row shape is invalid.")
        normalized: list[str] = []
        for cell in raw_row:
            if cell is None:
                normalized.append("")
            elif isinstance(cell, str) and len(cell) <= 100_000:
                normalized.append(cell)
            else:
                raise PipelineConnectorSyncError("Pipeline connector cell value is invalid.")
        normalized.extend([""] * (len(headers) - len(normalized)))
        rows.append(tuple(normalized))
    return observed_at, spreadsheet_id, tuple(headers), tuple(rows)


def _render_csv(headers: tuple[str, ...], rows: tuple[tuple[str, ...], ...]) -> tuple[bytes, int]:
    indexes = {header: headers.index(header) for header in _OUTPUT_HEADERS}
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_OUTPUT_HEADERS)
    row_count = 0
    for row in rows:
        selected = tuple(row[indexes[header]] for header in _OUTPUT_HEADERS)
        if not any(value.strip() for value in selected):
            continue
        writer.writerow(selected)
        row_count += 1
    return buffer.getvalue().encode("utf-8"), row_count


def _publish_validated_snapshot(
    target: Path,
    raw: bytes,
    *,
    mtime: datetime,
    now: datetime,
    max_age_hours: float,
) -> str:
    parent = target.parent
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.stem}.connector.",
        suffix=".csv",
        dir=parent,
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        stamp_ns = int(mtime.timestamp() * 1_000_000_000)
        os.utime(temp, ns=(stamp_ns, stamp_ns))
        staged = load_pipeline_snapshot(temp, now=now, max_age_hours=max_age_hours)
        digest = _sha256_ref(raw)
        if staged.digest != digest:
            raise PipelineConnectorSyncError("Pipeline connector staged snapshot digest validation failed.")
        actual_mtime_ns = temp.stat().st_mtime_ns
        if abs(actual_mtime_ns - stamp_ns) > 1_000_000:
            raise PipelineConnectorSyncError(
                "Pipeline connector staged snapshot timestamp validation failed."
            )
        os.replace(temp, target)
        return digest
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def _parse_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise PipelineConnectorSyncError("Pipeline connector observed_at is missing.")
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise PipelineConnectorSyncError("Pipeline connector observed_at is invalid.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PipelineConnectorSyncError("Pipeline connector observed_at must include a timezone.")
    return parsed.astimezone(UTC)


def _atomic_write(path: Path, raw: bytes, *, mtime: datetime) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        stamp_ns = int(mtime.timestamp() * 1_000_000_000)
        os.utime(temp, ns=(stamp_ns, stamp_ns))
        os.replace(temp, path)
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def _sha256_ref(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _emit_success(result: Mapping[str, object], *, machine: bool) -> None:
    if machine:
        print(json.dumps(dict(result), ensure_ascii=False, sort_keys=True))
        return
    print("Online Pipeline synchronized for HH")
    print(f"Rows: {result['row_count']}")
    print(f"Observed at: {result['observed_at']}")


def _emit_failure(*, machine: bool, unexpected: bool = False) -> int:
    payload = {
        "state": "STOPPED_SAFE",
        "reason_code": "PIPELINE_ONLINE_SYNC_FAILED",
    }
    if machine:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("Online Pipeline sync stopped safely")
        print("Reason: PIPELINE_ONLINE_SYNC_FAILED")
    return 1 if unexpected else 2


if __name__ == "__main__":
    raise SystemExit(main())
