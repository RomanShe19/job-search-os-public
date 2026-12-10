from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from .contracts import PageCompletion, SearchRequest, TransportResponse
from .phase2 import MAX_RAW_HTML_BYTES, Phase2Error, parse_search_response
from .phase3 import build_page_url
from .phase8 import Phase8InputError, manifest_fingerprint
from .phase11 import Phase11IntegrityError
from .phase11_miss_attribution import _validate_runtime_path
from .phase11_remediation import (
    DEFAULT_REMEDIATION_CONTRACT,
    CandidatePartition,
    _prepare_context,
    evaluate_coverage,
)

MANUAL_REMEDIATION_REVISION = "phase11-remediation-manual-v1"
MANUAL_CAPTURE_POLICY_VERSION = "phase11-manual-browser-double-sweep-v1"
MANUAL_CAPTURE_SCHEMA_VERSION = 1
_RAW_CAPTURE_SUFFIXES = (".hhraw.html", ".hhraw.htm")
_KNOWN_POISON_REASONS = frozenset(
    {
        "PAGE_BOUNDARY_DRIFT",
        "PAGE_SEQUENCE_DRIFT",
        "PUBLICATION_KEY_DRIFT",
        "NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE",
    }
)


class SweepName(str, Enum):
    A = "A"
    B = "B"


@dataclass(frozen=True, slots=True)
class ManualPageEvidence:
    lane_id: str
    geography_lane_id: str
    sweep: SweepName
    page_index: int
    vacancy_ids: tuple[str, ...]
    publication_keys: tuple[str | None, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "lane_id": self.lane_id,
            "geography_lane_id": self.geography_lane_id,
            "sweep": self.sweep.value,
            "page_index": self.page_index,
            "vacancy_ids": list(self.vacancy_ids),
            "publication_keys": list(self.publication_keys),
        }


@dataclass(frozen=True, slots=True)
class ManualCaptureState:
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


@dataclass(frozen=True, slots=True)
class ManualCaptureTask:
    lane_id: str
    geography_lane_id: str
    sweep: SweepName
    page_index: int
    expected_url: str

    def as_dict(self) -> dict[str, object]:
        return {
            "state": "PHASE11_MANUAL_REMEDIATION_CAPTURE_REQUIRED",
            "lane_id": self.lane_id,
            "geography_lane_id": self.geography_lane_id,
            "sweep": self.sweep.value,
            "page_index": self.page_index,
            "expected_url": self.expected_url,
        }


@dataclass(frozen=True, slots=True)
class ManualRemediationReport:
    state: str
    remediation_revision: str
    capture_policy_version: str
    candidate_manifest_fingerprint: str
    sample_digest: str
    relevant_miss_digest: str
    confirmed_miss_count: int
    scheduled_partition_count: int
    required_sweep_count: int
    complete_sweep_count: int
    stable_partition_count: int
    captured_page_count: int
    covered_count: int
    uncovered_count: int
    existing_lane_covered_count: int
    new_lane_covered_count: int
    poison_reason: str | None
    blocking_reasons: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return self.state == "PHASE11_MANUAL_REMEDIATION_PASS"

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "remediation_revision": self.remediation_revision,
            "capture_policy_version": self.capture_policy_version,
            "candidate_manifest_fingerprint": self.candidate_manifest_fingerprint,
            "sample_digest": self.sample_digest,
            "relevant_miss_digest": self.relevant_miss_digest,
            "confirmed_miss_count": self.confirmed_miss_count,
            "scheduled_partition_count": self.scheduled_partition_count,
            "required_sweep_count": self.required_sweep_count,
            "complete_sweep_count": self.complete_sweep_count,
            "stable_partition_count": self.stable_partition_count,
            "captured_page_count": self.captured_page_count,
            "covered_count": self.covered_count,
            "uncovered_count": self.uncovered_count,
            "existing_lane_covered_count": self.existing_lane_covered_count,
            "new_lane_covered_count": self.new_lane_covered_count,
            "poison_reason": self.poison_reason,
            "blocking_reasons": list(self.blocking_reasons),
        }


def new_manual_capture_state(
    *,
    candidate_manifest_fingerprint: str,
    sample_digest: str,
    relevant_miss_digest: str,
) -> ManualCaptureState:
    for label, value in (
        ("candidate_manifest_fingerprint", candidate_manifest_fingerprint),
        ("sample_digest", sample_digest),
        ("relevant_miss_digest", relevant_miss_digest),
    ):
        _validate_digest(value, label)
    return ManualCaptureState(
        schema_version=MANUAL_CAPTURE_SCHEMA_VERSION,
        remediation_revision=MANUAL_REMEDIATION_REVISION,
        capture_policy_version=MANUAL_CAPTURE_POLICY_VERSION,
        candidate_manifest_fingerprint=candidate_manifest_fingerprint,
        sample_digest=sample_digest,
        relevant_miss_digest=relevant_miss_digest,
        pages=(),
        poison_reason=None,
    )


def validate_source_url(*, expected: str, actual: str) -> None:
    if _canonical_search_url(expected) != _canonical_search_url(actual):
        raise ValueError("source URL does not match the exact scheduled search page")


def should_consume_raw_capture(*, requested: bool, state: ManualCaptureState) -> bool:
    """Delete raw HTML only after a clean capture; poisoned evidence must remain available."""
    return bool(requested and state.poison_reason is None)


def record_manual_page(
    *,
    state: ManualCaptureState,
    page: ManualPageEvidence,
    max_page: int,
) -> ManualCaptureState:
    _validate_state_shape(state)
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
        if page.page_index >= len(sweep_a):
            return replace(state, poison_reason="PAGE_BOUNDARY_DRIFT")
        expected_page = sweep_a[page.page_index]
        if page.vacancy_ids != expected_page.vacancy_ids:
            return replace(state, poison_reason="PAGE_SEQUENCE_DRIFT")
        if page.publication_keys != expected_page.publication_keys:
            return replace(state, poison_reason="PUBLICATION_KEY_DRIFT")

    prior_ids = {vacancy_id for existing in same_sweep for vacancy_id in existing.vacancy_ids}
    if prior_ids.intersection(page.vacancy_ids):
        raise ValueError("duplicate vacancy identity across pages in one sweep")

    updated = replace(state, pages=(*state.pages, page))
    if page.page_index == max_page and page.vacancy_ids:
        return replace(updated, poison_reason="NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE")
    if page.sweep is SweepName.B and not page.vacancy_ids:
        sweep_a = _partition_pages(
            state.pages,
            lane_id=page.lane_id,
            geography_lane_id=page.geography_lane_id,
            sweep=SweepName.A,
        )
        if page.page_index != sweep_a[-1].page_index:
            return replace(updated, poison_reason="PAGE_BOUNDARY_DRIFT")
    return updated


def compare_partition_sweeps(
    sweep_a: Sequence[ManualPageEvidence],
    sweep_b: Sequence[ManualPageEvidence],
) -> str | None:
    if not _sweep_complete(sweep_a) or not _sweep_complete(sweep_b):
        return "TERMINAL_EMPTY_MISSING"
    if len(sweep_a) != len(sweep_b):
        return "PAGE_BOUNDARY_DRIFT"
    for left, right in zip(sweep_a, sweep_b, strict=True):
        if left.page_index != right.page_index:
            return "PAGE_BOUNDARY_DRIFT"
        if left.vacancy_ids != right.vacancy_ids:
            return "PAGE_SEQUENCE_DRIFT"
        if left.publication_keys != right.publication_keys:
            return "PUBLICATION_KEY_DRIFT"
    return None


def validate_manual_state_history(
    *,
    state: ManualCaptureState,
    schedule: Sequence[CandidatePartition],
) -> None:
    """Replay structural invariants after loading local state; fail closed on tampering."""
    _validate_state_shape(state)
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

    no_empty_poison = state.poison_reason == "NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE"
    nonempty_max_page_found = False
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
            has_nonempty_max = bool(
                pages
                and pages[-1].page_index == partition.max_page
                and pages[-1].vacancy_ids
            )
            nonempty_max_page_found = nonempty_max_page_found or has_nonempty_max
            _validate_sweep_history(
                pages,
                max_page=partition.max_page,
                allow_nonempty_max=no_empty_poison,
            )
        if sweep_b and not _sweep_complete(sweep_a):
            raise ValueError("sweep B cannot exist before sweep A terminal empty boundary")
        if sweep_b:
            if len(sweep_b) > len(sweep_a):
                raise ValueError("PAGE_BOUNDARY_DRIFT in loaded manual state")
            for left, right in zip(sweep_a[: len(sweep_b)], sweep_b, strict=True):
                if left.vacancy_ids != right.vacancy_ids:
                    raise ValueError("PAGE_SEQUENCE_DRIFT in loaded manual state")
                if left.publication_keys != right.publication_keys:
                    raise ValueError("PUBLICATION_KEY_DRIFT in loaded manual state")
            if _sweep_complete(sweep_b):
                reason = compare_partition_sweeps(sweep_a, sweep_b)
                if reason is not None:
                    raise ValueError(f"{reason} in loaded manual state")

    if state.poison_reason is not None and state.poison_reason not in _KNOWN_POISON_REASONS:
        raise ValueError("manual remediation state has an unknown poison reason")
    if no_empty_poison and not nonempty_max_page_found:
        raise ValueError("no-empty-boundary poison lacks non-empty max-page evidence")


def next_capture_task(
    *,
    state: ManualCaptureState,
    schedule: Sequence[CandidatePartition],
) -> ManualCaptureTask | None:
    validate_manual_state_history(state=state, schedule=schedule)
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


def build_manual_report(
    *,
    state: ManualCaptureState,
    schedule: Sequence[CandidatePartition],
    decisions,
    geographies_by_vacancy: Mapping[str, Sequence[str]],
) -> ManualRemediationReport:
    validate_manual_state_history(state=state, schedule=schedule)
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
        if compare_partition_sweeps(sweep_a, sweep_b) is None:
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
        remediation_revision=MANUAL_REMEDIATION_REVISION,
        capture_policy_version=MANUAL_CAPTURE_POLICY_VERSION,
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


def write_manual_state(path: str | Path, state: ManualCaptureState) -> None:
    output = _validate_runtime_path(path, require_exists=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output.parent,
            prefix=".phase11-manual-remediation-",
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


def load_manual_state(path: str | Path) -> ManualCaptureState:
    source = _validate_runtime_path(path, require_exists=True)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("manual remediation state is not valid UTF-8 JSON") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("manual remediation state root must be an object")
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
        raise ValueError("manual remediation state has an unexpected schema")
    state = ManualCaptureState(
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
    _validate_state_shape(state)
    return state


def capture_saved_page(
    *,
    state: ManualCaptureState,
    schedule: Sequence[CandidatePartition],
    html_file: str | Path,
    source_url: str,
) -> ManualCaptureState:
    task = next_capture_task(state=state, schedule=schedule)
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
        query_id=f"p11manual-{task.lane_id}",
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
        transport="manual_browser_html",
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
    updated = record_manual_page(
        state=state,
        page=evidence,
        max_page=DEFAULT_REMEDIATION_CONTRACT.max_page,
    )
    validate_manual_state_history(state=updated, schedule=schedule)
    return updated


def _manual_context(
    *,
    phase9_store_path: str | Path,
    phase10_store_path: str | Path,
    base_manifest_path: str | Path,
    candidate_manifest_path: str | Path,
    attribution_state_path: str | Path,
):
    _, _, candidate, decisions, geographies, schedule = _prepare_context(
        phase9_store_path=phase9_store_path,
        phase10_store_path=phase10_store_path,
        base_manifest_path=base_manifest_path,
        candidate_manifest_path=candidate_manifest_path,
        attribution_state_path=attribution_state_path,
    )
    return candidate, decisions, geographies, schedule


def _expected_state(candidate) -> ManualCaptureState:
    return new_manual_capture_state(
        candidate_manifest_fingerprint=manifest_fingerprint(candidate),
        sample_digest=DEFAULT_REMEDIATION_CONTRACT.sample_digest,
        relevant_miss_digest=DEFAULT_REMEDIATION_CONTRACT.relevant_miss_digest,
    )


def _validate_state_context(
    state: ManualCaptureState,
    candidate,
    schedule: Sequence[CandidatePartition],
) -> None:
    expected = _expected_state(candidate)
    for field in (
        "schema_version",
        "remediation_revision",
        "capture_policy_version",
        "candidate_manifest_fingerprint",
        "sample_digest",
        "relevant_miss_digest",
    ):
        if getattr(state, field) != getattr(expected, field):
            raise Phase11IntegrityError(f"manual remediation state {field} drifted")
    validate_manual_state_history(state=state, schedule=schedule)


def _validate_raw_capture_file(path: Path) -> None:
    if not path.name.lower().endswith(_RAW_CAPTURE_SUFFIXES):
        raise ValueError("raw capture must use .hhraw.html or .hhraw.htm suffix")
    if path.is_symlink() or not path.is_file():
        raise ValueError("raw capture must be a regular non-symlink file")
    if path.stat().st_size > MAX_RAW_HTML_BYTES:
        raise ValueError("raw capture exceeds the bounded HTML size limit")


def _validate_state_shape(state: ManualCaptureState) -> None:
    if state.schema_version != MANUAL_CAPTURE_SCHEMA_VERSION:
        raise ValueError("unsupported manual remediation state schema")
    if state.remediation_revision != MANUAL_REMEDIATION_REVISION:
        raise ValueError("manual remediation revision drifted")
    if state.capture_policy_version != MANUAL_CAPTURE_POLICY_VERSION:
        raise ValueError("manual capture policy drifted")
    _validate_digest(state.candidate_manifest_fingerprint, "candidate_manifest_fingerprint")
    _validate_digest(state.sample_digest, "sample_digest")
    _validate_digest(state.relevant_miss_digest, "relevant_miss_digest")
    seen_keys: set[tuple[str, str, SweepName, int]] = set()
    for page in state.pages:
        _validate_page(page, max_page=DEFAULT_REMEDIATION_CONTRACT.max_page)
        key = (page.lane_id, page.geography_lane_id, page.sweep, page.page_index)
        if key in seen_keys:
            raise ValueError("duplicate manual page evidence key")
        seen_keys.add(key)


def _validate_sweep_history(
    pages: Sequence[ManualPageEvidence],
    *,
    max_page: int,
    allow_nonempty_max: bool = False,
) -> None:
    if not pages:
        return
    expected_indexes = tuple(range(len(pages)))
    actual_indexes = tuple(page.page_index for page in pages)
    if actual_indexes != expected_indexes:
        raise ValueError("manual capture pages must be sequential")
    seen_ids: set[str] = set()
    terminal_seen = False
    for page in pages:
        _validate_page(page, max_page=max_page)
        if terminal_seen:
            raise ValueError("cannot append after terminal empty page")
        if not page.vacancy_ids:
            terminal_seen = True
            continue
        overlap = seen_ids.intersection(page.vacancy_ids)
        if overlap:
            raise ValueError("duplicate vacancy identity across pages in one sweep")
        seen_ids.update(page.vacancy_ids)
    if (
        pages[-1].page_index == max_page
        and pages[-1].vacancy_ids
        and not allow_nonempty_max
    ):
        raise ValueError("non-empty max page requires poisoned no-empty-boundary state")


def _validate_page(page: ManualPageEvidence, *, max_page: int) -> None:
    if not page.lane_id or not page.geography_lane_id:
        raise ValueError("manual page lane/geography must be non-empty")
    if isinstance(page.page_index, bool) or not isinstance(page.page_index, int):
        raise ValueError("manual page index must be an integer")
    if page.page_index < 0 or page.page_index > max_page:
        raise ValueError("manual page index is outside the declared range")
    if len(page.vacancy_ids) != len(page.publication_keys):
        raise ValueError("publication evidence cardinality mismatch")
    if len(set(page.vacancy_ids)) != len(page.vacancy_ids):
        raise ValueError("duplicate vacancy identity within manual page")
    for vacancy_id in page.vacancy_ids:
        if not vacancy_id.isascii() or not vacancy_id.isdigit() or vacancy_id.startswith("0"):
            raise ValueError("invalid vacancy identity in manual capture")
    for key in page.publication_keys:
        if key is None:
            raise ValueError("publication key is required for every manual card")
        try:
            parsed = datetime.fromisoformat(key)
        except ValueError as exc:
            raise ValueError("publication key must be an ISO datetime") from exc
        if parsed.tzinfo is None:
            raise ValueError("publication key must be timezone-aware")


def _partition_pages(
    pages: Sequence[ManualPageEvidence],
    *,
    lane_id: str,
    geography_lane_id: str,
    sweep: SweepName,
) -> tuple[ManualPageEvidence, ...]:
    selected = tuple(
        page
        for page in pages
        if page.lane_id == lane_id
        and page.geography_lane_id == geography_lane_id
        and page.sweep is sweep
    )
    return tuple(sorted(selected, key=lambda page: page.page_index))


def _sweep_complete(pages: Sequence[ManualPageEvidence]) -> bool:
    return bool(pages) and not pages[-1].vacancy_ids


def _canonical_search_url(value: str) -> tuple[str, str, tuple[tuple[str, str], ...]]:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError("source URL must be bounded text")
    parsed = urlparse(value)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != "hh.ru":
        raise ValueError("source URL must use https://hh.ru")
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise ValueError("source URL contains unsupported components")
    if parsed.path.rstrip("/") != "/search/vacancy":
        raise ValueError("source URL must be an HH vacancy-search page")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("source URL contains an invalid port") from exc
    if port not in {None, 443}:
        raise ValueError("source URL must use the default HTTPS port")
    pairs: list[tuple[str, str]] = []
    for key, item in parse_qsl(parsed.query, keep_blank_values=True):
        if key == "page" and item == "0":
            continue
        pairs.append((key, item))
    return ("https", "/search/vacancy", tuple(sorted(pairs)))


def _page_from_mapping(value: object) -> ManualPageEvidence:
    if not isinstance(value, Mapping):
        raise ValueError("manual page evidence must be an object")
    expected = {
        "lane_id",
        "geography_lane_id",
        "sweep",
        "page_index",
        "vacancy_ids",
        "publication_keys",
    }
    if set(value) != expected:
        raise ValueError("manual page evidence has an unexpected schema")
    vacancy_ids = value["vacancy_ids"]
    publication_keys = value["publication_keys"]
    if not isinstance(vacancy_ids, list) or not isinstance(publication_keys, list):
        raise ValueError("manual page evidence sequences must be lists")
    try:
        sweep = SweepName(_require_str(value["sweep"], "sweep"))
    except ValueError as exc:
        raise ValueError("manual page sweep is unsupported") from exc
    page = ManualPageEvidence(
        lane_id=_require_str(value["lane_id"], "lane_id"),
        geography_lane_id=_require_str(value["geography_lane_id"], "geography_lane_id"),
        sweep=sweep,
        page_index=_require_int(value["page_index"], "page_index"),
        vacancy_ids=tuple(_require_str(item, "vacancy_id") for item in vacancy_ids),
        publication_keys=tuple(
            None if item is None else _require_str(item, "publication_key")
            for item in publication_keys
        ),
    )
    _validate_page(page, max_page=DEFAULT_REMEDIATION_CONTRACT.max_page)
    return page


def _validate_digest(value: str, label: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 71
        or not value.startswith("sha256:")
        or any(char not in "0123456789abcdef" for char in value[7:])
    ):
        raise ValueError(f"{label} must be a sha256 digest")


def _require_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be non-empty text")
    return value


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    return value


def _common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--phase9-store", required=True)
    parser.add_argument("--phase10-store", required=True)
    parser.add_argument("--phase8-manifest", required=True)
    parser.add_argument("--candidate-manifest", required=True)
    parser.add_argument("--attribution-state", required=True)
    parser.add_argument("--state-file", required=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase11-manual-remediate",
        description=(
            "No-network Phase 11 remediation using user-saved HH search HTML and exact double sweeps."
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


def _load_or_create_state(
    path: str | Path,
    candidate,
    schedule: Sequence[CandidatePartition],
) -> ManualCaptureState:
    state_path = _validate_runtime_path(path, require_exists=False)
    if state_path.exists():
        state = load_manual_state(state_path)
        _validate_state_context(state, candidate, schedule)
        return state
    state = _expected_state(candidate)
    validate_manual_state_history(state=state, schedule=schedule)
    write_manual_state(state_path, state)
    return state


def _write_safe_report(path: str | Path, payload: Mapping[str, object]) -> None:
    output = _validate_runtime_path(path, require_exists=False)
    if output.exists():
        raise ValueError("safe manual remediation report path must be new")
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output.parent,
            prefix=".phase11-manual-safe-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_name = handle.name
            json.dump(dict(payload), handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, output)
    finally:
        if temp_name is not None:
            temp = Path(temp_name)
            if temp.exists():
                temp.unlink()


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
        state = _load_or_create_state(args.state_file, candidate, schedule)
        if args.command == "preflight":
            payload = {
                "state": "PHASE11_MANUAL_REMEDIATION_PREFLIGHT_PASS",
                "remediation_revision": MANUAL_REMEDIATION_REVISION,
                "capture_policy_version": MANUAL_CAPTURE_POLICY_VERSION,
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
            task = next_capture_task(state=state, schedule=schedule)
            if task is None:
                report = build_manual_report(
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
            new_state = capture_saved_page(
                state=state,
                schedule=schedule,
                html_file=args.html_file,
                source_url=args.source_url,
            )
            write_manual_state(args.state_file, new_state)
            if should_consume_raw_capture(requested=args.consume_raw_html, state=new_state):
                _validate_runtime_path(args.html_file, require_exists=True).unlink()
            report = build_manual_report(
                state=new_state,
                schedule=schedule,
                decisions=decisions,
                geographies_by_vacancy=geographies,
            )
            payload = {
                "state": "PHASE11_MANUAL_REMEDIATION_CAPTURE_RECORDED",
                "captured_page_count": len(new_state.pages),
                "complete_sweep_count": report.complete_sweep_count,
                "stable_partition_count": report.stable_partition_count,
                "poison_reason": new_state.poison_reason,
                "network_requests_performed": 0,
            }
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0 if new_state.poison_reason is None else 3
        report = build_manual_report(
            state=state,
            schedule=schedule,
            decisions=decisions,
            geographies_by_vacancy=geographies,
        )
        _write_safe_report(args.output_json, report.as_dict())
        print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
        return 0 if report.passed else 3
    except (ValueError, OSError, Phase2Error, Phase8InputError, Phase11IntegrityError) as exc:
        print(f"PHASE11_MANUAL_REMEDIATION_ERROR: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
