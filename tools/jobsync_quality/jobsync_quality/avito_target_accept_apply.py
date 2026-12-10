from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobsync_quality.avito_candidate_pass import AvitoCandidatePassError
from jobsync_quality.avito_target_accept_readiness import (
    AvitoTargetAcceptReadinessError,
    _git_blob_sha,
    _iso,
    _load_json,
    _parse_timestamp,
    _relative_runtime_ref,
)
from jobsync_quality.avito_target_accept_readiness_v2 import (
    AvitoTargetAcceptReadinessV2Error,
    evaluate_genesis_readiness_v2,
)
from jobsync_quality.br_candidate import (
    CandidateValidationError,
    canonical_jcs_bytes,
    jcs_sha256,
)
from jobsync_quality.br_handoff import CandidateHandoffError

_SOURCE = "corp-avito"
_LINEAGE = "avito-public-career-catalog"
_CANDIDATE = "cv-avito-public-career-catalog-20260918-v3"
_EVENT_SCHEMA = "jobsync-target-transition-v1"
_LOCK_CONTRACT = "SOURCE_AUTHORITY_FILE_LOCK_V1"

_REQUIRED_BINDINGS = {
    "AGENTS.md",
    "PROJECT_CONTEXT.md",
    "research/SOURCE_REGISTRY.md",
    "research/SOURCING_GATES.md",
    "research/process/SOURCING_PROCESS_V2_1.md",
    "research/process/JOBSYNC_CEO_COUNCIL_DECISION_2026-09-17.md",
    "research/process/JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md",
    "research/process/JOBSYNC_AVITO_V3_GENESIS_READINESS_BR7_CORRECTION_2026-09-18.md",
    "research/process/JOBSYNC_AVITO_V3_PRODUCTION_HANDOFF_ACCEPTANCE_2026-09-18.md",
    (
        "research/process/"
        "JOBSYNC_AVITO_V3_GENESIS_TARGET_ACCEPT_READINESS_V2_ACCEPTANCE_2026-09-18.md"
    ),
    "tools/jobsync_quality/fixtures/avito_br_candidate_basis_v3.json",
    "tools/jobsync_quality/fixtures/avito_v3_validation_pass_anchor.json",
    (
        "tools/jobsync_quality/fixtures/"
        "avito_v3_genesis_target_accept_readiness_anchor_v2.json"
    ),
    "tools/jobsync_quality/fixtures/avito_production_handoff_contract_v1.json",
}


class AvitoTargetAcceptApplyError(RuntimeError):
    """Raised when genesis TARGET_ACCEPT cannot be safely applied."""


def _self_digest(payload: dict[str, Any]) -> None:
    digest = payload.get("payload_digest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise AvitoTargetAcceptApplyError("payload_digest must be SHA-256")
    preimage = {key: value for key, value in payload.items() if key != "payload_digest"}
    if jcs_sha256(preimage) != digest:
        raise AvitoTargetAcceptApplyError("payload_digest mismatch")


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _materialize_exact(path: Path, payload: dict[str, Any]) -> None:
    if path.exists():
        if canonical_jcs_bytes(_load_json(path)) != canonical_jcs_bytes(payload):
            raise AvitoTargetAcceptApplyError(f"existing apply artifact drifted: {path}")
        return
    _write_json_exclusive(path, payload)


def validate_apply_anchor(repo_root: Path, anchor: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "apply_version": 1,
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "candidate_validation_basis_digest": (
            "d72b059930a87635283eb7e841f0ff1d9461f911f1017812435b51a53c5c88da"
        ),
        "expected_readiness_receipt_payload_digest": (
            "166ce99b2e9e5d1235effa5ebfaab65cfb7505810c8c6bf97506edcfd6904ea5"
        ),
        "expected_proposed_target_accept_digest": (
            "b19acf2feee12c3251004708da2f58005ffcd9a6bd4d0583062dfe3f7a0c894f"
        ),
        "expected_current_target_authority_generation": 0,
        "intended_target_authority_generation": 1,
        "cutover_terminal_ref_or_GENESIS": "GENESIS",
        "lineage_mutation_fence_epoch_at_accept": 0,
        "consumer_watermark_genesis": 0,
        "expected_source_global_head_event_id_or_NONE": None,
        "expected_target_transition_head_event_id_or_NONE": None,
        "serialization_contract": _LOCK_CONTRACT,
    }
    for field, value in expected.items():
        if anchor.get(field) != value:
            raise AvitoTargetAcceptApplyError(f"apply anchor {field} drifted")

    semantic_key = anchor.get("target_accept_semantic_key")
    expected_key = f"{_SOURCE}|{_LINEAGE}|{_CANDIDATE}|GENESIS|1"
    if semantic_key != expected_key:
        raise AvitoTargetAcceptApplyError("TARGET_ACCEPT semantic key drifted")
    key_digest = hashlib.sha256(expected_key.encode("utf-8")).hexdigest()
    if anchor.get("target_accept_event_id") != f"target-accept-g1-{key_digest[:16]}":
        raise AvitoTargetAcceptApplyError("TARGET_ACCEPT event ID drifted")

    bindings = anchor.get("repo_bindings")
    if not isinstance(bindings, list):
        raise AvitoTargetAcceptApplyError("apply anchor repo bindings missing")
    refs = {item.get("ref") for item in bindings if isinstance(item, dict)}
    if refs != _REQUIRED_BINDINGS:
        raise AvitoTargetAcceptApplyError("apply anchor repo binding set drifted")
    for item in bindings:
        if not isinstance(item, dict):
            raise AvitoTargetAcceptApplyError("invalid apply anchor repo binding")
        ref = item.get("ref")
        blob = item.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise AvitoTargetAcceptApplyError("apply anchor binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise AvitoTargetAcceptApplyError("apply anchor binding blob SHA invalid")
        if _git_blob_sha(repo_root, ref) != blob:
            raise AvitoTargetAcceptApplyError(f"repo binding drifted for {ref}")


def validate_readiness_artifacts(
    anchor: dict[str, Any],
    receipt: dict[str, Any],
    proposal: dict[str, Any],
) -> None:
    _self_digest(receipt)
    _self_digest(proposal)
    receipt_expected = {
        "readiness_version": 2,
        "state": "PASS_GENESIS_TARGET_ACCEPT_READINESS",
        "target_accept_status": "READY_NOT_APPLIED",
        "candidate_status": "CANDIDATE_VALIDATED_NO_AUTHORITY",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "target_accept_semantic_key": anchor["target_accept_semantic_key"],
        "current_target_authority_generation": 0,
        "intended_target_authority_generation": 1,
        "source_global_head_event_id_or_NONE": None,
        "target_transition_head_event_id_or_NONE": None,
        "coverage_authority": False,
        "external_write_count": 0,
    }
    for field, value in receipt_expected.items():
        if receipt.get(field) != value:
            raise AvitoTargetAcceptApplyError(f"readiness receipt {field} drifted")
    if receipt["payload_digest"] != anchor["expected_readiness_receipt_payload_digest"]:
        raise AvitoTargetAcceptApplyError("readiness receipt digest drifted")
    if receipt.get("proposed_target_accept_digest") != anchor[
        "expected_proposed_target_accept_digest"
    ]:
        raise AvitoTargetAcceptApplyError("readiness proposal binding drifted")

    proposal_expected = {
        "event_type": "TARGET_ACCEPT",
        "status": "PROPOSED_NOT_APPLIED",
        "target_accept_semantic_key": anchor["target_accept_semantic_key"],
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "target_authority_generation": 1,
        "cutover_terminal_ref_or_GENESIS": "GENESIS",
        "lineage_mutation_fence_epoch_at_accept": 0,
        "consumer_watermark_genesis": 0,
        "source_global_head_event_id_or_NONE": None,
        "target_transition_head_event_id_or_NONE": None,
        "accepted_at_or_NONE": None,
        "coverage_authority": False,
        "external_write_count": 0,
        "handoff_consumer_acceptance_ref": anchor[
            "production_handoff_acceptance_owner_ref"
        ],
    }
    for field, value in proposal_expected.items():
        if proposal.get(field) != value:
            raise AvitoTargetAcceptApplyError(f"TARGET_ACCEPT proposal {field} drifted")
    if proposal["payload_digest"] != anchor["expected_proposed_target_accept_digest"]:
        raise AvitoTargetAcceptApplyError("TARGET_ACCEPT proposal digest drifted")
    if proposal.get("seed_validation_expires_at_or_NONE") != receipt.get(
        "seed_revalidation_expires_at"
    ):
        raise AvitoTargetAcceptApplyError("seed revalidation expiry binding drifted")


def build_applied_event(
    anchor: dict[str, Any],
    receipt: dict[str, Any],
    proposal: dict[str, Any],
    accepted_at: datetime,
) -> dict[str, Any]:
    if accepted_at.tzinfo is None or accepted_at.utcoffset() is None:
        raise AvitoTargetAcceptApplyError("accepted_at must be timezone-aware")
    copied = (
        "accepted_target_ref",
        "accepted_target_digest",
        "candidate_validation_ref",
        "latest_validation_pass_ref",
        "initial_baseline_ref",
        "initial_baseline_manifest_digest",
        "initial_baseline_source",
        "execution_plan_ref",
        "execution_plan_digest",
        "handoff_consumer_acceptance_ref",
        "seed_candidate_revalidation_ref_or_NONE",
        "seed_shadow_evidence_refs",
        "seed_validation_expires_at_or_NONE",
        "seed_max_successful_sweeps_or_NONE",
        "value_evidence_ref",
        "coverage_reconciliation_ref",
    )
    event: dict[str, Any] = {field: proposal[field] for field in copied}
    event.update(
        {
            "schema_version": 1,
            "event_schema_ref": _EVENT_SCHEMA,
            "event_id": anchor["target_accept_event_id"],
            "event_sequence": 1,
            "event_type": "TARGET_ACCEPT",
            "status": "APPLIED",
            "target_accept_semantic_key": anchor["target_accept_semantic_key"],
            "proposal_payload_digest": proposal["payload_digest"],
            "readiness_receipt_payload_digest": receipt["payload_digest"],
            "readiness_acceptance_ref": anchor["readiness_acceptance_ref"],
            "source_id": _SOURCE,
            "coverage_target_lineage_id": _LINEAGE,
            "parent_target_transition_event_id_or_NONE": None,
            "source_global_head_event_id_or_NONE": None,
            "cutover_terminal_ref_or_GENESIS": "GENESIS",
            "target_authority_generation": 1,
            "lineage_mutation_fence_epoch_at_accept": 0,
            "initial_baseline_authority": True,
            "consumer_watermark_genesis": 0,
            "coverage_authority": True,
            "effective_trust_status_at_accept": "TRUSTED_FOR_COVERAGE",
            "production_mutation_authority": False,
            "automated_source_sweep_log_authority": False,
            "production_delivery_mutation_count": 0,
            "consumer_mutation_count": 0,
            "source_sweep_log_mutation_count": 0,
            "external_write_count": 0,
            "serialization_contract": _LOCK_CONTRACT,
            "accepted_at": _iso(accepted_at),
        }
    )
    event["payload_digest"] = jcs_sha256(event)
    return event


def validate_applied_event(
    anchor: dict[str, Any],
    proposal: dict[str, Any],
    event: dict[str, Any],
) -> None:
    _self_digest(event)
    fixed = {
        "event_schema_ref": _EVENT_SCHEMA,
        "event_id": anchor["target_accept_event_id"],
        "event_sequence": 1,
        "event_type": "TARGET_ACCEPT",
        "status": "APPLIED",
        "target_accept_semantic_key": anchor["target_accept_semantic_key"],
        "proposal_payload_digest": anchor["expected_proposed_target_accept_digest"],
        "readiness_receipt_payload_digest": anchor[
            "expected_readiness_receipt_payload_digest"
        ],
        "readiness_acceptance_ref": anchor["readiness_acceptance_ref"],
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "parent_target_transition_event_id_or_NONE": None,
        "source_global_head_event_id_or_NONE": None,
        "cutover_terminal_ref_or_GENESIS": "GENESIS",
        "target_authority_generation": 1,
        "lineage_mutation_fence_epoch_at_accept": 0,
        "initial_baseline_authority": True,
        "consumer_watermark_genesis": 0,
        "coverage_authority": True,
        "effective_trust_status_at_accept": "TRUSTED_FOR_COVERAGE",
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "serialization_contract": _LOCK_CONTRACT,
    }
    for field, value in fixed.items():
        if event.get(field) != value:
            raise AvitoTargetAcceptApplyError(f"APPLIED TARGET_ACCEPT {field} drifted")
    copied = (
        "accepted_target_ref",
        "accepted_target_digest",
        "candidate_validation_ref",
        "latest_validation_pass_ref",
        "initial_baseline_ref",
        "initial_baseline_manifest_digest",
        "initial_baseline_source",
        "execution_plan_ref",
        "execution_plan_digest",
        "handoff_consumer_acceptance_ref",
        "seed_candidate_revalidation_ref_or_NONE",
        "seed_shadow_evidence_refs",
        "seed_validation_expires_at_or_NONE",
        "seed_max_successful_sweeps_or_NONE",
        "value_evidence_ref",
        "coverage_reconciliation_ref",
    )
    for field in copied:
        if event.get(field) != proposal.get(field):
            raise AvitoTargetAcceptApplyError(f"APPLIED TARGET_ACCEPT {field} drifted")
    _parse_timestamp(event.get("accepted_at"), "target_accept.accepted_at")


def commit_event(event_dir: Path, event: dict[str, Any]) -> str:
    event_path = event_dir / f"{event['event_id']}.json"
    if event_dir.exists() and not event_dir.is_dir():
        raise AvitoTargetAcceptApplyError("target transition namespace is not a directory")
    if event_dir.exists():
        entries = list(event_dir.iterdir())
        if entries:
            if len(entries) != 1 or entries[0] != event_path or not event_path.is_file():
                raise AvitoTargetAcceptApplyError(
                    "target transition namespace is not genesis-empty"
                )
            if canonical_jcs_bytes(_load_json(event_path)) != canonical_jcs_bytes(event):
                raise AvitoTargetAcceptApplyError(
                    "same TARGET_ACCEPT event ID has conflicting payload"
                )
            return "REPLAY_NOOP"

    staging_dir = event_dir.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    staged: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f"{event['event_id']}.",
            suffix=".tmp",
            dir=staging_dir,
            delete=False,
        ) as handle:
            staged = Path(handle.name)
            json.dump(event, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        event_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.link(staged, event_path)
        except FileExistsError:
            if canonical_jcs_bytes(_load_json(event_path)) != canonical_jcs_bytes(event):
                raise AvitoTargetAcceptApplyError(
                    "same TARGET_ACCEPT event ID has conflicting payload"
                ) from None
            return "REPLAY_NOOP"
        if canonical_jcs_bytes(_load_json(event_path)) != canonical_jcs_bytes(event):
            raise AvitoTargetAcceptApplyError("TARGET_ACCEPT exact read-back failed")
        return "APPLIED"
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


@contextmanager
def source_authority_lock(br_root: Path) -> Iterator[None]:
    lock_dir = br_root / "authority_locks" / _SOURCE
    lock_dir.mkdir(parents=True, exist_ok=True)
    handle = (lock_dir / "authority.lock").open("a+b")
    locked = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise AvitoTargetAcceptApplyError(
                "source authority serialization lock is busy"
            ) from exc
        yield
    finally:
        try:
            if locked:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _artifacts(
    repo_root: Path,
    anchor: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    receipt_path = repo_root / str(anchor["readiness_receipt_ref"])
    proposal_path = repo_root / str(anchor["proposed_target_accept_ref"])
    if not receipt_path.is_file() or not proposal_path.is_file():
        raise AvitoTargetAcceptApplyError("accepted readiness runtime artifacts are missing")
    receipt = _load_json(receipt_path)
    proposal = _load_json(proposal_path)
    validate_readiness_artifacts(anchor, receipt, proposal)
    return receipt, proposal


def _apply_receipt(
    anchor: dict[str, Any],
    event: dict[str, Any],
    event_ref: str,
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "apply_version": 1,
        "state": "PASS_GENESIS_TARGET_ACCEPT_APPLY",
        "target_accept_status": "APPLIED",
        "source_id": _SOURCE,
        "coverage_target_lineage_id": _LINEAGE,
        "candidate_validation_id": _CANDIDATE,
        "target_accept_semantic_key": anchor["target_accept_semantic_key"],
        "target_accept_event_id": event["event_id"],
        "target_accept_event_ref": event_ref,
        "target_accept_event_digest": event["payload_digest"],
        "proposal_payload_digest": anchor["expected_proposed_target_accept_digest"],
        "readiness_receipt_payload_digest": anchor[
            "expected_readiness_receipt_payload_digest"
        ],
        "target_authority_generation": 1,
        "initial_baseline_authority": True,
        "lineage_mutation_fence_epoch": 0,
        "consumer_watermark": 0,
        "effective_trust_status_at_apply": "TRUSTED_FOR_COVERAGE",
        "coverage_authority": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "accepted_at": event["accepted_at"],
        "readback_confirmed": True,
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    return receipt


def evaluate_and_apply(
    repo_root: Path,
    basis_path: Path,
    contract_path: Path,
    pass_anchor_path: Path,
    readiness_anchor_path: Path,
    apply_anchor_path: Path,
    pilot_runtime_root: Path,
    br_runtime_root: Path,
    apply: bool,
    now: datetime | None = None,
) -> dict[str, Any]:
    anchor = _load_json(apply_anchor_path)
    validate_apply_anchor(repo_root, anchor)
    readiness_receipt, proposal = _artifacts(repo_root, anchor)
    event_dir = br_runtime_root / str(anchor["target_transition_namespace"])
    event_path = event_dir / f"{anchor['target_accept_event_id']}.json"
    receipt_path = (
        br_runtime_root
        / _CANDIDATE
        / "genesis_target_accept_apply_v1"
        / "target_accept_apply_receipt.json"
    )

    if event_path.is_file():
        event = _load_json(event_path)
        validate_applied_event(anchor, proposal, event)
        receipt = _apply_receipt(
            anchor,
            event,
            _relative_runtime_ref(repo_root, event_path),
        )
        _materialize_exact(receipt_path, receipt)
        return {
            **receipt,
            "execution_result": "REPLAY_NOOP",
            "apply_receipt_path": str(receipt_path),
        }

    if not apply:
        return {
            "schema_version": 1,
            "state": "READY_TO_APPLY_NOT_APPLIED",
            "target_accept_status": "READY_NOT_APPLIED",
            "target_accept_semantic_key": anchor["target_accept_semantic_key"],
            "target_authority_generation": 0,
            "coverage_authority": False,
            "external_write_count": 0,
        }

    current = now or datetime.now(UTC)
    with source_authority_lock(br_runtime_root):
        if event_path.is_file():
            event = _load_json(event_path)
            validate_applied_event(anchor, proposal, event)
            result = "REPLAY_NOOP"
        else:
            fresh = evaluate_genesis_readiness_v2(
                repo_root,
                basis_path,
                contract_path,
                pass_anchor_path,
                readiness_anchor_path,
                pilot_runtime_root,
                br_runtime_root,
                current,
            )
            if fresh.get("payload_digest") != anchor[
                "expected_readiness_receipt_payload_digest"
            ]:
                raise AvitoTargetAcceptApplyError("fresh readiness receipt drifted")
            if fresh.get("proposed_target_accept_digest") != anchor[
                "expected_proposed_target_accept_digest"
            ]:
                raise AvitoTargetAcceptApplyError("fresh readiness proposal drifted")

            source_global = br_runtime_root / str(anchor["source_global_blocker_namespace"])
            if source_global.exists() and list(source_global.iterdir()):
                raise AvitoTargetAcceptApplyError("source-global head changed before commit")
            if event_dir.exists() and list(event_dir.iterdir()):
                raise AvitoTargetAcceptApplyError(
                    "target-transition head changed before commit"
                )
            expiry = _parse_timestamp(
                readiness_receipt.get("seed_revalidation_expires_at"),
                "readiness.seed_revalidation_expires_at",
            )
            if current.astimezone(UTC) >= expiry:
                raise AvitoTargetAcceptApplyError("seed revalidation expired before commit")

            event = build_applied_event(anchor, readiness_receipt, proposal, current)
            validate_applied_event(anchor, proposal, event)
            result = commit_event(event_dir, event)

        readback = _load_json(event_path)
        validate_applied_event(anchor, proposal, readback)
        if readback["payload_digest"] != event["payload_digest"]:
            raise AvitoTargetAcceptApplyError("TARGET_ACCEPT read-back digest mismatch")

    receipt = _apply_receipt(
        anchor,
        event,
        _relative_runtime_ref(repo_root, event_path),
    )
    _materialize_exact(receipt_path, receipt)
    return {
        **receipt,
        "execution_result": result,
        "apply_receipt_path": str(receipt_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--pass-anchor", required=True, type=Path)
    parser.add_argument("--readiness-anchor", required=True, type=Path)
    parser.add_argument("--apply-anchor", required=True, type=Path)
    parser.add_argument("--pilot-runtime-root", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_apply(
            args.repo_root.resolve(),
            args.basis.resolve(),
            args.contract.resolve(),
            args.pass_anchor.resolve(),
            args.readiness_anchor.resolve(),
            args.apply_anchor.resolve(),
            args.pilot_runtime_root.resolve(),
            args.br_runtime_root.resolve(),
            args.apply,
        )
    except (
        AvitoTargetAcceptApplyError,
        AvitoTargetAcceptReadinessError,
        AvitoTargetAcceptReadinessV2Error,
        AvitoCandidatePassError,
        CandidateHandoffError,
        CandidateValidationError,
        OSError,
    ) as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
