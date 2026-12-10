from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .operator_state import default_runtime_root, validate_runtime_root
from .qualification_state import default_qualification_root, validate_qualification_root
from .qualification_work_state import ProcessLock
from .verification_obligations import VerificationObligation, derive_verification_obligations
from .verification_qualification_binding import qualification_batch_cache
from .verification_service import verify
from .verification_state import (
    default_verification_root,
    read_results_bytes,
    read_verification_manifest,
    validate_verification_root,
)
from .verification_models import VerificationCandidateState


class RecoveryError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _jsonl(root: Path, verification_id: str) -> list[dict[str, Any]]:
    try:
        raw = read_results_bytes(root, verification_id).decode("utf-8")
        result = [json.loads(line) for line in raw.splitlines() if line.strip()]
    except (OSError, UnicodeError, ValueError) as exc:
        raise RecoveryError("ARTIFACT_INVALID") from exc
    if any(not isinstance(row, dict) for row in result):
        raise RecoveryError("ARTIFACT_INVALID")
    return result


def snapshot(*, operation_id: str, operator_root: str | Path | None = None,
             qualification_root: str | Path | None = None,
             verification_root: str | Path | None = None) -> dict[str, Any]:
    """Read validated saved evidence for one operation; never accesses a live transport."""
    report, _ = _snapshot_with_pending(operation_id=operation_id, operator_root=operator_root,
                                       qualification_root=qualification_root, verification_root=verification_root)
    return report


def _snapshot_with_pending(
    *, operation_id: str, operator_root: str | Path | None,
    qualification_root: str | Path | None, verification_root: str | Path | None,
) -> tuple[dict[str, Any], tuple[VerificationObligation, ...]]:
    with qualification_batch_cache():
        return _snapshot(operation_id=operation_id, operator_root=operator_root,
                         qualification_root=qualification_root, verification_root=verification_root)


def _snapshot(*, operation_id: str, operator_root: str | Path | None,
              qualification_root: str | Path | None,
              verification_root: str | Path | None) -> tuple[dict[str, Any], tuple[VerificationObligation, ...]]:
    oroot = validate_runtime_root(operator_root or default_runtime_root())
    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    vroot = validate_verification_root(verification_root or default_verification_root())
    inventory = derive_verification_obligations(
        operator_root=oroot, qualification_root=qroot, verification_root=vroot,
        operation_ids=(operation_id,),
    )
    obligations = {o.qualification_id: o for o in inventory.pending}
    # The obligation validator's active references plus completed obligations are authoritative.
    from .verification_obligations import _active_qualification_ids
    active = _active_qualification_ids(operator_root=oroot, qualification_root=qroot,
                                        operation_ids=frozenset({operation_id})) or frozenset()
    qids = set(active) | set(obligations)
    artifacts_by_qid: dict[str, list[tuple[str, dict[str, Any], list[dict[str, Any]]]]] = {}
    runs = vroot / "runs"
    if runs.exists():
        for folder in runs.iterdir():
            if folder.is_symlink() or not folder.is_dir():
                raise RecoveryError("UNSAFE_STATE")
            if (folder / "verification.json").exists():
                manifest = read_verification_manifest(vroot, folder.name)
                if manifest.get("state") == "COMPLETE":
                    artifacts_by_qid.setdefault(str(manifest.get("source_qualification_id")), []).append(
                        (folder.name, manifest, _jsonl(vroot, folder.name)))

    # Include already-resolved active qualifications by deriving their refs above.
    chains: dict[str, dict[str, Any]] = {}
    seen_targets: set[str] = set()
    for qid in sorted(qids):
        obligation = obligations.get(qid)
        if obligation is None:
            # Resolve using the accepted obligation validator by temporarily identifying targets
            # through the immutable qualification binding.
            from .verification_qualification_binding import load_explicit_qualification_binding
            binding = load_explicit_qualification_binding(qroot=qroot, operator_root=oroot,
                                                          qualification_id=qid)
            from .verification_obligations import _timestamp, _validate_resolution
            targets = tuple(str(r["vacancy_id"]) for r in binding.decision_rows
                            if r.get("state") in {"ACTIONABLE", "HOLD_VERIFY"})
            if not targets:
                continue
            obligation = VerificationObligation(qid, str(binding.manifest["source_operation_id"]),
                str(binding.source.candidate_batch_digest), _timestamp(binding.manifest.get("completed_at"), "completed_at"), targets)
            artifacts = artifacts_by_qid.get(qid, ())
            if artifacts:
                for vid, man, _ in artifacts:
                    _validate_resolution(verification_root=vroot, verification_id=vid,
                                         manifest=man, obligation=obligation,
                                         binding_manifest=binding.manifest)
        if obligation.source_operation_id != operation_id:
            continue
        if seen_targets.intersection(obligation.target_ids):
            raise RecoveryError("DUPLICATE_TARGET_ID")
        seen_targets.update(obligation.target_ids)
        artifacts = artifacts_by_qid.get(qid, [])
        by_id = {vid: (vid, man, rows) for vid, man, rows in artifacts}
        parent_ids: dict[str, str] = {}
        for vid, man, _ in artifacts:
            parent = man.get("recovery_parent_verification_id")
            if parent is not None:
                if not isinstance(parent, str) or parent not in by_id:
                    raise RecoveryError("RECOVERY_PARENT_MISSING")
                parent_manifest_path = vroot / "runs" / parent / "verification.json"
                parent_digest = "sha256:" + hashlib.sha256(parent_manifest_path.read_bytes()).hexdigest()
                if man.get("recovery_parent_output_digest") != parent_digest:
                    raise RecoveryError("RECOVERY_PARENT_DIGEST_MISMATCH")
                parent_ids[vid] = parent
        children = Counter(parent_ids.values())
        if any(n > 1 for n in children.values()):
            raise RecoveryError("RECOVERY_CHAIN_FORK")
        roots = [vid for vid, man, _ in artifacts if man.get("recovery_parent_verification_id") is None]
        leaves = [vid for vid, _, _ in artifacts if vid not in parent_ids.values()]
        if artifacts and (len(roots) != 1 or len(leaves) != 1):
            raise RecoveryError("RECOVERY_CHAIN_INVALID")
        if artifacts:
            chain, seen = [], set()
            cur = leaves[0]
            while True:
                if cur in seen:
                    raise RecoveryError("RECOVERY_CHAIN_CYCLE")
                seen.add(cur)
                chain.append(cur)
                parent = parent_ids.get(cur)
                if parent is None:
                    break
                cur = parent
            if set(chain) != set(by_id):
                raise RecoveryError("RECOVERY_CHAIN_INVALID")
            leaf = by_id[leaves[0]]
            target_ids = set(obligation.target_ids)
            latest = {r.get("vacancy_id"): r for r in leaf[2]}
            if len(latest) != len(leaf[2]) or set(latest) != target_ids:
                raise RecoveryError("RESULT_COVERAGE_INVALID")
            states = [r.get("state") for r in latest.values()]
            if any(s not in {state.value for state in VerificationCandidateState} for s in states):
                raise RecoveryError("UNKNOWN_STATE")
            counts = Counter(states)
            expected_counts = Counter(row.get("state") for row in latest.values())
            manifest_counts = leaf[1].get("counts")
            count_fields = (
                ("ready", VerificationCandidateState.READY),
                ("preparation_required", VerificationCandidateState.PREPARATION_REQUIRED),
                ("hold_verify", VerificationCandidateState.HOLD_VERIFY),
                ("source_unresolved", VerificationCandidateState.SOURCE_UNRESOLVED),
                ("skip_closed", VerificationCandidateState.SKIP_CLOSED),
                ("skip_geo", VerificationCandidateState.SKIP_GEO),
                ("skip_scope", VerificationCandidateState.SKIP_SCOPE),
                ("skip_objective_blocker", VerificationCandidateState.SKIP_OBJECTIVE_BLOCKER),
                ("skip_fit", VerificationCandidateState.SKIP_FIT),
            )
            if (not isinstance(manifest_counts, dict) or manifest_counts.get("targets") != len(latest)
                    or any(manifest_counts.get(key) != expected_counts.get(state.value, 0)
                           for key, state in count_fields)):
                raise RecoveryError("ACCOUNTING_INVALID")
            for child_id, parent_id in parent_ids.items():
                parent_rows = {r.get("vacancy_id"): r for r in by_id[parent_id][2]}
                child_rows = {r.get("vacancy_id"): r for r in by_id[child_id][2]}
                unresolved_ids = {rid for rid, row in parent_rows.items()
                                  if row.get("state") == VerificationCandidateState.SOURCE_UNRESOLVED.value}
                recovered = by_id[child_id][1].get("recovered_ids")
                if (not isinstance(recovered, list) or len(recovered) != len(set(recovered))
                        or set(recovered) != unresolved_ids):
                    raise RecoveryError("RECOVERY_TARGETS_INVALID")
                if any(child_rows[rid] != row for rid, row in parent_rows.items()
                       if rid not in unresolved_ids):
                    raise RecoveryError("RECOVERY_CARRY_FORWARD_INVALID")
            chains[qid] = {"qualification_id": qid, "verification_id": leaves[0],
                           "target_count": len(target_ids), "attempted": len(latest),
                           "source_unresolved": counts.get("SOURCE_UNRESOLVED", 0),
                           "outcomes": dict(sorted(counts.items()))}
        else:
            chains[qid] = {"qualification_id": qid, "verification_id": None,
                           "target_count": len(obligation.target_ids), "attempted": 0,
                           "source_unresolved": 0,
                           "outcomes": {}}
    target = sum(item["target_count"] for item in chains.values())
    attempted = sum(item["attempted"] for item in chains.values())
    unresolved = sum(item["source_unresolved"] for item in chains.values())
    resolved = attempted - unresolved
    never = target - attempted
    outcomes = Counter(state for item in chains.values() for state, count in item["outcomes"].items()
                       for _ in range(count))
    excluded = sum(count for state, count in outcomes.items() if state.startswith("SKIP_"))
    preparation = outcomes.get("PREPARATION_REQUIRED", 0)
    hold = outcomes.get("HOLD_VERIFY", 0)
    ready = outcomes.get("READY", 0)
    if never < 0 or resolved != preparation + hold + excluded + ready or target != resolved + unresolved + never:
        raise RecoveryError("ACCOUNTING_INVALID")
    report = {"operation_id": operation_id, "qualifications": list(chains.values()),
            "totals": {"targets": target, "attempted": attempted,
                       "resolved_source": resolved, "source_unresolved": unresolved,
                       "never_attempted": never, "preparation_required": preparation,
                       "hold_verify": hold, "excluded": excluded, "ready": ready,
                       "accounted": attempted + never}}
    return report, inventory.pending


def run_recovery(*, operation_id: str, max_chunks: int | None = None,
                 operator_root: str | Path | None = None,
                 qualification_root: str | Path | None = None,
                 verification_root: str | Path | None = None,
                 qualification_config: str | Path | None = None,
                 repo_root: str | Path | None = None) -> dict[str, Any]:
    """Recover only saved source-unresolved rows and queued qualifications, fail closed."""
    if max_chunks is not None and (type(max_chunks) is not int or max_chunks <= 0):
        raise RecoveryError("MAX_CHUNKS_INVALID")
    verify_module = __import__(verify.__module__, fromlist=["verify"])
    if not hasattr(verify_module, "verify"):
        raise RecoveryError("RECOVERY_API_UNAVAILABLE")
    # The source-recovery API is intentionally required; do not substitute ordinary verify.
    import inspect
    signature_target = getattr(verify, "__wrapped__", verify)
    if "recover_source_unresolved_from" not in inspect.signature(signature_target).parameters:
        raise RecoveryError("RECOVERY_API_UNAVAILABLE")
    oroot = validate_runtime_root(operator_root or default_runtime_root())
    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    vroot = validate_verification_root(verification_root or default_verification_root())
    started = time.monotonic()
    canonical_fetcher = None
    with ProcessLock(qroot):
        # Existing operation pipeline must prove zero semantic pending before any verifier call.
        from .process_pipeline_context import qualification_bound_pipeline_replay
        from .process_service import _backlog_snapshot
        backlog = _backlog_snapshot(operator_root=oroot, qualification_root=qroot,
                                    verification_root=vroot)
        if operation_id not in backlog.operation_ids or backlog.stopped_reason is not None:
            raise RecoveryError("ORIGINAL_OPERATION_OR_LIFECYCLE_BLOCKED")
        if backlog.semantic_pending:
            raise RecoveryError("SEMANTIC_WORK_PENDING")
        done = 0
        while max_chunks is None or done < max_chunks:
            current, pending = _snapshot_with_pending(
                operation_id=operation_id, operator_root=oroot,
                qualification_root=qroot, verification_root=vroot)
            unresolved = next((q for q in current["qualifications"] if q["source_unresolved"]), None)
            if unresolved is None and not pending:
                break
            if canonical_fetcher is None:
                from .browser_exact_transport import BrowserNativeExactFetcher
                canonical_fetcher = BrowserNativeExactFetcher()
            if unresolved:
                parent_id = unresolved["verification_id"]
                qualification_id = unresolved["qualification_id"]
                kwargs = {"qualification_id": qualification_id,
                          "recover_source_unresolved_from": parent_id}
            else:
                qualification_id = pending[0].qualification_id
                kwargs = {"qualification_id": qualification_id}
            began = time.monotonic()
            _event(operation_id, qualification_id, kwargs.get("recover_source_unresolved_from"),
                   "BEGIN", "CHUNK_STARTED", 0.0)
            try:
                with qualification_bound_pipeline_replay():
                    result = verify(operator_root=oroot, qualification_root=qroot,
                        verification_root=vroot, qualification_config=qualification_config,
                        repo_root=repo_root, fetcher=canonical_fetcher, **kwargs)
            except Exception as exc:
                reason = exc.reason_code.value if hasattr(exc, "reason_code") and hasattr(exc.reason_code, "value") else "VERIFY_FAILED"
                _event(operation_id, qualification_id, None, "STOP", reason, time.monotonic()-began)
                _event_detail(type(exc).__name__, _origin_frame(exc), "VERIFY")
                raise RecoveryError(reason) from exc
            from .verification_models import VerificationState
            if result.state is not VerificationState.RESULTS_READY or result.verification_id is None or result.source_qualification_id != qualification_id:
                _event(operation_id, qualification_id, result.verification_id, "STOP",
                       "ARTIFACT_INVALID", time.monotonic()-began)
                raise RecoveryError("ARTIFACT_INVALID")
            after = snapshot(operation_id=operation_id, operator_root=oroot,
                             qualification_root=qroot, verification_root=vroot)
            entry = next((q for q in after["qualifications"] if q["qualification_id"] == qualification_id), None)
            _event(operation_id, qualification_id, result.verification_id,
                   "CHUNK", "SOURCE_UNRESOLVED" if entry and entry["source_unresolved"] else "OK",
                   time.monotonic()-began)
            done += 1
            if entry and entry["source_unresolved"]:
                break
            if after["totals"] == current["totals"]:
                raise RecoveryError("NO_PROGRESS")
        final = snapshot(operation_id=operation_id, operator_root=oroot,
                         qualification_root=qroot, verification_root=vroot)
    final["chunks_run"] = done
    final["state"] = "COMPLETE" if final["totals"]["source_unresolved"] == 0 and final["totals"]["never_attempted"] == 0 else "STOPPED_SAFE"
    final["elapsed_seconds"] = round(time.monotonic()-started, 3)
    return final


def _origin_frame(exc: BaseException) -> str:
    import traceback
    frames = traceback.extract_tb(exc.__traceback__)
    return frames[-1].name if frames else "unknown"


def _event_detail(error_type: str, frame: str, stage: str) -> None:
    print(json.dumps({"utc": datetime.now(UTC).isoformat(), "event": "ERROR_DETAIL",
        "error_type": error_type, "origin_frame": frame, "stage": stage}, sort_keys=True),
        file=sys.stderr, flush=True)


def _event(operation_id: str, qualification_id: str, verification_id: str | None,
           event: str, reason: str, elapsed: float) -> None:
    print(json.dumps({"utc": datetime.now(UTC).isoformat(), "event": event,
        "source_operation_id": operation_id, "qualification_id": qualification_id,
        "verification_id": verification_id, "reason": reason,
        "elapsed_seconds": round(elapsed, 3)}, sort_keys=True), file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--operation-id", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--snapshot", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--max-chunks", type=int)
    parser.add_argument("--operator-root")
    parser.add_argument("--qualification-root")
    parser.add_argument("--verification-root")
    parser.add_argument("--qualification-config")
    parser.add_argument("--repo-root")
    args = parser.parse_args(argv)
    try:
        values = dict(operation_id=args.operation_id, operator_root=args.operator_root,
                      qualification_root=args.qualification_root, verification_root=args.verification_root)
        result = snapshot(**values) if args.snapshot else run_recovery(**values,
            max_chunks=args.max_chunks, qualification_config=args.qualification_config,
            repo_root=args.repo_root)
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get("state", "COMPLETE") == "COMPLETE" else 2
    except Exception as exc:
        reason = exc.reason if isinstance(exc, RecoveryError) else "SNAPSHOT_FAILED"
        print(json.dumps({"state": "STOPPED_SAFE", "reason": reason}), file=sys.stderr)
        print(json.dumps({"state": "STOPPED_SAFE", "reason": reason}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
