from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, Sequence

from .qualification_codex import (
    ADAPTER_REF,
    CONTRACT_DIGEST,
    MODEL,
    REASONING,
    VERSION,
    evaluate as evaluate_codex_request,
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
from .qualification_live_eval import (
    LIVE_EVAL_CHUNK,
    LIVE_EVAL_REUSE,
    LIVE_EVAL_SCHEMA_VERSION,
    LIVE_EVAL_TARGET,
    LiveEvalError,
    ReusableBaseline,
    _load_reusable_baseline,
    _validate_decision_contract,
    _validate_runtime_contract,
    write_live_eval_report,
)
from .qualification_models import DuplicateState, QualificationCandidate, SemanticDecision
from .qualification_semantic import (
    SemanticAdapterError,
    SemanticAdapterResult,
    strict_json,
    validate_semantic_response,
)
from .qualification_state import default_qualification_root, validate_qualification_root

_CHECKPOINT_SCHEMA_VERSION = 1
_MAX_CHECKPOINT_BYTES = 512 * 1024
_EXPECTED_ADAPTER_COMMAND = ("python", "-m", "hh_retrieval.qualification_codex")


class SemanticEvaluator(Protocol):
    def evaluate(
        self,
        *,
        candidates: Sequence[QualificationCandidate],
        policy: TextContext,
        profile: TextContext,
    ) -> SemanticAdapterResult: ...


@dataclass(frozen=True, slots=True)
class ResumableLiveEvalOutcome:
    sample: tuple[QualificationCandidate, ...]
    decisions: tuple[SemanticDecision, ...]
    batch_metadata: tuple[dict[str, object], ...]
    batch_sources: tuple[str, ...]
    baseline: ReusableBaseline


class DirectReviewedCodexEvaluator:
    """Evaluation-only access to the same reviewed Codex contract with safe error detail.

    This bypasses only the outer Python stdin/stdout wrapper that intentionally collapses
    adapter failures. The actual Codex CLI child, sandbox, prompt, model, token limits,
    disabled tools, and runtime validation remain owned by qualification_codex.evaluate().
    """

    def evaluate(
        self,
        *,
        candidates: Sequence[QualificationCandidate],
        policy: TextContext,
        profile: TextContext,
    ) -> SemanticAdapterResult:
        request = {
            "schema_version": 1,
            "task": "HH_MVPB_CARD_LEVEL_JIT_QUALIFICATION",
            "policy": {"digest": policy.digest, "text": policy.text},
            "profile": {"digest": profile.digest, "text": profile.text},
            "candidates": [candidate.as_semantic_dict() for candidate in candidates],
        }
        response, metadata = evaluate_codex_request(request)
        response_with_metadata = dict(response)
        response_with_metadata["runtime_metadata"] = metadata
        return validate_semantic_response(
            response_with_metadata,
            expected_ids=tuple(candidate.vacancy_id for candidate in candidates),
        )


def run_live_eval_100_resumable(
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
    if semantic_evaluator is None and tuple(config.semantic_adapter) != _EXPECTED_ADAPTER_COMMAND:
        raise LiveEvalError(
            "Evaluation-only direct diagnostics require the reviewed qualification_codex adapter."
        )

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
    sample = eligible[:LIVE_EVAL_TARGET]

    baseline = _load_reusable_baseline(
        qroot=qroot,
        expected_candidates=sample[:LIVE_EVAL_REUSE],
        ordered_count=len(ordered),
        source=source,
        pipeline=pipeline,
        policy=policy,
        profile=profile,
    )

    identity = _eval_identity(
        sample=sample,
        source=source,
        pipeline=pipeline,
        policy=policy,
        profile=profile,
    )
    checkpoint_dir = _checkpoint_directory(qroot, identity)
    evaluator = semantic_evaluator or DirectReviewedCodexEvaluator()

    outcome = evaluate_live_sample_resumable(
        candidates=eligible,
        baseline=baseline,
        semantic_evaluator=evaluator,
        policy=policy,
        profile=profile,
        checkpoint_dir=checkpoint_dir,
        eval_identity=identity,
    )
    report = _build_report(
        outcome=outcome,
        source=source,
        pipeline=pipeline,
        policy=policy,
        profile=profile,
        completed_at=current,
        eval_identity=identity,
    )
    path = write_live_eval_report(qroot, report, now=current)
    return report, path


def evaluate_live_sample_resumable(
    *,
    candidates: Sequence[QualificationCandidate],
    baseline: ReusableBaseline,
    semantic_evaluator: SemanticEvaluator,
    policy: TextContext,
    profile: TextContext,
    checkpoint_dir: Path,
    eval_identity: str,
) -> ResumableLiveEvalOutcome:
    if len(candidates) < LIVE_EVAL_TARGET:
        raise LiveEvalError("Live evaluation requires at least 100 ordered candidates.")
    sample = tuple(candidates[:LIVE_EVAL_TARGET])
    expected_reuse_ids = tuple(candidate.vacancy_id for candidate in sample[:LIVE_EVAL_REUSE])
    baseline_ids = tuple(decision.vacancy_id for decision in baseline.decisions)
    if baseline_ids != expected_reuse_ids or len(baseline.decisions) != LIVE_EVAL_REUSE:
        raise LiveEvalError("Reusable 20-card baseline identity/order does not match current sample.")
    _validate_runtime_contract(baseline.runtime_metadata)
    for candidate, decision in zip(sample[:LIVE_EVAL_REUSE], baseline.decisions, strict=True):
        _validate_decision_contract(candidate, decision)

    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    if checkpoint_dir.is_symlink() or not checkpoint_dir.is_dir():
        raise LiveEvalError("Live evaluation checkpoint directory is unsafe.")

    decisions = list(baseline.decisions)
    batch_metadata: list[dict[str, object]] = []
    batch_sources: list[str] = []

    for start in range(LIVE_EVAL_REUSE, LIVE_EVAL_TARGET, LIVE_EVAL_CHUNK):
        end = start + LIVE_EVAL_CHUNK
        batch = sample[start:end]
        if len(batch) != LIVE_EVAL_CHUNK:
            raise LiveEvalError("Evaluation chunk is unexpectedly incomplete.")
        checkpoint = _load_checkpoint(
            checkpoint_dir=checkpoint_dir,
            eval_identity=eval_identity,
            start=start,
            candidates=batch,
        )
        if checkpoint is not None:
            result = checkpoint
            source = "CHECKPOINT"
        else:
            try:
                result = semantic_evaluator.evaluate(
                    candidates=batch,
                    policy=policy,
                    profile=profile,
                )
            except SemanticAdapterError as exc:
                raise LiveEvalError(
                    f"Semantic batch {start + 1}-{end} failed safely: {exc}"
                ) from exc
            _validate_result(batch, result)
            _write_checkpoint(
                checkpoint_dir=checkpoint_dir,
                eval_identity=eval_identity,
                start=start,
                candidates=batch,
                result=result,
            )
            source = "LIVE_EVAL"

        _validate_result(batch, result)
        decisions.extend(result.decisions)
        assert result.runtime_metadata is not None
        batch_metadata.append(dict(result.runtime_metadata))
        batch_sources.append(source)

    if len(decisions) != LIVE_EVAL_TARGET:
        raise LiveEvalError("Live evaluation did not conserve the 100-card sample.")
    return ResumableLiveEvalOutcome(
        sample=sample,
        decisions=tuple(decisions),
        batch_metadata=tuple(batch_metadata),
        batch_sources=tuple(batch_sources),
        baseline=baseline,
    )


def _validate_result(
    batch: Sequence[QualificationCandidate],
    result: SemanticAdapterResult,
) -> None:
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


def _eval_identity(
    *,
    sample: Sequence[QualificationCandidate],
    source: CandidateBatchSource,
    pipeline: PipelineSnapshot,
    policy: TextContext,
    profile: TextContext,
) -> str:
    payload = {
        "schema_version": _CHECKPOINT_SCHEMA_VERSION,
        "candidate_batch_digest": source.candidate_batch_digest,
        "operational_contract_ref": source.operational_contract_ref,
        "pipeline_digest": pipeline.digest,
        "policy_digest": policy.digest,
        "profile_digest": profile.digest,
        "adapter_ref": ADAPTER_REF,
        "model_ref": MODEL,
        "runtime_version": VERSION,
        "reasoning": REASONING,
        "contract_digest": CONTRACT_DIGEST,
        "sample_ids": [candidate.vacancy_id for candidate in sample],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _checkpoint_directory(qroot: Path, eval_identity: str) -> Path:
    evals_root = qroot / "evals"
    if evals_root.exists() and evals_root.is_symlink():
        raise LiveEvalError("Qualification evals directory must not be a symlink.")
    evals_root.mkdir(parents=True, exist_ok=True)
    checkpoint_root = evals_root / "mvpb-live-100-checkpoints"
    if checkpoint_root.exists() and checkpoint_root.is_symlink():
        raise LiveEvalError("Live evaluation checkpoint root must not be a symlink.")
    checkpoint_root.mkdir(parents=True, exist_ok=True)
    target = checkpoint_root / eval_identity
    resolved_qroot = qroot.resolve(strict=True)
    resolved_parent = checkpoint_root.resolve(strict=True)
    try:
        resolved_parent.relative_to(resolved_qroot)
    except ValueError as exc:
        raise LiveEvalError("Live evaluation checkpoint root escapes qualification runtime.") from exc
    return target


def _checkpoint_path(checkpoint_dir: Path, start: int) -> Path:
    return checkpoint_dir / f"chunk-{start + 1:03d}-{start + LIVE_EVAL_CHUNK:03d}.json"


def _load_checkpoint(
    *,
    checkpoint_dir: Path,
    eval_identity: str,
    start: int,
    candidates: Sequence[QualificationCandidate],
) -> SemanticAdapterResult | None:
    path = _checkpoint_path(checkpoint_dir, start)
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise LiveEvalError("Live evaluation checkpoint target is unsafe.")
    raw = path.read_bytes()
    if not raw or len(raw) > _MAX_CHECKPOINT_BYTES:
        raise LiveEvalError("Live evaluation checkpoint is empty or oversized.")
    try:
        payload = strict_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, SemanticAdapterError) as exc:
        raise LiveEvalError("Live evaluation checkpoint is not valid UTF-8 JSON.") from exc
    if not isinstance(payload, dict) or set(payload) != {
        "schema_version",
        "eval_identity",
        "start_index",
        "end_index",
        "candidate_ids",
        "adapter_ref",
        "model_ref",
        "contract_digest",
        "runtime_metadata",
        "decisions",
    }:
        raise LiveEvalError("Live evaluation checkpoint schema is invalid.")
    expected_ids = [candidate.vacancy_id for candidate in candidates]
    if (
        payload.get("schema_version") != _CHECKPOINT_SCHEMA_VERSION
        or payload.get("eval_identity") != eval_identity
        or payload.get("start_index") != start + 1
        or payload.get("end_index") != start + LIVE_EVAL_CHUNK
        or payload.get("candidate_ids") != expected_ids
        or payload.get("adapter_ref") != ADAPTER_REF
        or payload.get("model_ref") != MODEL
        or payload.get("contract_digest") != CONTRACT_DIGEST
    ):
        raise LiveEvalError("Live evaluation checkpoint provenance does not match current eval.")
    result = validate_semantic_response(
        {
            "schema_version": 1,
            "adapter_ref": payload["adapter_ref"],
            "model_ref": payload["model_ref"],
            "runtime_metadata": payload["runtime_metadata"],
            "decisions": payload["decisions"],
        },
        expected_ids=tuple(expected_ids),
    )
    _validate_result(candidates, result)
    return result


def _write_checkpoint(
    *,
    checkpoint_dir: Path,
    eval_identity: str,
    start: int,
    candidates: Sequence[QualificationCandidate],
    result: SemanticAdapterResult,
) -> None:
    _validate_result(candidates, result)
    assert result.runtime_metadata is not None
    path = _checkpoint_path(checkpoint_dir, start)
    payload = {
        "schema_version": _CHECKPOINT_SCHEMA_VERSION,
        "eval_identity": eval_identity,
        "start_index": start + 1,
        "end_index": start + LIVE_EVAL_CHUNK,
        "candidate_ids": [candidate.vacancy_id for candidate in candidates],
        "adapter_ref": result.adapter_ref,
        "model_ref": result.model_ref,
        "contract_digest": CONTRACT_DIGEST,
        "runtime_metadata": result.runtime_metadata,
        "decisions": [decision.as_dict() for decision in result.decisions],
    }
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    if len(encoded) > _MAX_CHECKPOINT_BYTES:
        raise LiveEvalError("Live evaluation checkpoint exceeds safe size limit.")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError as exc:
        raise LiveEvalError("Live evaluation checkpoint unexpectedly already exists.") from exc
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if path.read_bytes() != encoded:
        raise LiveEvalError("Live evaluation checkpoint read-back failed.")


def _build_report(
    *,
    outcome: ResumableLiveEvalOutcome,
    source: CandidateBatchSource,
    pipeline: PipelineSnapshot,
    policy: TextContext,
    profile: TextContext,
    completed_at: datetime,
    eval_identity: str,
) -> dict[str, object]:
    counts = Counter(decision.decision.value for decision in outcome.decisions)
    reviewed: list[dict[str, object]] = []
    for index, (candidate, decision) in enumerate(
        zip(outcome.sample, outcome.decisions, strict=True), start=1
    ):
        if index <= LIVE_EVAL_REUSE:
            evaluation_source = "REUSED_BASELINE"
        else:
            batch_index = (index - LIVE_EVAL_REUSE - 1) // LIVE_EVAL_CHUNK
            evaluation_source = outcome.batch_sources[batch_index]
        reviewed.append(
            {
                "sample_index": index,
                "evaluation_source": evaluation_source,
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

    executed_calls = sum(source_name == "LIVE_EVAL" for source_name in outcome.batch_sources)
    checkpoint_calls = sum(source_name == "CHECKPOINT" for source_name in outcome.batch_sources)
    runtime_summary = {
        "semantic_calls_total_for_80": len(outcome.batch_metadata),
        "semantic_calls_executed_this_run": executed_calls,
        "semantic_calls_reused_from_checkpoint": checkpoint_calls,
        "cards_reused_from_baseline": LIVE_EVAL_REUSE,
        "cards_reused_from_checkpoint": checkpoint_calls * LIVE_EVAL_CHUNK,
        "cards_newly_evaluated_this_run": executed_calls * LIVE_EVAL_CHUNK,
        "input_tokens": _sum_runtime_metric(outcome.batch_metadata, "input_tokens"),
        "output_tokens": _sum_runtime_metric(outcome.batch_metadata, "output_tokens"),
        "cached_input_tokens": _sum_runtime_metric(outcome.batch_metadata, "cached_input_tokens"),
        "elapsed_ms": _sum_runtime_metric(outcome.batch_metadata, "elapsed_ms"),
        "cost_usd": "UNKNOWN",
    }
    return {
        "schema_version": LIVE_EVAL_SCHEMA_VERSION,
        "eval_kind": "HH_MVPB_LIVE_100_RESUMABLE",
        "state": "COMPLETE",
        "eval_identity": eval_identity,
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
        "new_batch_runtime_metadata": list(outcome.batch_metadata),
        "new_batch_sources": list(outcome.batch_sources),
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
