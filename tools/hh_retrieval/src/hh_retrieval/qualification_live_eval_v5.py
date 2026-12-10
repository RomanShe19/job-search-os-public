from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator

from . import qualification_live_eval_v4 as core
from .qualification_codex_eval_v5 import (
    ADAPTER_REF,
    CONTRACT_DIGEST,
    MODEL,
    REASONING,
    VERSION,
    evaluate as evaluate_codex_v5,
)
from .qualification_config import load_qualification_config
from .qualification_inputs import (
    apply_duplicate_history,
    load_latest_candidate_batch,
    load_pipeline_snapshot,
    load_policy_context,
    load_profile_context,
    newest_first,
)
from .qualification_live_eval import LIVE_EVAL_CHUNK, LIVE_EVAL_TARGET, LiveEvalError, write_live_eval_report
from .qualification_models import DuplicateState
from .qualification_semantic import validate_semantic_response
from .qualification_state import default_qualification_root, validate_qualification_root

_EXPECTED_PRODUCTION_ADAPTER = ("python", "-m", "hh_retrieval.qualification_codex")


class DirectCodexV5Evaluator:
    def evaluate(self, *, candidates, policy, profile):
        request = {
            "schema_version": 1,
            "task": "HH_MVPB_CARD_LEVEL_JIT_QUALIFICATION",
            "policy": {"digest": policy.digest, "text": policy.text},
            "profile": {"digest": profile.digest, "text": profile.text},
            "candidates": [candidate.as_semantic_dict() for candidate in candidates],
        }
        response, metadata = evaluate_codex_v5(request)
        payload = dict(response)
        payload["runtime_metadata"] = metadata
        return validate_semantic_response(
            payload,
            expected_ids=tuple(candidate.vacancy_id for candidate in candidates),
        )


@contextmanager
def _v5_contract() -> Iterator[None]:
    """Reuse v4's hardened checkpoint/report plumbing under v5 identity only."""
    old_adapter = core.ADAPTER_REF
    old_digest = core.CONTRACT_DIGEST
    try:
        core.ADAPTER_REF = ADAPTER_REF
        core.CONTRACT_DIGEST = CONTRACT_DIGEST
        yield
    finally:
        core.ADAPTER_REF = old_adapter
        core.CONTRACT_DIGEST = old_digest


def _identity(*, sample, source, pipeline, policy, profile) -> str:
    payload = {
        "schema_version": 1,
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


def _checkpoint_dir(qroot: Path, identity: str) -> Path:
    evals_root = qroot / "evals"
    if evals_root.exists() and evals_root.is_symlink():
        raise LiveEvalError("Qualification evals directory must not be a symlink.")
    evals_root.mkdir(parents=True, exist_ok=True)
    root = evals_root / "mvpb-live-100-v5-checkpoints"
    if root.exists() and root.is_symlink():
        raise LiveEvalError("Live evaluation checkpoint root must not be a symlink.")
    root.mkdir(parents=True, exist_ok=True)
    try:
        root.resolve(strict=True).relative_to(qroot.resolve(strict=True))
    except ValueError as exc:
        raise LiveEvalError("Live evaluation checkpoint root escapes qualification runtime.") from exc
    return root / identity


def run_live_eval_100_v5(
    *, operator_root=None, qualification_root=None, config_path=None, repo_root=None,
    now: datetime | None = None, semantic_evaluator=None,
):
    current = (now or datetime.now(UTC)).astimezone(UTC)
    source = load_latest_candidate_batch(operator_root)
    if source.candidate_batch_digest is None or not source.candidates:
        raise LiveEvalError("A non-empty completed CandidateBatch is required.")

    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    config = load_qualification_config(qroot, config_path)
    if config.jit_limit != LIVE_EVAL_CHUNK:
        raise LiveEvalError("Production qualification jit_limit must remain 20 for this evaluation.")
    if tuple(config.semantic_adapter) != _EXPECTED_PRODUCTION_ADAPTER:
        raise LiveEvalError("Production semantic adapter changed; review is required before v5 eval.")

    pipeline = load_pipeline_snapshot(
        config.pipeline_snapshot,
        now=current,
        max_age_hours=config.pipeline_snapshot_max_age_hours,
    )
    profile = load_profile_context(config.profile_context)
    policy = load_policy_context(repo_root)
    ordered = newest_first(apply_duplicate_history(source.candidates, pipeline.records))
    eligible = tuple(
        candidate for candidate in ordered
        if candidate.duplicate_state is not DuplicateState.EXACT_HISTORY_DUPLICATE
    )
    if len(eligible) < LIVE_EVAL_TARGET:
        raise LiveEvalError(f"At least {LIVE_EVAL_TARGET} non-duplicate candidates are required for live evaluation.")
    sample = eligible[:LIVE_EVAL_TARGET]
    identity = _identity(sample=sample, source=source, pipeline=pipeline, policy=policy, profile=profile)

    with _v5_contract():
        outcome = core.evaluate_live_sample_v4(
            candidates=eligible,
            semantic_evaluator=semantic_evaluator or DirectCodexV5Evaluator(),
            policy=policy,
            profile=profile,
            checkpoint_dir=_checkpoint_dir(qroot, identity),
            eval_identity=identity,
        )
        report = core._build_report(
            outcome=outcome,
            source=source,
            pipeline=pipeline,
            policy=policy,
            profile=profile,
            completed_at=current,
            eval_identity=identity,
        )
    report["eval_kind"] = "HH_MVPB_LIVE_100_V5"
    path = write_live_eval_report(qroot, report, now=current)
    return report, path
