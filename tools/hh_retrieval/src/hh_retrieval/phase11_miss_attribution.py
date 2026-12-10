from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from html import unescape
from pathlib import Path

from .phase8 import Phase8InputError, Phase8ScopeManifest, load_manifest, manifest_fingerprint
from .phase10 import FullJDEvidence, GroundTruthLabel, GroundTruthOrigin
from .phase11 import (
    DEFAULT_PHASE11_CONTRACT,
    Phase10ReadOnlyAuditStore,
    Phase11AuditState,
    Phase11InputError,
    Phase11IntegrityError,
    Phase9ReadOnlyStore,
    build_audit_report,
    reconstruct_control_sample,
)


PHASE11_ATTRIBUTION_SCHEMA_VERSION = 1
PHASE11_ATTRIBUTION_SCOPE_REVISION = "phase11-miss-attribution-v1"
DEFAULT_LOCAL_STATE_PATH = Path(".runtime/phase11-miss-attribution-local.json")
DEFAULT_EXECUTED_LANE_IDS = frozenset(
    query_id.removeprefix("p9-") for query_id in DEFAULT_PHASE11_CONTRACT.precision_query_ids
)
_SAFE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_HTML_TAG = re.compile(r"<[^>]+>")


class AttributionClass(str, Enum):
    EXISTING_LANE_NOT_EXECUTED = "EXISTING_LANE_NOT_EXECUTED"
    EXISTING_LANE_EXECUTED_BUT_MISSED = "EXISTING_LANE_EXECUTED_BUT_MISSED"
    NEW_LANE_REQUIRED = "NEW_LANE_REQUIRED"


@dataclass(frozen=True, slots=True)
class RelevantMiss:
    vacancy_id: str
    evidence_digest: str
    reason_code: str


@dataclass(frozen=True, slots=True)
class AttributionDecision:
    vacancy_id: str
    evidence_digest: str
    reason_code: str
    lane_id: str | None
    attribution_class: AttributionClass


@dataclass(frozen=True, slots=True)
class AttributionState:
    schema_version: int
    scope_revision: str
    phase8_manifest_fingerprint: str
    sample_digest: str
    relevant_miss_digest: str
    decisions: tuple[AttributionDecision, ...]


@dataclass(frozen=True, slots=True)
class AttributionSummary:
    state: str
    scope_revision: str
    phase8_manifest_fingerprint: str
    sample_digest: str
    relevant_miss_digest: str
    relevant_miss_count: int
    attributed_count: int
    remaining_count: int
    existing_lane_not_executed_count: int
    existing_lane_executed_but_missed_count: int
    new_lane_required_count: int
    lane_counts: dict[str, int]
    new_lane_required_by_track: dict[str, int]
    matrix_revision_required: bool
    new_semantic_lane_required: bool
    existing_lane_rerun_required: bool
    blocking_reasons: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return self.remaining_count == 0

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "scope_revision": self.scope_revision,
            "phase8_manifest_fingerprint": self.phase8_manifest_fingerprint,
            "sample_digest": self.sample_digest,
            "relevant_miss_digest": self.relevant_miss_digest,
            "relevant_miss_count": self.relevant_miss_count,
            "attributed_count": self.attributed_count,
            "remaining_count": self.remaining_count,
            "existing_lane_not_executed_count": self.existing_lane_not_executed_count,
            "existing_lane_executed_but_missed_count": self.existing_lane_executed_but_missed_count,
            "new_lane_required_count": self.new_lane_required_count,
            "lane_counts": dict(sorted(self.lane_counts.items())),
            "new_lane_required_by_track": {
                key: self.new_lane_required_by_track[key]
                for key in ("project", "delivery", "implementation")
            },
            "matrix_revision_required": self.matrix_revision_required,
            "new_semantic_lane_required": self.new_semantic_lane_required,
            "existing_lane_rerun_required": self.existing_lane_rerun_required,
            "blocking_reasons": list(self.blocking_reasons),
        }


@dataclass(frozen=True, slots=True)
class AttributionReviewResult:
    processed_count: int
    already_attributed_count: int
    remaining_count: int
    stopped_by_user: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "state": (
                "PHASE11_MISS_ATTRIBUTION_REVIEW_COMPLETE"
                if self.remaining_count == 0
                else "PHASE11_MISS_ATTRIBUTION_REVIEW_STOPPED"
            ),
            "processed_count": self.processed_count,
            "already_attributed_count": self.already_attributed_count,
            "remaining_count": self.remaining_count,
            "stopped_by_user": self.stopped_by_user,
        }


def classify_lane_choice(
    *,
    lane_id: str | None,
    manifest: Phase8ScopeManifest,
    executed_lane_ids: frozenset[str] = DEFAULT_EXECUTED_LANE_IDS,
) -> AttributionClass:
    lane_ids = {lane.lane_id for lane in manifest.precision_lanes}
    unknown_executed = executed_lane_ids - lane_ids
    if unknown_executed:
        raise ValueError("executed Phase 9 lane is absent from the frozen Phase 8 manifest")
    if lane_id is None:
        return AttributionClass.NEW_LANE_REQUIRED
    if lane_id not in lane_ids:
        raise ValueError("unknown Phase 8 precision lane")
    if lane_id in executed_lane_ids:
        return AttributionClass.EXISTING_LANE_EXECUTED_BUT_MISSED
    return AttributionClass.EXISTING_LANE_NOT_EXECUTED


def new_attribution_state(
    *,
    manifest: Phase8ScopeManifest,
    sample_digest: str,
    relevant_miss_digest: str,
) -> AttributionState:
    _validate_digest(sample_digest, "sample_digest")
    _validate_digest(relevant_miss_digest, "relevant_miss_digest")
    return AttributionState(
        schema_version=PHASE11_ATTRIBUTION_SCHEMA_VERSION,
        scope_revision=DEFAULT_PHASE11_CONTRACT.scope_revision,
        phase8_manifest_fingerprint=manifest_fingerprint(manifest),
        sample_digest=sample_digest,
        relevant_miss_digest=relevant_miss_digest,
        decisions=(),
    )


def record_attribution(
    *,
    state: AttributionState,
    miss: RelevantMiss,
    lane_id: str | None,
    manifest: Phase8ScopeManifest,
) -> AttributionState:
    _validate_state_header(
        state,
        manifest=manifest,
        sample_digest=state.sample_digest,
        relevant_miss_digest=state.relevant_miss_digest,
    )
    _validate_miss(miss)
    if any(item.vacancy_id == miss.vacancy_id for item in state.decisions):
        raise ValueError("relevant miss is already attributed")
    attribution_class = classify_lane_choice(lane_id=lane_id, manifest=manifest)
    decision = AttributionDecision(
        vacancy_id=miss.vacancy_id,
        evidence_digest=miss.evidence_digest,
        reason_code=miss.reason_code,
        lane_id=lane_id,
        attribution_class=attribution_class,
    )
    decisions = tuple(sorted((*state.decisions, decision), key=lambda item: int(item.vacancy_id)))
    return replace(state, decisions=decisions)


def collect_relevant_misses(
    *,
    selection: object,
    phase10_store: Phase10ReadOnlyAuditStore,
) -> tuple[tuple[RelevantMiss, ...], str, str]:
    audit = build_audit_report(selection=selection, phase10_store=phase10_store)
    if audit.state is not Phase11AuditState.COMPLETE:
        raise Phase11IntegrityError("Phase 11 audit must be complete before miss attribution.")

    selected_ids = getattr(selection, "selected_ids", None)
    safe_summary = getattr(selection, "safe_summary", None)
    if not isinstance(selected_ids, tuple) or not callable(safe_summary):
        raise Phase11IntegrityError("Phase 11 selection contract is invalid for attribution.")

    misses: list[RelevantMiss] = []
    for vacancy_id in selected_ids:
        judgments = tuple(
            item
            for item in phase10_store.judgments(vacancy_id)
            if item.origin is GroundTruthOrigin.CONTROL_ONLY
        )
        if len(judgments) != 1:
            raise Phase11IntegrityError("Phase 11 control judgment cardinality changed after audit.")
        judgment = judgments[0]
        if judgment.label is not GroundTruthLabel.RELEVANT:
            continue
        evidence = phase10_store.evidence_by_digest(judgment.evidence_digest)
        if evidence is None or evidence.vacancy_id != vacancy_id:
            raise Phase11IntegrityError("Relevant miss is not bound to its exact Phase 10 evidence.")
        misses.append(
            RelevantMiss(
                vacancy_id=vacancy_id,
                evidence_digest=judgment.evidence_digest,
                reason_code=judgment.reason_code,
            )
        )

    if len(misses) != audit.relevant_miss_count:
        raise Phase11IntegrityError("Relevant miss count drifted after Phase 11 summarize.")
    summary = safe_summary()
    sample_digest = str(summary["selected_ids_digest"])
    return tuple(misses), sample_digest, audit.relevant_miss_digest


def build_attribution_summary(
    *,
    state: AttributionState,
    misses: Sequence[RelevantMiss],
    manifest: Phase8ScopeManifest,
    sample_digest: str,
    relevant_miss_digest: str,
) -> AttributionSummary:
    _validate_state_header(
        state,
        manifest=manifest,
        sample_digest=sample_digest,
        relevant_miss_digest=relevant_miss_digest,
    )
    miss_by_id: dict[str, RelevantMiss] = {}
    for miss in misses:
        _validate_miss(miss)
        if miss.vacancy_id in miss_by_id:
            raise ValueError("duplicate relevant miss identity")
        miss_by_id[miss.vacancy_id] = miss

    decision_by_id: dict[str, AttributionDecision] = {}
    lane_counts: dict[str, int] = {}
    track_counts = {"project": 0, "delivery": 0, "implementation": 0}
    not_executed = 0
    executed_but_missed = 0
    new_required = 0

    for decision in state.decisions:
        _validate_decision(decision)
        if decision.vacancy_id in decision_by_id:
            raise ValueError("duplicate attribution decision identity")
        miss = miss_by_id.get(decision.vacancy_id)
        if miss is None:
            raise ValueError("attribution state contains a decision outside current relevant misses")
        if decision.evidence_digest != miss.evidence_digest or decision.reason_code != miss.reason_code:
            raise ValueError("attribution decision evidence or reason drifted")
        expected_class = classify_lane_choice(lane_id=decision.lane_id, manifest=manifest)
        if decision.attribution_class is not expected_class:
            raise ValueError("attribution class does not match the selected lane")
        decision_by_id[decision.vacancy_id] = decision

        if decision.attribution_class is AttributionClass.EXISTING_LANE_NOT_EXECUTED:
            not_executed += 1
            assert decision.lane_id is not None
            lane_counts[decision.lane_id] = lane_counts.get(decision.lane_id, 0) + 1
        elif decision.attribution_class is AttributionClass.EXISTING_LANE_EXECUTED_BUT_MISSED:
            executed_but_missed += 1
            assert decision.lane_id is not None
            lane_counts[decision.lane_id] = lane_counts.get(decision.lane_id, 0) + 1
        else:
            new_required += 1
            track_counts[_track_from_reason(decision.reason_code)] += 1

    remaining = len(miss_by_id) - len(decision_by_id)
    if remaining < 0:
        raise ValueError("attribution decisions exceed relevant miss count")
    blocking = () if remaining == 0 else ("PENDING_MISS_ATTRIBUTION",)
    return AttributionSummary(
        state=(
            "PHASE11_MISS_ATTRIBUTION_COMPLETE"
            if remaining == 0
            else "PHASE11_MISS_ATTRIBUTION_INCOMPLETE"
        ),
        scope_revision=PHASE11_ATTRIBUTION_SCOPE_REVISION,
        phase8_manifest_fingerprint=manifest_fingerprint(manifest),
        sample_digest=sample_digest,
        relevant_miss_digest=relevant_miss_digest,
        relevant_miss_count=len(miss_by_id),
        attributed_count=len(decision_by_id),
        remaining_count=remaining,
        existing_lane_not_executed_count=not_executed,
        existing_lane_executed_but_missed_count=executed_but_missed,
        new_lane_required_count=new_required,
        lane_counts=lane_counts,
        new_lane_required_by_track=track_counts,
        matrix_revision_required=bool(miss_by_id),
        new_semantic_lane_required=new_required > 0,
        existing_lane_rerun_required=(not_executed + executed_but_missed) > 0,
        blocking_reasons=blocking,
    )


def write_local_attribution_state(path: str | Path, state: AttributionState) -> None:
    output = _validate_runtime_path(path, require_exists=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.parent.is_symlink():
        raise ValueError("local attribution state parent must not be a symbolic link")
    payload = _state_to_mapping(state)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output.parent,
            prefix=".phase11-attribution-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_name = handle.name
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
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
            temp_path = Path(temp_name)
            if temp_path.exists():
                temp_path.unlink()


def load_local_attribution_state(path: str | Path) -> AttributionState:
    source = _validate_runtime_path(path, require_exists=True)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("local attribution state is not valid UTF-8 JSON") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("local attribution state root must be an object")
    expected = {
        "schema_version",
        "scope_revision",
        "phase8_manifest_fingerprint",
        "sample_digest",
        "relevant_miss_digest",
        "decisions",
    }
    if set(raw) != expected:
        raise ValueError("local attribution state has an unexpected schema")
    decisions_raw = raw["decisions"]
    if not isinstance(decisions_raw, list):
        raise ValueError("local attribution decisions must be a list")
    decisions = tuple(_decision_from_mapping(item) for item in decisions_raw)
    state = AttributionState(
        schema_version=_require_int(raw["schema_version"], "schema_version"),
        scope_revision=_require_str(raw["scope_revision"], "scope_revision"),
        phase8_manifest_fingerprint=_require_str(
            raw["phase8_manifest_fingerprint"], "phase8_manifest_fingerprint"
        ),
        sample_digest=_require_str(raw["sample_digest"], "sample_digest"),
        relevant_miss_digest=_require_str(raw["relevant_miss_digest"], "relevant_miss_digest"),
        decisions=decisions,
    )
    _validate_loaded_state(state)
    return state


def write_safe_attribution_report(path: str | Path, report: AttributionSummary) -> None:
    output = Path(path)
    if output.is_symlink():
        raise ValueError("safe attribution report must not be a symbolic link")
    if output.exists():
        raise ValueError("refusing to overwrite an existing safe attribution report")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def review_relevant_misses(
    *,
    state: AttributionState,
    state_path: str | Path,
    misses: Sequence[RelevantMiss],
    phase10_store: Phase10ReadOnlyAuditStore,
    manifest: Phase8ScopeManifest,
    max_items: int,
    input_fn=input,
    output_fn=print,
) -> AttributionReviewResult:
    if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= 100:
        raise ValueError("miss attribution max_items must be an integer from 1 to 100")
    existing = {item.vacancy_id for item in state.decisions}
    processed = 0
    already = 0
    stopped = False
    current = state
    lanes = tuple(manifest.precision_lanes)

    for miss in misses:
        if miss.vacancy_id in existing:
            already += 1
            continue
        if processed >= max_items:
            break
        evidence = phase10_store.evidence_by_digest(miss.evidence_digest)
        if evidence is None or evidence.vacancy_id != miss.vacancy_id:
            raise Phase11IntegrityError("Relevant miss exact evidence disappeared before attribution.")
        _render_local_attribution(evidence, miss.reason_code, lanes, output_fn=output_fn)
        lane_id, should_stop = _prompt_lane_choice(lanes, input_fn=input_fn, output_fn=output_fn)
        if should_stop:
            stopped = True
            break
        current = record_attribution(
            state=current,
            miss=miss,
            lane_id=lane_id,
            manifest=manifest,
        )
        write_local_attribution_state(state_path, current)
        existing.add(miss.vacancy_id)
        processed += 1

    remaining = len(misses) - len(current.decisions)
    return AttributionReviewResult(
        processed_count=processed,
        already_attributed_count=already,
        remaining_count=remaining,
        stopped_by_user=stopped,
    )


def _render_local_attribution(
    evidence: FullJDEvidence,
    reason_code: str,
    lanes: Sequence[object],
    *,
    output_fn,
) -> None:
    plain_jd = " ".join(_HTML_TAG.sub(" ", unescape(evidence.description)).split())
    output_fn("")
    output_fn("=" * 72)
    output_fn("PHASE 11 — локальная атрибуция confirmed miss")
    output_fn(f"Вакансия: {evidence.title}")
    output_fn(f"Компания: {evidence.company_name}")
    output_fn(f"Ground-truth track: {_track_from_reason(reason_code)}")
    output_fn("")
    output_fn(plain_jd)
    output_fn("")
    output_fn("Существующие Phase 8 precision lanes:")
    for index, lane in enumerate(lanes, start=1):
        lane_id = getattr(lane, "lane_id")
        search_text = getattr(lane, "search_text")
        marker = "RUN03" if lane_id in DEFAULT_EXECUTED_LANE_IDS else "NOT-RUN03"
        output_fn(f"{index:>2}. [{marker}] {lane_id} | {search_text}")
    output_fn("")
    output_fn(
        "Выберите существующий lane, который должен был находить такую вакансию. "
        "n = ни один существующий lane не подходит; q = остановить сессию."
    )


def _prompt_lane_choice(lanes: Sequence[object], *, input_fn, output_fn) -> tuple[str | None, bool]:
    while True:
        value = input_fn("Phase11 attribution [1..15/n/q]: ").strip().lower()
        if value == "q":
            return None, True
        if value == "n":
            return None, False
        if value.isascii() and value.isdigit():
            index = int(value)
            if 1 <= index <= len(lanes):
                return str(getattr(lanes[index - 1], "lane_id")), False
        output_fn(f"Некорректный выбор. Допустимы: 1..{len(lanes)}, n, q.")


def _validate_state_header(
    state: AttributionState,
    *,
    manifest: Phase8ScopeManifest,
    sample_digest: str,
    relevant_miss_digest: str,
) -> None:
    _validate_loaded_state(state)
    _validate_digest(sample_digest, "sample_digest")
    _validate_digest(relevant_miss_digest, "relevant_miss_digest")
    if state.scope_revision != DEFAULT_PHASE11_CONTRACT.scope_revision:
        raise ValueError("attribution state Phase 11 scope revision drifted")
    if state.phase8_manifest_fingerprint != manifest_fingerprint(manifest):
        raise ValueError("attribution state Phase 8 manifest fingerprint drifted")
    if state.sample_digest != sample_digest:
        raise ValueError("attribution state frozen sample digest drifted")
    if state.relevant_miss_digest != relevant_miss_digest:
        raise ValueError("attribution state relevant miss digest drifted")


def _validate_loaded_state(state: AttributionState) -> None:
    if state.schema_version != PHASE11_ATTRIBUTION_SCHEMA_VERSION:
        raise ValueError("unsupported local attribution state schema version")
    _validate_digest(state.phase8_manifest_fingerprint, "phase8_manifest_fingerprint")
    _validate_digest(state.sample_digest, "sample_digest")
    _validate_digest(state.relevant_miss_digest, "relevant_miss_digest")
    seen: set[str] = set()
    for decision in state.decisions:
        _validate_decision(decision)
        if decision.vacancy_id in seen:
            raise ValueError("duplicate attribution decision identity")
        seen.add(decision.vacancy_id)


def _validate_miss(miss: RelevantMiss) -> None:
    _validate_vacancy_id(miss.vacancy_id)
    _validate_digest(miss.evidence_digest, "evidence_digest")
    _track_from_reason(miss.reason_code)


def _validate_decision(decision: AttributionDecision) -> None:
    _validate_vacancy_id(decision.vacancy_id)
    _validate_digest(decision.evidence_digest, "evidence_digest")
    _track_from_reason(decision.reason_code)
    if decision.lane_id is not None and not decision.lane_id:
        raise ValueError("attribution lane_id must not be empty")
    if decision.attribution_class is AttributionClass.NEW_LANE_REQUIRED and decision.lane_id is not None:
        raise ValueError("NEW_LANE_REQUIRED must not store a lane_id")
    if decision.attribution_class is not AttributionClass.NEW_LANE_REQUIRED and decision.lane_id is None:
        raise ValueError("existing-lane attribution requires a lane_id")


def _track_from_reason(reason_code: str) -> str:
    mapping = {
        "phase11-project": "project",
        "phase11-delivery": "delivery",
        "phase11-implementation": "implementation",
    }
    try:
        return mapping[reason_code]
    except KeyError as exc:
        raise ValueError("relevant miss has an unsupported Phase 11 reason code") from exc


def _validate_digest(value: str, name: str) -> None:
    if not isinstance(value, str) or not _SAFE_DIGEST.fullmatch(value):
        raise ValueError(f"invalid {name}")


def _validate_vacancy_id(value: str) -> None:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or value.startswith("0"):
        raise ValueError("invalid vacancy identity in local attribution state")


def _validate_runtime_path(path: str | Path, *, require_exists: bool) -> Path:
    output = Path(path)
    if ".." in output.parts:
        raise ValueError("local attribution state must not escape .runtime")
    runtime_positions = [index for index, part in enumerate(output.parts) if part == ".runtime"]
    if len(runtime_positions) != 1:
        raise ValueError("local attribution state must live under exactly one .runtime directory")

    runtime_index = runtime_positions[0]
    runtime_root = Path(*output.parts[: runtime_index + 1])
    if runtime_root.is_symlink():
        raise ValueError("local attribution state .runtime must not be a symbolic link")

    current = runtime_root
    for part in output.parts[runtime_index + 1 : -1]:
        current = current / part
        if current.is_symlink():
            raise ValueError("local attribution state path must not traverse a symbolic link")

    try:
        output.resolve(strict=False).relative_to(runtime_root.resolve(strict=False))
    except ValueError as exc:
        raise ValueError("local attribution state must not escape .runtime") from exc

    if output.is_symlink():
        raise ValueError("local attribution state must not be a symbolic link")
    if require_exists and not output.is_file():
        raise ValueError("local attribution state file does not exist")
    if not require_exists and output.exists() and not output.is_file():
        raise ValueError("local attribution state path is not a regular file")
    return output


def _state_to_mapping(state: AttributionState) -> dict[str, object]:
    _validate_loaded_state(state)
    return {
        "schema_version": state.schema_version,
        "scope_revision": state.scope_revision,
        "phase8_manifest_fingerprint": state.phase8_manifest_fingerprint,
        "sample_digest": state.sample_digest,
        "relevant_miss_digest": state.relevant_miss_digest,
        "decisions": [
            {
                "vacancy_id": item.vacancy_id,
                "evidence_digest": item.evidence_digest,
                "reason_code": item.reason_code,
                "lane_id": item.lane_id,
                "attribution_class": item.attribution_class.value,
            }
            for item in state.decisions
        ],
    }


def _decision_from_mapping(value: object) -> AttributionDecision:
    if not isinstance(value, Mapping):
        raise ValueError("local attribution decision must be an object")
    expected = {"vacancy_id", "evidence_digest", "reason_code", "lane_id", "attribution_class"}
    if set(value) != expected:
        raise ValueError("local attribution decision has an unexpected schema")
    lane_raw = value["lane_id"]
    if lane_raw is not None and not isinstance(lane_raw, str):
        raise ValueError("local attribution lane_id must be a string or null")
    try:
        attribution_class = AttributionClass(_require_str(value["attribution_class"], "attribution_class"))
    except ValueError as exc:
        raise ValueError("local attribution class is invalid") from exc
    decision = AttributionDecision(
        vacancy_id=_require_str(value["vacancy_id"], "vacancy_id"),
        evidence_digest=_require_str(value["evidence_digest"], "evidence_digest"),
        reason_code=_require_str(value["reason_code"], "reason_code"),
        lane_id=lane_raw,
        attribution_class=attribution_class,
    )
    _validate_decision(decision)
    return decision


def _require_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"local attribution {name} must be a string")
    return value


def _require_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"local attribution {name} must be an integer")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase11-miss-attribution",
        description="User-local attribution of confirmed Phase 11 misses to existing Phase 8 lanes.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("review", "Review confirmed misses locally against all Phase 8 precision lanes."),
        ("summarize", "Build a safe aggregate miss-attribution report."),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--phase9-store", required=True)
        command.add_argument("--phase10-store", required=True)
        command.add_argument("--phase8-manifest", required=True)
        command.add_argument("--run-id", default=DEFAULT_PHASE11_CONTRACT.phase9_run_id)
        command.add_argument("--state-file", default=str(DEFAULT_LOCAL_STATE_PATH))
        if name == "review":
            command.add_argument("--max-items", type=int, default=19)
        else:
            command.add_argument("--output-json", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        manifest = load_manifest(args.phase8_manifest)
        phase9_store = Phase9ReadOnlyStore(args.phase9_store)
        selection = reconstruct_control_sample(
            seen_store=phase9_store,
            manifest=manifest,
            run_id=args.run_id,
        )
        phase10_store = Phase10ReadOnlyAuditStore(args.phase10_store)
        misses, sample_digest, relevant_miss_digest = collect_relevant_misses(
            selection=selection,
            phase10_store=phase10_store,
        )

        state_path = Path(args.state_file)
        if state_path.exists():
            state = load_local_attribution_state(state_path)
        else:
            state = new_attribution_state(
                manifest=manifest,
                sample_digest=sample_digest,
                relevant_miss_digest=relevant_miss_digest,
            )
            write_local_attribution_state(state_path, state)

        build_attribution_summary(
            state=state,
            misses=misses,
            manifest=manifest,
            sample_digest=sample_digest,
            relevant_miss_digest=relevant_miss_digest,
        )

        if args.command == "review":
            result = review_relevant_misses(
                state=state,
                state_path=state_path,
                misses=misses,
                phase10_store=phase10_store,
                manifest=manifest,
                max_items=args.max_items,
            )
            print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
            return 0

        summary = build_attribution_summary(
            state=load_local_attribution_state(state_path),
            misses=misses,
            manifest=manifest,
            sample_digest=sample_digest,
            relevant_miss_digest=relevant_miss_digest,
        )
        write_safe_attribution_report(args.output_json, summary)
        print(json.dumps({"state": summary.state}, sort_keys=True))
        return 0 if summary.complete else 3
    except (ValueError, Phase8InputError, Phase11InputError) as exc:
        print(f"PHASE11_ATTRIBUTION_INPUT_ERROR: {exc}", file=sys.stderr)
        return 2
    except Phase11IntegrityError as exc:
        print(f"PHASE11_ATTRIBUTION_INTEGRITY_ERROR: {exc}", file=sys.stderr)
        return 3
    except OSError:
        print("PHASE11_ATTRIBUTION_ERROR: local file operation failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE11_ATTRIBUTION_ERROR: miss attribution failed safely.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
