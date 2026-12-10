from __future__ import annotations

import json
import os
import secrets
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, Sequence

from .qualification_codex import is_supported_codex_cli_version, is_supported_semantic_model
from .qualification_codex import (
    ADAPTER_REF,
    CONTRACT_DIGEST,
    MODEL,
    REASONING,
)
from .qualification_config import load_qualification_config
from .qualification_inputs import (
    CandidateBatchSource,
    PipelineSnapshot,
    TextContext,
    apply_duplicate_history,
    load_latest_candidate_batch,
    load_pipeline_snapshot,
    load_policy_context,
    load_profile_context,
    newest_first,
)
from .qualification_models import (
    DuplicateState,
    QualificationCandidate,
    SemanticDecision,
)
from .qualification_semantic import (
    SemanticAdapterConfig,
    SemanticAdapterResult,
    SubprocessSemanticAdapter,
    strict_json,
    validate_runtime_metadata,
    validate_semantic_response,
)
from .qualification_state import (
    QualificationStateError,
    default_qualification_root,
    read_decisions_bytes,
    read_qualification_manifest,
    validate_qualification_root,
)

LIVE_EVAL_SCHEMA_VERSION = 1
LIVE_EVAL_TARGET = 100
LIVE_EVAL_REUSE = 20
LIVE_EVAL_CHUNK = 20
_MAX_REPORT_BYTES = 2 * 1024 * 1024
_DECISION_BY_REASON = {
    "CARD_SCOPE_MATCH": "ACTIONABLE",
    "CARD_SCOPE_MISMATCH": "SKIP_SCOPE",
    "CARD_AMBIGUOUS": "HOLD_VERIFY",
    "GEOGRAPHY_UNKNOWN": "HOLD_VERIFY",
    "MATERIAL_GAP": "HOLD_VERIFY",
}


class LiveEvalError(RuntimeError):
    """Raised when the evaluation-only live sample cannot be trusted."""


class SemanticEvaluator(Protocol):
    def evaluate(
        self,
        *,
        candidates: Sequence[QualificationCandidate],
        policy: TextContext,
        profile: TextContext,
    ) -> SemanticAdapterResult: ...


@dataclass(frozen=True, slots=True)
class ReusableBaseline:
    qualification_id: str
    decisions: tuple[SemanticDecision, ...]
    runtime_metadata: dict[str, object]


@dataclass(frozen=True, slots=True)
class LiveEvalOutcome:
    sample: tuple[QualificationCandidate, ...]
    decisions: tuple[SemanticDecision, ...]
    batch_metadata: tuple[dict[str, object], ...]
    baseline: ReusableBaseline


def run_live_eval_100(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    now: datetime | None = None,
    semantic_evaluator: SemanticEvaluator | None = None,
) -> tuple[dict[str, object], Path]:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    source = load_latest_candidate_batch(operator_root)
    if source.candidate_batch_digest is None or not source.candidates:
        raise LiveEvalError("A non-empty completed CandidateBatch is required.")

    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    config = load_qualification_config(qroot, config_path)
    if config.jit_limit != LIVE_EVAL_CHUNK:
        raise LiveEvalError("Production qualification jit_limit must remain 20 for this evaluation.")

    pipeline = load_pipeline_snapshot(
        config.pipeline_snapshot,
        now=current,
        max_age_hours=config.pipeline_snapshot_max_age_hours,
    )
    profile = load_profile_context(config.profile_context)
    policy = load_policy_context(repo_root)

    ordered = newest_first(apply_duplicate_history(source.candidates, pipeline.records))
    eligible = tuple(
        candidate
        for candidate in ordered
        if candidate.duplicate_state is not DuplicateState.EXACT_HISTORY_DUPLICATE
    )
    if len(eligible) < LIVE_EVAL_TARGET:
        raise LiveEvalError(
            f"At least {LIVE_EVAL_TARGET} non-duplicate candidates are required for live evaluation."
        )

    baseline = _load_reusable_baseline(
        qroot=qroot,
        expected_candidates=eligible[:LIVE_EVAL_REUSE],
        ordered_count=len(ordered),
        source=source,
        pipeline=pipeline,
        policy=policy,
        profile=profile,
    )

    evaluator = semantic_evaluator
    if evaluator is None:
        evaluator = SubprocessSemanticAdapter(
            SemanticAdapterConfig(
                command=config.semantic_adapter,
                timeout_seconds=config.semantic_timeout_seconds,
            )
        )

    outcome = evaluate_live_sample(
        candidates=eligible,
        baseline=baseline,
        semantic_evaluator=evaluator,
        policy=policy,
        profile=profile,
    )
    report = _build_report(
        outcome=outcome,
        source=source,
        pipeline=pipeline,
        policy=policy,
        profile=profile,
        completed_at=current,
    )
    path = write_live_eval_report(qroot, report, now=current)
    return report, path


def evaluate_live_sample(
    *,
    candidates: Sequence[QualificationCandidate],
    baseline: ReusableBaseline,
    semantic_evaluator: SemanticEvaluator,
    policy: TextContext,
    profile: TextContext,
) -> LiveEvalOutcome:
    if len(candidates) < LIVE_EVAL_TARGET:
        raise LiveEvalError("Live evaluation requires at least 100 ordered candidates.")
    sample = tuple(candidates[:LIVE_EVAL_TARGET])
    expected_reuse_ids = tuple(candidate.vacancy_id for candidate in sample[:LIVE_EVAL_REUSE])
    baseline_ids = tuple(decision.vacancy_id for decision in baseline.decisions)
    if baseline_ids != expected_reuse_ids:
        raise LiveEvalError("Reusable 20-card baseline identity/order does not match current sample.")
    if len(baseline.decisions) != LIVE_EVAL_REUSE:
        raise LiveEvalError("Reusable baseline must contain exactly 20 semantic decisions.")
    _validate_runtime_contract(baseline.runtime_metadata)
    for candidate, decision in zip(sample[:LIVE_EVAL_REUSE], baseline.decisions, strict=True):
        _validate_decision_contract(candidate, decision)

    decisions = list(baseline.decisions)
    batch_metadata: list[dict[str, object]] = []
    for start in range(LIVE_EVAL_REUSE, LIVE_EVAL_TARGET, LIVE_EVAL_CHUNK):
        batch = sample[start : start + LIVE_EVAL_CHUNK]
        if len(batch) != LIVE_EVAL_CHUNK:
            raise LiveEvalError("Evaluation chunk is unexpectedly incomplete.")
        result = semantic_evaluator.evaluate(candidates=batch, policy=policy, profile=profile)
        if result.adapter_ref != ADAPTER_REF or result.model_ref != MODEL:
            raise LiveEvalError("Semantic adapter/model identity changed during live evaluation.")
        if result.runtime_metadata is None:
            raise LiveEvalError("Semantic runtime metadata is missing from live evaluation.")
        _validate_runtime_contract(result.runtime_metadata)
        expected_ids = tuple(candidate.vacancy_id for candidate in batch)
        actual_ids = tuple(decision.vacancy_id for decision in result.decisions)
        if actual_ids != expected_ids:
            raise LiveEvalError("Semantic decision identity/order disagrees with evaluation chunk.")
        for candidate, decision in zip(batch, result.decisions, strict=True):
            _validate_decision_contract(candidate, decision)
        decisions.extend(result.decisions)
        batch_metadata.append(dict(result.runtime_metadata))

    if len(decisions) != LIVE_EVAL_TARGET:
        raise LiveEvalError("Live evaluation did not conserve the 100-card sample.")
    return LiveEvalOutcome(
        sample=sample,
        decisions=tuple(decisions),
        batch_metadata=tuple(batch_metadata),
        baseline=baseline,
    )


def write_live_eval_report(
    qualification_root: Path,
    report: dict[str, object],
    *,
    now: datetime | None = None,
) -> Path:
    root = qualification_root.resolve(strict=True)
    evals_root = root / "evals"
    if evals_root.exists() and evals_root.is_symlink():
        raise LiveEvalError("Qualification evals directory must not be a symlink.")
    evals_root.mkdir(parents=True, exist_ok=True)
    resolved_evals = evals_root.resolve(strict=True)
    try:
        resolved_evals.relative_to(root)
    except ValueError as exc:
        raise LiveEvalError("Qualification evals directory escapes runtime root.") from exc

    current = (now or datetime.now(UTC)).astimezone(UTC)
    stamp = current.strftime("%Y%m%dT%H%M%SZ")
    target = resolved_evals / f"mvpb-live-100-{stamp}-{secrets.token_hex(4)}.json"
    encoded = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    if len(encoded) > _MAX_REPORT_BYTES:
        raise LiveEvalError("Live evaluation report exceeds safe size limit.")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(target, flags, 0o600)
    except FileExistsError as exc:
        raise LiveEvalError("Live evaluation report already exists.") from exc
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if target.read_bytes() != encoded:
        raise LiveEvalError("Live evaluation report read-back failed.")
    return target


def _load_reusable_baseline(
    *,
    qroot: Path,
    expected_candidates: Sequence[QualificationCandidate],
    ordered_count: int,
    source: CandidateBatchSource,
    pipeline: PipelineSnapshot,
    policy: TextContext,
    profile: TextContext,
) -> ReusableBaseline:
    runs_root = qroot / "runs"
    if not runs_root.exists() or runs_root.is_symlink() or not runs_root.is_dir():
        raise LiveEvalError("No safe qualification runs directory is available for baseline reuse.")

    expected_ids = tuple(candidate.vacancy_id for candidate in expected_candidates)
    for child in sorted(runs_root.iterdir(), key=lambda item: item.name, reverse=True):
        if child.is_symlink() or not child.is_dir():
            raise LiveEvalError("Qualification runs directory contains an unsafe entry.")
        if not (child / "qualification.json").is_file():
            continue
        try:
            manifest = read_qualification_manifest(qroot, child.name)
        except QualificationStateError as exc:
            raise LiveEvalError("Qualification baseline artifact failed integrity validation.") from exc
        if not _manifest_matches(
            manifest=manifest,
            ordered_count=ordered_count,
            source=source,
            pipeline=pipeline,
            policy=policy,
            profile=profile,
        ):
            continue
        baseline = _baseline_from_artifacts(
            qroot=qroot,
            qualification_id=child.name,
            manifest=manifest,
            expected_candidates=expected_candidates,
        )
        if tuple(decision.vacancy_id for decision in baseline.decisions) == expected_ids:
            return baseline
    raise LiveEvalError(
        "No reusable 20-card qualification baseline matches current CandidateBatch/context/adapter."
    )


def _manifest_matches(
    *,
    manifest: dict[str, object],
    ordered_count: int,
    source: CandidateBatchSource,
    pipeline: PipelineSnapshot,
    policy: TextContext,
    profile: TextContext,
) -> bool:
    counts = manifest.get("counts")
    metadata = manifest.get("runtime_metadata")
    if not isinstance(counts, dict) or not isinstance(metadata, dict):
        return False
    try:
        _validate_runtime_contract(metadata)
    except LiveEvalError:
        return False
    return (
        manifest.get("state") == "COMPLETE"
        and manifest.get("source_operation_id") == source.operation_id
        and manifest.get("source_retrieval_run_id") == source.retrieval_run_id
        and manifest.get("source_candidate_batch_digest") == source.candidate_batch_digest
        and manifest.get("source_operational_contract_ref") == source.operational_contract_ref
        and manifest.get("pipeline_snapshot_digest") == pipeline.digest
        and manifest.get("policy_digest") == policy.digest
        and manifest.get("profile_digest") == profile.digest
        and manifest.get("adapter_ref") == ADAPTER_REF
        and manifest.get("model_ref") == MODEL
        and manifest.get("jit_limit") == LIVE_EVAL_CHUNK
        and counts.get("input") == ordered_count
        and counts.get("semantic_evaluated") == LIVE_EVAL_REUSE
    )


def _baseline_from_artifacts(
    *,
    qroot: Path,
    qualification_id: str,
    manifest: dict[str, object],
    expected_candidates: Sequence[QualificationCandidate],
) -> ReusableBaseline:
    raw = read_decisions_bytes(qroot, qualification_id)
    rows: dict[str, dict[str, object]] = {}
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        row = strict_json(line)
        if not isinstance(row, dict):
            raise LiveEvalError("Qualification decision row is malformed.")
        vacancy_id = row.get("vacancy_id")
        if not isinstance(vacancy_id, str) or vacancy_id in rows:
            raise LiveEvalError("Qualification decision identities are malformed or duplicated.")
        rows[vacancy_id] = row

    semantic_rows: list[dict[str, object]] = []
    for candidate in expected_candidates:
        row = rows.get(candidate.vacancy_id)
        if row is None:
            raise LiveEvalError("Reusable qualification baseline is missing an expected candidate.")
        semantic = row.get("semantic_decision")
        if not isinstance(semantic, dict):
            raise LiveEvalError("Reusable qualification baseline is missing a semantic decision.")
        if row.get("state") != semantic.get("decision"):
            raise LiveEvalError("Reusable qualification state disagrees with its semantic decision.")
        if row.get("duplicate_state") != candidate.duplicate_state.value:
            raise LiveEvalError("Reusable qualification duplicate state disagrees with current history.")
        semantic_rows.append(semantic)

    result = validate_semantic_response(
        {
            "schema_version": 1,
            "adapter_ref": manifest.get("adapter_ref"),
            "model_ref": manifest.get("model_ref"),
            "decisions": semantic_rows,
        },
        expected_ids=tuple(candidate.vacancy_id for candidate in expected_candidates),
    )
    metadata = manifest.get("runtime_metadata")
    if not isinstance(metadata, dict):
        raise LiveEvalError("Reusable qualification runtime metadata is missing.")
    _validate_runtime_contract(metadata)
    for candidate, decision in zip(expected_candidates, result.decisions, strict=True):
        _validate_decision_contract(candidate, decision)
    return ReusableBaseline(
        qualification_id=qualification_id,
        decisions=result.decisions,
        runtime_metadata=dict(metadata),
    )


def _validate_runtime_contract(metadata: dict[str, object]) -> None:
    try:
        validate_runtime_metadata(metadata)
    except Exception as exc:
        raise LiveEvalError("Semantic runtime metadata failed contract validation.") from exc
    if (
        not is_supported_codex_cli_version(metadata.get("runtime_version"))
        or not is_supported_semantic_model(metadata.get("model"))
        or metadata.get("reasoning") != REASONING
        or metadata.get("contract_digest") != CONTRACT_DIGEST
        or metadata.get("tools_used") != 0
        or metadata.get("cost_usd") != "UNKNOWN"
    ):
        raise LiveEvalError("Semantic runtime contract does not match the reviewed prompt/runtime.")


def _validate_decision_contract(
    candidate: QualificationCandidate,
    decision: SemanticDecision,
) -> None:
    if decision.vacancy_id != candidate.vacancy_id:
        raise LiveEvalError("Semantic decision identity disagrees with candidate.")
    if _DECISION_BY_REASON.get(decision.reason_code) != decision.decision.value:
        raise LiveEvalError("Semantic reason_code/decision mapping is invalid.")
    if decision.decision.value == "SKIP_SCOPE" and not {
        "title",
        "card_excerpt",
    }.intersection(decision.evidence_fields):
        raise LiveEvalError("Scope rejection lacks title/card evidence.")
    card = candidate.as_semantic_dict()
    for field in decision.evidence_fields:
        if field not in {"policy_context", "profile_context"} and not card.get(field):
            raise LiveEvalError("Semantic decision cites an absent card evidence field.")


def _build_report(
    *,
    outcome: LiveEvalOutcome,
    source: CandidateBatchSource,
    pipeline: PipelineSnapshot,
    policy: TextContext,
    profile: TextContext,
    completed_at: datetime,
) -> dict[str, object]:
    counts = Counter(decision.decision.value for decision in outcome.decisions)
    reviewed = []
    for index, (candidate, decision) in enumerate(
        zip(outcome.sample, outcome.decisions, strict=True), start=1
    ):
        reviewed.append(
            {
                "sample_index": index,
                "evaluation_source": (
                    "REUSED_BASELINE" if index <= LIVE_EVAL_REUSE else "LIVE_EVAL"
                ),
                "vacancy_id": candidate.vacancy_id,
                "title": candidate.title,
                "company_name": candidate.company_name,
                "exact_url": candidate.exact_url,
                "area": candidate.area,
                "work_format": candidate.work_format,
                "salary": candidate.salary,
                "published_at": candidate.published_at,
                "updated_at": candidate.updated_at,
                "disposition": candidate.disposition,
                "duplicate_state": candidate.duplicate_state.value,
                "decision": decision.decision.value,
                "reason_code": decision.reason_code,
                "reason": decision.reason,
                "evidence_fields": list(decision.evidence_fields),
            }
        )

    new_metadata = list(outcome.batch_metadata)
    runtime_summary = {
        "semantic_calls_executed": len(new_metadata),
        "cards_reused": LIVE_EVAL_REUSE,
        "cards_newly_evaluated": LIVE_EVAL_TARGET - LIVE_EVAL_REUSE,
        "input_tokens": _sum_runtime_metric(new_metadata, "input_tokens"),
        "output_tokens": _sum_runtime_metric(new_metadata, "output_tokens"),
        "cached_input_tokens": _sum_runtime_metric(new_metadata, "cached_input_tokens"),
        "elapsed_ms": _sum_runtime_metric(new_metadata, "elapsed_ms"),
        "cost_usd": "UNKNOWN",
    }
    return {
        "schema_version": LIVE_EVAL_SCHEMA_VERSION,
        "eval_kind": "HH_MVPB_LIVE_100",
        "state": "COMPLETE",
        "target_count": LIVE_EVAL_TARGET,
        "baseline_qualification_id": outcome.baseline.qualification_id,
        "source_operation_id": source.operation_id,
        "source_retrieval_run_id": source.retrieval_run_id,
        "source_candidate_batch_digest": source.candidate_batch_digest,
        "source_operational_contract_ref": source.operational_contract_ref,
        "pipeline_snapshot_digest": pipeline.digest,
        "policy_digest": policy.digest,
        "profile_digest": profile.digest,
        "adapter_ref": ADAPTER_REF,
        "model_ref": MODEL,
        "contract_digest": CONTRACT_DIGEST,
        "counts": {
            "ACTIONABLE": counts.get("ACTIONABLE", 0),
            "HOLD_VERIFY": counts.get("HOLD_VERIFY", 0),
            "SKIP_SCOPE": counts.get("SKIP_SCOPE", 0),
        },
        "runtime_summary": runtime_summary,
        "baseline_runtime_metadata": outcome.baseline.runtime_metadata,
        "new_batch_runtime_metadata": new_metadata,
        "reviewed": reviewed,
        "security_boundary": {
            "hh_network_request_count": 0,
            "exact_live_verification_count": 0,
            "full_jd_fetch_count": 0,
            "pipeline_write_count": 0,
            "cv_adaptation_count": 0,
            "auto_apply_count": 0,
        },
        "completed_at": completed_at.astimezone(UTC).isoformat(),
    }


def _sum_runtime_metric(metadata: Sequence[dict[str, object]], key: str) -> int | str:
    values = [item.get(key) for item in metadata]
    if values and all(type(value) is int and value >= 0 for value in values):
        return sum(value for value in values if isinstance(value, int))
    return "UNKNOWN"
