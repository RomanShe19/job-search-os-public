from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Sequence

from .dry_run import run_hh_planning_dry_run
from .errors import ResumeAdaptationError
from .hh_verification_adapter import load_hh_verification_evidence
from .input_json import load_json_object, master_from_json
from .master_contract import load_master_source_contract
from .models import dataclass_to_dict
from .pipeline_adapter import normalize_pipeline_table
from .runtime_binding import assert_hh_runtime_package_binding

_MAX_PIPELINE_ROWS = 10_000
_MAX_PIPELINE_COLUMNS = 128
_MAX_PIPELINE_CELL_CHARS = 32_768
_ALLOWED_VERIFIED_QUALIFICATION_STATES = frozenset({"ACTIONABLE", "HOLD_VERIFY"})


def _pipeline_rows(payload: dict[str, Any]) -> list[list[str]]:
    raw_rows = payload.get("pipeline_rows")
    if not isinstance(raw_rows, list) or not raw_rows or len(raw_rows) > _MAX_PIPELINE_ROWS:
        raise ValueError("PIPELINE_ROWS_INVALID")
    rows: list[list[str]] = []
    for row in raw_rows:
        if not isinstance(row, list) or len(row) > _MAX_PIPELINE_COLUMNS:
            raise ValueError("PIPELINE_ROW_INVALID")
        normalized: list[str] = []
        for value in row:
            if value is None:
                text = ""
            elif isinstance(value, bool):
                text = "TRUE" if value else "FALSE"
            elif isinstance(value, str):
                text = value
            elif isinstance(value, int):
                text = str(value)
            elif isinstance(value, float) and math.isfinite(value):
                text = str(value)
            else:
                raise ValueError("PIPELINE_CELL_TYPE_INVALID")
            if len(text) > _MAX_PIPELINE_CELL_CHARS:
                raise ValueError("PIPELINE_CELL_SIZE_INVALID")
            normalized.append(text)
        rows.append(normalized)
    return rows


def _selector(payload: dict[str, Any], name: str, default: str) -> str:
    value = payload.get(name, default)
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("COHORT_SELECTOR_INVALID")
    return value.strip()


def _assert_verified_qualification_provenance_before_model_calls(evidence) -> None:
    invalid = sorted(
        f"{item.vacancy_id}:{item.qualification_state}"
        for item in evidence
        if item.has_resume_planning_decision
        and item.qualification_state not in _ALLOWED_VERIFIED_QUALIFICATION_STATES
    )
    if invalid:
        raise ResumeAdaptationError(
            "HH_QUALIFICATION_PROVENANCE_INVALID:" + ",".join(invalid)
        )


def run(
    input_path: Path,
    *,
    verification_root: Path,
    verification_ids: Sequence[str] | None = None,
    max_candidates: int = 100,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Execute the zero-write HH planning run.

    ``repo_root`` exists only as a test seam for synthetic repositories. The
    operator CLI never exposes it, so live execution binds both canonical master
    provenance and the accepted sibling HH runtime to this checkout.
    """
    assert_hh_runtime_package_binding(repo_root)

    payload = load_json_object(input_path)
    master_raw = payload.get("master")
    if not isinstance(master_raw, dict):
        raise ValueError("MASTER_INPUT_INVALID")

    master_contract = load_master_source_contract(repo_root)
    master = master_from_json(
        master_raw,
        expected_document_id=master_contract.document_id,
        expected_revision_id=master_contract.revision_id,
        expected_content_hash=master_contract.content_hash,
        require_paragraphs=True,
    )

    first_row_number_raw = payload.get("first_row_number", 1)
    if isinstance(first_row_number_raw, bool) or not isinstance(first_row_number_raw, int):
        raise ValueError("FIRST_ROW_NUMBER_INVALID")
    if first_row_number_raw < 1:
        raise ValueError("FIRST_ROW_NUMBER_INVALID")

    records = normalize_pipeline_table(
        _pipeline_rows(payload),
        first_row_number=first_row_number_raw,
    )
    evidence = load_hh_verification_evidence(
        verification_root,
        verification_ids=verification_ids,
    )
    _assert_verified_qualification_provenance_before_model_calls(evidence)

    priority = _selector(payload, "priority", "P1")
    required_stage = _selector(payload, "required_stage", "К отклику")

    report = run_hh_planning_dry_run(
        records,
        evidence,
        master,
        priority=priority,
        required_stage=required_stage,
        max_candidates=max_candidates,
    )
    result = dataclass_to_dict(report)
    result["master_source_contract"] = dataclass_to_dict(master_contract)
    return result


def _render_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Zero-write HH resume-adaptation planning dry-run."
    )
    parser.add_argument("input", type=Path, help="Sanitized master + Pipeline table JSON")
    parser.add_argument(
        "--verification-root",
        type=Path,
        required=True,
        help="User-local hh_verification root; read-only",
    )
    parser.add_argument(
        "--verification-id",
        action="append",
        dest="verification_ids",
        help="Optional explicit accepted verification run ID; repeatable",
    )
    parser.add_argument("--max-candidates", type=int, default=100)
    parser.add_argument("--output", type=Path, help="Optional local JSON report path")
    args = parser.parse_args()

    try:
        result = run(
            args.input,
            verification_root=args.verification_root,
            verification_ids=args.verification_ids,
            max_candidates=args.max_candidates,
        )
        rendered = _render_json(result)
        if args.output:
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 0
    except (ResumeAdaptationError, ValueError, OSError) as exc:
        stopped = {
            "schema_version": 1,
            "state": "STOPPED_SAFE",
            "write_mode": "READ_ONLY",
            "external_write_count": 0,
            "error": str(exc),
        }
        sys.stderr.write(_render_json(stopped))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
