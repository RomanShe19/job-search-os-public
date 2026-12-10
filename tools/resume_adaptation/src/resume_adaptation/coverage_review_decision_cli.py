from __future__ import annotations

import hashlib
import json
import sys
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .coverage_review_decision import (
    CoverageDecisionInput,
    CoverageReviewDecision,
    CoverageReviewDecisionError,
    build_coverage_decision_artifacts,
    validate_m7_review_artifacts,
)

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROOT = (_PACKAGE_ROOT / ".runtime").resolve()


class CoverageDecisionCliError(ValueError):
    """Local M8 interactive decision capture cannot proceed safely."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_json(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CoverageDecisionCliError(f"M8_JSON_READ_FAILED:{path.name}") from exc
    if not isinstance(raw, dict):
        raise CoverageDecisionCliError(f"M8_JSON_ROOT_INVALID:{path.name}")
    return raw


def _assert_runtime_path(path: Path, *, local_suffix: bool, must_exist: bool) -> Path:
    resolved = path.resolve(strict=must_exist)
    if resolved == _RUNTIME_ROOT or _RUNTIME_ROOT not in resolved.parents:
        raise CoverageDecisionCliError("M8_PATH_OUTSIDE_PACKAGE_RUNTIME")
    if local_suffix and not resolved.name.endswith(".local.json"):
        raise CoverageDecisionCliError("M8_PRIVATE_OUTPUT_SUFFIX_REQUIRED")
    if not local_suffix and resolved.name.endswith(".local.json"):
        raise CoverageDecisionCliError("M8_SAFE_OUTPUT_LOCAL_SUFFIX_FORBIDDEN")
    return resolved


def _required_list(mapping: dict[str, Any], name: str) -> list[Any]:
    value = mapping.get(name)
    if not isinstance(value, list):
        raise CoverageDecisionCliError(f"M8_PRIVATE_DISPLAY_LIST_INVALID:{name}")
    return value


def _terminal_safe(value: object) -> str:
    text = str(value)
    return "".join(
        char
        if char in {"\n", "\t"} or unicodedata.category(char) not in {"Cc", "Cf"}
        else "�"
        for char in text
    )


def _print_facts(label: str, facts: list[Any]) -> None:
    print(f"  {label}:")
    if not facts:
        print("    — none")
        return
    for fact in facts:
        if not isinstance(fact, dict):
            raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_FACT_INVALID")
        fact_id = str(fact.get("fact_id", "")).strip()
        text = str(fact.get("text", "")).strip()
        if not fact_id or not text:
            raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_FACT_INVALID")
        print(f"    [{_terminal_safe(fact_id)}] {_terminal_safe(text)}")


def _print_case(case: dict[str, Any], index: int, total: int) -> None:
    opportunity_id = str(case.get("opportunity_id", "")).strip()
    company = str(case.get("company_name", "")).strip()
    title = str(case.get("vacancy_title", "")).strip()
    if not opportunity_id or not company or not title:
        raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_CASE_IDENTITY_INVALID")

    print("\n" + "=" * 88)
    print(f"COVERAGE REVIEW {index}/{total} — {_terminal_safe(opportunity_id)}")
    print(f"{_terminal_safe(company)} — {_terminal_safe(title)}")
    print("=" * 88)

    operations = _required_list(case, "operations")
    if not operations:
        raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_OPERATIONS_EMPTY")
    for operation in operations:
        if not isinstance(operation, dict):
            raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_OPERATION_INVALID")
        op_id = str(operation.get("op_id", "")).strip()
        op_type = str(operation.get("type", "")).strip()
        section_id = str(operation.get("section_id", "")).strip()
        warning = str(operation.get("semantic_warning", "")).strip()
        rationale = str(operation.get("rationale", "")).strip()
        if not op_id or not op_type or not section_id or not warning or not rationale:
            raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_OPERATION_INVALID")
        print(
            f"\nOperation {_terminal_safe(op_id)}: "
            f"{_terminal_safe(op_type)} / {_terminal_safe(section_id)}"
        )
        print(f"  Rationale: {_terminal_safe(rationale)}")
        print(f"  Safety note: {_terminal_safe(warning)}")
        _print_facts("Targeted facts", _required_list(operation, "targeted_facts"))
        _print_facts(
            "Non-targeted baseline facts",
            _required_list(operation, "non_targeted_baseline_facts"),
        )
        requirements = _required_list(operation, "vacancy_requirements")
        print("  Vacancy requirements:")
        for requirement in requirements:
            if not isinstance(requirement, dict):
                raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_REQUIREMENT_INVALID")
            ref = str(requirement.get("requirement_ref", "")).strip()
            text = str(requirement.get("requirement", "")).strip()
            assessment = str(requirement.get("assessment", "")).strip()
            if not ref or not text or not assessment:
                raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_REQUIREMENT_INVALID")
            print(
                f"    [{_terminal_safe(ref)}] {_terminal_safe(assessment)}: "
                f"{_terminal_safe(text)}"
            )

    gaps = _required_list(case, "material_gaps")
    print("\nExisting material gaps:")
    if not gaps:
        print("  — none")
    for gap in gaps:
        if not isinstance(gap, dict):
            raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_GAP_INVALID")
        ref = str(gap.get("requirement_ref", "")).strip()
        severity = str(gap.get("severity", "")).strip()
        description = str(gap.get("description", "")).strip()
        if not ref or not severity or not description:
            raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_GAP_INVALID")
        print(
            f"  [{_terminal_safe(ref)}] {_terminal_safe(severity)}: "
            f"{_terminal_safe(description)}"
        )

    checklist = _required_list(case, "checklist")
    print("\nReview checklist:")
    for number, item in enumerate(checklist, start=1):
        text = str(item).strip()
        if not text:
            raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_CHECKLIST_INVALID")
        print(f"  {number}. {_terminal_safe(text)}")


def _read_input(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError as exc:
        raise KeyboardInterrupt from exc


def _prompt_decision(opportunity_id: str) -> CoverageReviewDecision:
    while True:
        raw = _read_input(
            "\nDecision "
            "[A=APPROVE_COVERAGE, R=REJECT_PLAN, P=REQUEST_REPLAN, Q=ABORT]: "
        ).strip().casefold()
        mapping = {
            "a": CoverageReviewDecision.APPROVE_COVERAGE,
            "approve": CoverageReviewDecision.APPROVE_COVERAGE,
            "approve_coverage": CoverageReviewDecision.APPROVE_COVERAGE,
            "r": CoverageReviewDecision.REJECT_PLAN,
            "reject": CoverageReviewDecision.REJECT_PLAN,
            "reject_plan": CoverageReviewDecision.REJECT_PLAN,
            "p": CoverageReviewDecision.REQUEST_REPLAN,
            "replan": CoverageReviewDecision.REQUEST_REPLAN,
            "request_replan": CoverageReviewDecision.REQUEST_REPLAN,
        }
        if raw in {"q", "quit", "abort"}:
            raise KeyboardInterrupt
        decision = mapping.get(raw)
        if decision is None:
            print("Invalid choice. Enter A, R, P, or Q.")
            continue
        if decision is CoverageReviewDecision.APPROVE_COVERAGE:
            confirmation = _read_input(
                f"Resolved: APPROVE_COVERAGE for {_terminal_safe(opportunity_id)}. "
                "Type APPROVE to confirm: "
            ).strip()
            if confirmation != "APPROVE":
                print("Approval not confirmed; case remains undecided.")
                continue
        else:
            print(
                f"Resolved: {decision.value} for {_terminal_safe(opportunity_id)}"
            )
        return decision


def _render_json(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def run_interactive(
    safe_report_path: Path,
    private_packet_path: Path,
    *,
    safe_output_path: Path,
    private_decision_output_path: Path,
) -> dict[str, object]:
    safe_report_resolved = _assert_runtime_path(
        safe_report_path, local_suffix=False, must_exist=True
    )
    private_packet_resolved = _assert_runtime_path(
        private_packet_path, local_suffix=True, must_exist=True
    )
    safe_output_resolved = _assert_runtime_path(
        safe_output_path, local_suffix=False, must_exist=False
    )
    private_output_resolved = _assert_runtime_path(
        private_decision_output_path, local_suffix=True, must_exist=False
    )

    if safe_output_resolved == safe_report_resolved:
        raise CoverageDecisionCliError("M8_SAFE_OUTPUT_OVERWRITES_M7_SOURCE")
    if private_output_resolved == private_packet_resolved:
        raise CoverageDecisionCliError("M8_PRIVATE_OUTPUT_OVERWRITES_M7_SOURCE")
    if safe_output_resolved.exists() or private_output_resolved.exists():
        raise CoverageDecisionCliError("M8_DECISION_OUTPUT_ALREADY_EXISTS")

    safe_report = _load_json(safe_report_resolved)
    private_packet = _load_json(private_packet_resolved)
    private_sha = _file_sha256(private_packet_resolved)
    opportunity_ids = validate_m7_review_artifacts(
        safe_report,
        private_packet,
        actual_private_packet_sha256=private_sha,
    )
    private_items = {
        str(item["opportunity_id"]): item
        for item in _required_list(private_packet, "items")
        if isinstance(item, dict) and isinstance(item.get("opportunity_id"), str)
    }
    if set(private_items) != set(opportunity_ids):
        raise CoverageDecisionCliError("M8_PRIVATE_DISPLAY_CASE_SET_INVALID")

    decisions: list[CoverageDecisionInput] = []
    for index, opportunity_id in enumerate(opportunity_ids, start=1):
        case = private_items[opportunity_id]
        _print_case(case, index, len(opportunity_ids))
        decision = _prompt_decision(opportunity_id)
        decisions.append(
            CoverageDecisionInput(
                opportunity_id=opportunity_id,
                decision=decision,
                decided_at=datetime.now(UTC).isoformat(),
            )
        )

    result = build_coverage_decision_artifacts(
        safe_report,
        private_packet,
        actual_private_packet_sha256=private_sha,
        decisions=tuple(decisions),
        source_m7_safe_report_sha256=_file_sha256(safe_report_resolved),
    )

    private_output_resolved.parent.mkdir(parents=True, exist_ok=True)
    safe_output_resolved.parent.mkdir(parents=True, exist_ok=True)
    private_bytes = _render_json(result.private_record).encode("utf-8")
    private_output_resolved.write_bytes(private_bytes)
    private_decision_sha = hashlib.sha256(private_bytes).hexdigest()
    safe_output = dict(result.safe_report)
    safe_output["private_decision_record_sha256"] = private_decision_sha
    safe_output["private_decision_record_persisted_under_runtime"] = True
    safe_output_resolved.write_bytes(_render_json(safe_output).encode("utf-8"))
    return safe_output


def main() -> int:
    if len(sys.argv) != 5:
        sys.stderr.write(
            "Usage: resume-adaptation-hh-coverage-review-decide "
            "<m7-safe-report> <m7-private-packet> <m8-safe-output> <m8-private-output>\n"
        )
        return 2
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.stderr.write(
            _render_json(
                {
                    "schema_version": 1,
                    "state": "STOPPED_SAFE",
                    "external_write_count": 0,
                    "materialization_authority": False,
                    "coverage_review_decision_authority": False,
                    "error": "M8_INTERACTIVE_TTY_REQUIRED",
                }
            )
        )
        return 2
    try:
        result = run_interactive(
            Path(sys.argv[1]),
            Path(sys.argv[2]),
            safe_output_path=Path(sys.argv[3]),
            private_decision_output_path=Path(sys.argv[4]),
        )
        sys.stdout.write(_render_json(result))
        return 0
    except KeyboardInterrupt:
        sys.stderr.write(
            _render_json(
                {
                    "schema_version": 1,
                    "state": "ABORTED_SAFE",
                    "external_write_count": 0,
                    "materialization_authority": False,
                    "coverage_review_decision_authority": False,
                    "error": "M8_HUMAN_REVIEW_ABORTED_NO_DECISION_RECORD_WRITTEN",
                }
            )
        )
        return 3
    except (CoverageReviewDecisionError, CoverageDecisionCliError, OSError) as exc:
        sys.stderr.write(
            _render_json(
                {
                    "schema_version": 1,
                    "state": "STOPPED_SAFE",
                    "external_write_count": 0,
                    "materialization_authority": False,
                    "coverage_review_decision_authority": False,
                    "error": str(exc),
                }
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
