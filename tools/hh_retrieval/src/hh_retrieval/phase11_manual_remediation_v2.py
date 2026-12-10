from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .contracts import PageCompletion, SearchRequest, TransportResponse
from .phase2 import Phase2Error, parse_search_response
from .phase3 import build_page_url
from .phase8 import Phase8InputError, manifest_fingerprint
from .phase11 import Phase11IntegrityError
from .phase11_miss_attribution import _validate_runtime_path
from .phase11_remediation import DEFAULT_REMEDIATION_CONTRACT, CandidatePartition, evaluate_coverage
from .phase11_manual_remediation import (
    ManualCaptureTask,
    ManualPageEvidence,
    ManualRemediationReport,
    SweepName,
    _common_arguments,
    _manual_context,
    _page_from_mapping,
    _partition_pages,
    _require_int,
    _require_str,
    _sweep_complete,
    _validate_digest,
    _validate_page,
    _validate_raw_capture_file,
    _validate_sweep_history,
    _write_safe_report,
    should_consume_raw_capture,
    validate_source_url,
)

MANUAL_REMEDIATION_REVISION_V2 = "phase11-remediation-manual-v2"
MANUAL_CAPTURE_POLICY_VERSION_V2 = "phase11-manual-browser-set-stable-double-sweep-v2"
MANUAL_CAPTURE_SCHEMA_VERSION_V2 = 1
_KNOWN_POISON_REASONS_V2 = frozenset(
    {
        "VACANCY_SET_DRIFT",
        "PUBLICATION_KEY_DRIFT",
        "NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE",
    }
)


@dataclass(frozen=True, slots=True)
class ManualCaptureStateV2:
    schema_version: int
    remediation_revision: str
    capture_policy_version: str
    candidate_manifest_fingerprint: str
    sample_digest: str
    relevant_miss_digest: str
    pages: tuple[ManualPageEvidence, ...]
    poison_reason: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "remediation_revision": self.remediation_revision,
            "capture_policy_version": self.capture_policy_version,
            "candidate_manifest_fingerprint": self.candidate_manifest_fingerprint,
            "sample_digest": self.sample_digest,
            "relevant_miss_digest": self.relevant_miss_digest,
            "pages": [page.as_dict() for page in self.pages],
            "poison_reason": self.poison_reason,
        }


def new_manual_capture_state_v2(
    *,
    candidate_manifest_fingerprint: str,
    sample_digest: str,
    relevant_miss_digest: str,
) -> ManualCaptureStateV2:
    for label, value in (
        ("candidate_manifest_fingerprint", candidate_manifest_fingerprint),
        ("sample_digest", sample_digest),
        ("relevant_miss_digest", relevant_miss_digest),
    ):
        _validate_digest(value, label)
    return ManualCaptureStateV2(
        schema_version=MANUAL_CAPTURE_SCHEMA_VERSION_V2,
        remediation_revision=MANUAL_REMEDIATION_REVISION_V2,
        capture_policy_version=MANUAL_CAPTURE_POLICY_VERSION_V2,
        candidate_manifest_fingerprint=candidate_manifest_fingerprint,
        sample_digest=sample_digest,
        relevant_miss_digest=relevant_miss_digest,
        pages=(),
        poison_reason=None,
    )


def _global_evidence_map(
    pages: Sequence[ManualPageEvidence],
) -> dict[str, str | None]:
    evidence: dict[str, str | None] = {}
    for page in pages:
        for vacancy_id, publication_key in zip(
            page.vacancy_ids,
            page.publication_keys,
            strict=True,
        ):
            if vacancy_id in evidence:
                raise ValueError("duplicate vacancy identity across pages in one sweep")
            evidence[vacancy_id] = publication_key
    return evidence


def compare_partition_sweeps_v2(
    sweep_a: Sequence[ManualPageEvidence],
    sweep_b: Sequence[ManualPageEvidence],
) -> str | None:
    """Compare complete sweeps by global vacancy identity and per-ID publication evidence."""
    if not _sweep_complete(sweep_a) or not _sweep_complete(sweep_b):
        return "TERMINAL_EMPTY_MISSING"
    evidence_a = _global_evidence_map(sweep_a)
    evidence_b = _global_evidence_map(sweep_b)
    if set(evidence_a) != set(evidence_b):
        return "VACANCY_SET_DRIFT"
    if evidence_a != evidence_b:
        return "PUBLICATION_KEY_DRIFT"
    return None


def record_manual_page_v2(
    *,
    state: ManualCaptureStateV2,
    page: ManualPageEvidence,
    max_page: int,
) -> ManualCaptureStateV2:
    _validate_state_shape_v2(state)
    if state.poison_reason is not None:
        raise ValueError("manual capture state is poisoned and cannot be resumed")
    _validate_page(page, max_page=max_page)

    same_sweep = _partition_pages(
        state.pages,
        lane_id=page.lane_id,
        geography_lane_id=page.geography_lane_id,
        sweep=page.sweep,
    )
    if same_sweep:
        if not same_sweep[-1].vacancy_ids:
            raise ValueError("cannot append after terminal empty page")
        expected_index = same_sweep[-1].page_index + 1
    else:
        expected_index = 0
    if page.page_index != expected_index:
        raise ValueError("manual capture pages must be sequential")

    if page.sweep is SweepName.B:
        sweep_a = _partition_pages(
            state.pages,
            lane_id=page.lane_id,
            geography_lane_id=page.geography_lane_id,
            sweep=SweepName.A,
        )
        if not _sweep_complete(sweep_a):
            raise ValueError("sweep B cannot start before sweep A terminal empty boundary")

    prior_ids = {vacancy_id for existing in same_sweep for vacancy_id in existing.vacancy_ids}
    if prior_ids.intersection(page.vacancy_ids):
        raise ValueError("duplicate vacancy identity across pages in one sweep")

    updated = replace(state, pages=(*state.pages, page))
    if page.page_index == max_page and page.vacancy_ids:
        return replace(updated, poison_reason="NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE")

    if page.sweep is SweepName.B and not page.vacancy_ids:
        sweep_a = _partition_pages(
            updated.pages,
            lane_id=page.lane_id,
            geography_lane_id=page.geography_lane_id,
            sweep=SweepName.A,
        )
        sweep_b = _partition_pages(
            updated.pages,
            lane_id=page.lane_id,
            geography_lane_id=page.geography_lane_id,
            sweep=SweepName.B,
        )
        reason = compare_partition_sweeps_v2(sweep_a, sweep_b)
        if reason is not None:
            return replace(updated, poison_reason=reason)
    return updated


def validate_manual_state_history_v2(
    *,
    state: ManualCaptureStateV2,
    schedule: Sequence[CandidatePartition],
) -> None:
    """Replay v2 structural and evidence invariants after loading local state."""
    _validate_state_shape_v2(state)
    schedule_by_key = {
        (partition.lane_id, partition.geography_lane_id): partition for partition in schedule
    }
    if len(schedule_by_key) != len(schedule):
        raise ValueError("manual remediation schedule contains duplicate partition keys")

    for page in state.pages:
        key = (page.lane_id, page.geography_lane_id)
        if key not in schedule_by_key:
            raise ValueError("manual page does not belong to a scheduled partition")
        _validate_page(page, max_page=schedule_by_key[key].max_page)

    observed_poison_reasons: set[str] = set()
    allow_nonempty_max = state.poison_reason == "NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE"
    for partition in schedule:
        sweep_a = _partition_pages(
            state.pages,
            lane_id=partition.lane_id,
            geography_lane_id=partition.geography_lane_id,
            sweep=SweepName.A,
        )
        sweep_b = _partition_pages(
            state.pages,
            lane_id=partition.lane_id,
            geography_lane_id=partition.geography_lane_id,
            sweep=SweepName.B,
        )
        for pages in (sweep_a, sweep_b):
            if (
                pages
                and pages[-1].page_index == partition.max_page
                and pages[-1].vacancy_ids
            ):
                observed_poison_reasons.add("NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE")
            _validate_sweep_history(
                pages,
                max_page=partition.max_page,
                allow_nonempty_max=allow_nonempty_max,
            )
        if sweep_b and not _sweep_complete(sweep_a):
            raise ValueError("sweep B cannot exist before sweep A terminal empty boundary")
        if _sweep_complete(sweep_b):
            reason = compare_partition_sweeps_v2(sweep_a, sweep_b)
            if reason is not None:
                observed_poison_reasons.add(reason)

    if state.poison_reason is not None and state.poison_reason not in _KNOWN_POISON_REASONS_V2:
        raise ValueError("manual remediation v2 state has an unknown poison reason")
    if state.poison_reason is None and observed_poison_reasons:
        raise ValueError("manual remediation v2 state omits an evidence-backed poison reason")
    if state.poison_reason is not None and state.poison_reason not in observed_poison_reasons:
        raise ValueError("manual remediation v2 poison reason lacks supporting evidence")


def next_capture_task_v2(
    *,
    state: ManualCaptureStateV2,
    schedule: Sequence[CandidatePartition],
) -> ManualCaptureTask | None:
    validate_manual_state_history_v2(state=state, schedule=schedule)
    if state.poison_reason is not None:
        return None
    for partition in schedule:
        for sweep in (SweepName.A, SweepName.B):
            pages = _partition_pages(
                state.pages,
                lane_id=partition.lane_id,
                geography_lane_id=partition.geography_lane_id,
                sweep=sweep,
            )
            if _sweep_complete(pages):
                continue
            if sweep is SweepName.B:
                sweep_a = _partition_pages(
                    state.pages,
                    lane_id=partition.lane_id,
                    geography_lane_id=partition.geography_lane_id,
                    sweep=SweepName.A,
                )
                if not _sweep_complete(sweep_a):
                    continue
            page_index = 0 if not pages else pages[-1].page_index + 1
            if page_index > partition.max_page:
                return None
            return ManualCaptureTask(
                lane_id=partition.lane_id,
                geography_lane_id=partition.geography_lane_id,
                sweep=sweep,
                page_index=page_index,
                expected_url=build_page_url(partition.base_url, page_index),
            )
    return None


def build_manual_report_v2(
    *,
    state: ManualCaptureStateV2,
    schedule: Sequence[CandidatePartition],
    decisions,
    geographies_by_vacancy: Mapping[str, Sequence[str]],
) -> ManualRemediationReport:
    validate_manual_state_history_v2(state=state, schedule=schedule)
    complete_sweeps = 0
    stable_partitions = 0
    seen_ids_by_partition: dict[tuple[str, str], frozenset[str]] = {}
    blockers: list[str] = []

    for partition in schedule:
        sweep_a = _partition_pages(
            state.pages,
            lane_id=partition.lane_id,
            geography_lane_id=partition.geography_lane_id,
            sweep=SweepName.A,
        )
        sweep_b = _partition_pages(
            state.pages,
            lane_id=partition.lane_id,
            geography_lane_id=partition.geography_lane_id,
            sweep=SweepName.B,
        )
        if _sweep_complete(sweep_a):
            complete_sweeps += 1
        if _sweep_complete(sweep_b):
            complete_sweeps += 1
        if compare_partition_sweeps_v2(sweep_a, sweep_b) is None:
            stable_partitions += 1
            seen_ids_by_partition[(partition.lane_id, partition.geography_lane_id)] = frozenset(
                vacancy_id for page in sweep_a for vacancy_id in page.vacancy_ids
            )

    coverage = evaluate_coverage(
        decisions=decisions,
        geographies_by_vacancy=geographies_by_vacancy,
        seen_ids_by_partition=seen_ids_by_partition,
    )
    if state.poison_reason is not None:
        blockers.append(state.poison_reason)
        report_state = "PHASE11_MANUAL_REMEDIATION_STOPPED"
    elif stable_partitions != len(schedule):
        blockers.append("MANUAL_DOUBLE_SWEEP_INCOMPLETE")
        report_state = "PHASE11_MANUAL_REMEDIATION_INCOMPLETE"
    elif not coverage.passed:
        blockers.append("CONFIRMED_MISS_COVERAGE_INCOMPLETE")
        report_state = "PHASE11_MANUAL_REMEDIATION_COVERAGE_FAILED"
    else:
        report_state = "PHASE11_MANUAL_REMEDIATION_PASS"

    return ManualRemediationReport(
        state=report_state,
        remediation_revision=MANUAL_REMEDIATION_REVISION_V2,
        capture_policy_version=MANUAL_CAPTURE_POLICY_VERSION_V2,
        candidate_manifest_fingerprint=state.candidate_manifest_fingerprint,
        sample_digest=state.sample_digest,
        relevant_miss_digest=state.relevant_miss_digest,
        confirmed_miss_count=coverage.confirmed_miss_count,
        scheduled_partition_count=len(schedule),
        required_sweep_count=len(schedule) * 2,
        complete_sweep_count=complete_sweeps,
        stable_partition_count=stable_partitions,
        captured_page_count=len(state.pages),
        covered_count=coverage.covered_count,
        uncovered_count=coverage.uncovered_count,
        existing_lane_covered_count=coverage.existing_lane_covered_count,
        new_lane_covered_count=coverage.new_lane_covered_count,
        poison_reason=state.poison_reason,
        blocking_reasons=tuple(blockers),
    )


def write_manual_state_v2(path: str | Path, state: ManualCaptureStateV2) -> None:
    output = _validate_runtime_path(path, require_exists=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output.parent,
            prefix=".phase11-manual-remediation-v2-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_name = handle.name
            json.dump(state.as_dict(), handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_name, 0o600)
        except OSError:
            pass
        os.replace(temp_name, output)
    finally:
        if temp_name is not None:
            temp = Path(temp_name)
            if temp.exists():
                temp.unlink()


def load_manual_state_v2(path: str | Path) -> ManualCaptureStateV2:
    source = _validate_runtime_path(path, require_exists=True)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("manual remediation v2 state is not valid UTF-8 JSON") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("manual remediation v2 state root must be an object")
    expected = {
        "schema_version",
        "remediation_revision",
        "capture_policy_version",
        "candidate_manifest_fingerprint",
        "sample_digest",
        "relevant_miss_digest",
        "pages",
        "poison_reason",
    }
    if set(raw) != expected or not isinstance(raw["pages"], list):
        raise ValueError("manual remediation v2 state has an unexpected schema")
    state = ManualCaptureStateV2(
        schema_version=_require_int(raw["schema_version"], "schema_version"),
        remediation_revision=_require_str(raw["remediation_revision"], "remediation_revision"),
        capture_policy_version=_require_str(raw["capture_policy_version"], "capture_policy_version"),
        candidate_manifest_fingerprint=_require_str(
            raw["candidate_manifest_fingerprint"], "candidate_manifest_fingerprint"
        ),
        sample_digest=_require_str(raw["sample_digest"], "sample_digest"),
        relevant_miss_digest=_require_str(raw["relevant_miss_digest"], "relevant_miss_digest"),
        pages=tuple(_page_from_mapping(item) for item in raw["pages"]),
        poison_reason=(
            None
            if raw["poison_reason"] is None
            else _require_str(raw["poison_reason"], "poison_reason")
        ),
    )
    _validate_state_shape_v2(state)
    return state


def capture_saved_page_v2(
    *,
    state: ManualCaptureStateV2,
    schedule: Sequence[CandidatePartition],
    html_file: str | Path,
    source_url: str,
) -> ManualCaptureStateV2:
    task = next_capture_task_v2(state=state, schedule=schedule)
    if task is None:
        raise ValueError("no manual capture task is currently available")
    validate_source_url(expected=task.expected_url, actual=source_url)
    path = _validate_runtime_path(html_file, require_exists=True)
    _validate_raw_capture_file(path)
    try:
        raw_html = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("raw HH capture must be valid UTF-8") from exc
    request = SearchRequest(
        query_id=f"p11manual-v2-{task.lane_id}",
        partition_id=task.geography_lane_id,
        url=task.expected_url,
        page_index=task.page_index,
    )
    parsed = parse_search_response(
        TransportResponse(
            request=request,
            status_code=200,
            body=raw_html,
            final_url=task.expected_url,
        ),
        transport="manual_browser_html_v2",
    )
    if parsed.completion is not PageCompletion.OK or parsed.failure is not None:
        failure = parsed.failure.value if parsed.failure is not None else "PARSE_DRIFT"
        raise Phase2Error(f"manual browser capture is not an accepted search page: {failure}")
    evidence = ManualPageEvidence(
        lane_id=task.lane_id,
        geography_lane_id=task.geography_lane_id,
        sweep=task.sweep,
        page_index=task.page_index,
        vacancy_ids=tuple(card.vacancy_id for card in parsed.cards),
        publication_keys=tuple(
            card.published_at.isoformat() if card.published_at is not None else None
            for card in parsed.cards
        ),
    )
    updated = record_manual_page_v2(
        state=state,
        page=evidence,
        max_page=DEFAULT_REMEDIATION_CONTRACT.max_page,
    )
    validate_manual_state_history_v2(state=updated, schedule=schedule)
    return updated


def _expected_state_v2(candidate) -> ManualCaptureStateV2:
    return new_manual_capture_state_v2(
        candidate_manifest_fingerprint=manifest_fingerprint(candidate),
        sample_digest=DEFAULT_REMEDIATION_CONTRACT.sample_digest,
        relevant_miss_digest=DEFAULT_REMEDIATION_CONTRACT.relevant_miss_digest,
    )


def _validate_state_context_v2(
    state: ManualCaptureStateV2,
    candidate,
    schedule: Sequence[CandidatePartition],
) -> None:
    expected = _expected_state_v2(candidate)
    for field in (
        "schema_version",
        "remediation_revision",
        "capture_policy_version",
        "candidate_manifest_fingerprint",
        "sample_digest",
        "relevant_miss_digest",
    ):
        if getattr(state, field) != getattr(expected, field):
            raise Phase11IntegrityError(f"manual remediation v2 state {field} drifted")
    validate_manual_state_history_v2(state=state, schedule=schedule)


def _validate_state_shape_v2(state: ManualCaptureStateV2) -> None:
    if state.schema_version != MANUAL_CAPTURE_SCHEMA_VERSION_V2:
        raise ValueError("unsupported manual remediation v2 state schema")
    if state.remediation_revision != MANUAL_REMEDIATION_REVISION_V2:
        raise ValueError("manual remediation v2 revision drifted")
    if state.capture_policy_version != MANUAL_CAPTURE_POLICY_VERSION_V2:
        raise ValueError("manual capture v2 policy drifted")
    _validate_digest(state.candidate_manifest_fingerprint, "candidate_manifest_fingerprint")
    _validate_digest(state.sample_digest, "sample_digest")
    _validate_digest(state.relevant_miss_digest, "relevant_miss_digest")
    seen_keys: set[tuple[str, str, SweepName, int]] = set()
    for page in state.pages:
        _validate_page(page, max_page=DEFAULT_REMEDIATION_CONTRACT.max_page)
        key = (page.lane_id, page.geography_lane_id, page.sweep, page.page_index)
        if key in seen_keys:
            raise ValueError("duplicate manual v2 page evidence key")
        seen_keys.add(key)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase11-manual-remediate-v2",
        description=(
            "No-network Phase 11 manual remediation using set-stable double browser sweeps."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    preflight = sub.add_parser("preflight")
    _common_arguments(preflight)
    next_cmd = sub.add_parser("next")
    _common_arguments(next_cmd)
    capture = sub.add_parser("capture")
    _common_arguments(capture)
    capture.add_argument("--html-file", required=True)
    capture.add_argument("--source-url", required=True)
    capture.add_argument("--consume-raw-html", action="store_true")
    summarize = sub.add_parser("summarize")
    _common_arguments(summarize)
    summarize.add_argument("--output-json", required=True)
    return parser


def _load_or_create_state_v2(
    path: str | Path,
    candidate,
    schedule: Sequence[CandidatePartition],
) -> ManualCaptureStateV2:
    state_path = _validate_runtime_path(path, require_exists=False)
    if state_path.exists():
        state = load_manual_state_v2(state_path)
        _validate_state_context_v2(state, candidate, schedule)
        return state
    state = _expected_state_v2(candidate)
    validate_manual_state_history_v2(state=state, schedule=schedule)
    write_manual_state_v2(state_path, state)
    return state


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        candidate, decisions, geographies, schedule = _manual_context(
            phase9_store_path=args.phase9_store,
            phase10_store_path=args.phase10_store,
            base_manifest_path=args.phase8_manifest,
            candidate_manifest_path=args.candidate_manifest,
            attribution_state_path=args.attribution_state,
        )
        state = _load_or_create_state_v2(args.state_file, candidate, schedule)
        if args.command == "preflight":
            payload = {
                "state": "PHASE11_MANUAL_REMEDIATION_PREFLIGHT_PASS",
                "remediation_revision": MANUAL_REMEDIATION_REVISION_V2,
                "capture_policy_version": MANUAL_CAPTURE_POLICY_VERSION_V2,
                "candidate_manifest_fingerprint": state.candidate_manifest_fingerprint,
                "sample_digest": state.sample_digest,
                "relevant_miss_digest": state.relevant_miss_digest,
                "confirmed_miss_count": len(decisions),
                "scheduled_partition_count": len(schedule),
                "required_sweep_count": len(schedule) * 2,
                "max_page": DEFAULT_REMEDIATION_CONTRACT.max_page,
                "network_requests_performed": 0,
            }
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "next":
            task = next_capture_task_v2(state=state, schedule=schedule)
            if task is None:
                report = build_manual_report_v2(
                    state=state,
                    schedule=schedule,
                    decisions=decisions,
                    geographies_by_vacancy=geographies,
                )
                print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
                return 0 if report.passed else 3
            print(json.dumps(task.as_dict(), ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "capture":
            new_state = capture_saved_page_v2(
                state=state,
                schedule=schedule,
                html_file=args.html_file,
                source_url=args.source_url,
            )
            write_manual_state_v2(args.state_file, new_state)
            if should_consume_raw_capture(requested=args.consume_raw_html, state=new_state):
                _validate_runtime_path(args.html_file, require_exists=True).unlink()
            report = build_manual_report_v2(
                state=new_state,
                schedule=schedule,
                decisions=decisions,
                geographies_by_vacancy=geographies,
            )
            payload = {
                "state": "PHASE11_MANUAL_REMEDIATION_CAPTURE_RECORDED",
                "remediation_revision": MANUAL_REMEDIATION_REVISION_V2,
                "capture_policy_version": MANUAL_CAPTURE_POLICY_VERSION_V2,
                "captured_page_count": len(new_state.pages),
                "complete_sweep_count": report.complete_sweep_count,
                "stable_partition_count": report.stable_partition_count,
                "poison_reason": new_state.poison_reason,
                "network_requests_performed": 0,
            }
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0 if new_state.poison_reason is None else 3
        report = build_manual_report_v2(
            state=state,
            schedule=schedule,
            decisions=decisions,
            geographies_by_vacancy=geographies,
        )
        _write_safe_report(args.output_json, report.as_dict())
        print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
        return 0 if report.passed else 3
    except (ValueError, OSError, Phase2Error, Phase8InputError, Phase11IntegrityError) as exc:
        print(f"PHASE11_MANUAL_REMEDIATION_V2_ERROR: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
