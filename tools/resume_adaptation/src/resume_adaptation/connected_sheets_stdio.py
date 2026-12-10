"""Synchronous connected-host Sheets callbacks; no credentials or network client.

The Codex host executes each request using its connected Google Drive tool and
returns one JSON line. EOF, mismatched responses and provider errors fail closed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping, Sequence, TextIO

from .batch_execution import BatchSystemicStop
from .semantic_sheets_host import SPREADSHEET_ID


class StdioSheetsPort:
    def __init__(self, reader: TextIO, writer: TextIO, *, directory: Path | None = None) -> None:
        self.reader, self.writer = reader, writer
        self.sequence = 0
        self.confirmed_batch_updates = 0
        self.directory = directory
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=False)

    def _call(self, operation: str, args: dict[str, object]) -> object:
        if args.get("spreadsheet_id") != SPREADSHEET_ID:
            raise BatchSystemicStop("CONNECTED_HOST_WORKBOOK_OUTSIDE_SCOPE")
        self.sequence += 1
        request = {"host_request": self.sequence, "operation": operation, "args": args}
        if self.directory is not None:
            (self.directory / f"request-{self.sequence}.json").write_text(
                json.dumps(request, ensure_ascii=False), encoding="utf-8")
            request = {"host_request": self.sequence}
        self.writer.write(json.dumps(request) + "\n")
        self.writer.flush()
        line = self.reader.readline(2_000_001)
        if not line or len(line) > 2_000_000:
            raise BatchSystemicStop("CONNECTED_HOST_RESPONSE_MISSING_OR_OVERSIZED")
        try:
            if self.directory is not None:
                if line.strip() != str(self.sequence):
                    raise BatchSystemicStop("CONNECTED_HOST_FILE_ACK_INVALID")
                response_file = self.directory / f"response-{self.sequence}.json"
                if response_file.is_symlink() or response_file.stat().st_size > 2_000_000:
                    raise BatchSystemicStop("CONNECTED_HOST_FILE_RESPONSE_UNSAFE")
                line = response_file.read_text(encoding="utf-8")
            response = json.loads(line)
        except (ValueError, OSError) as exc:
            raise BatchSystemicStop("CONNECTED_HOST_RESPONSE_INVALID") from exc
        if (not isinstance(response, dict) or type(response.get("host_response")) is not int
            or response["host_response"] != self.sequence or response.get("ok") is not True):
            raise BatchSystemicStop("CONNECTED_HOST_RESPONSE_REJECTED")
        if operation == "batch_update":
            self.confirmed_batch_updates += 1
        return response.get("result")

    def read(self, *, spreadsheet_id: str, range_a1: str,
             value_render_option: str) -> Sequence[Sequence[object]]:
        result = self._call("read", {"spreadsheet_id": spreadsheet_id,
            "range_a1": range_a1, "value_render_option": value_render_option})
        if not isinstance(result, list) or any(not isinstance(row, list) for row in result):
            raise BatchSystemicStop("CONNECTED_HOST_RANGE_RESULT_INVALID")
        return result

    def batch_update(self, *, spreadsheet_id: str,
                     requests: Sequence[Mapping[str, object]]) -> Mapping[str, object]:
        result = self._call("batch_update", {"spreadsheet_id": spreadsheet_id,
                                           "requests": list(requests)})
        if not isinstance(result, dict):
            raise BatchSystemicStop("CONNECTED_HOST_WRITE_RESULT_INVALID")
        return result
