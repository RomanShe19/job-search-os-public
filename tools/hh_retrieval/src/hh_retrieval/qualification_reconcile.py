from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Mapping

from .qualification_attempt import is_incomplete_process_attempt
from .qualification_chunk_service import PROCESS_CHUNK_SCOPE
from .qualification_codex import ADAPTER_REF as LOCKED_ADAPTER_REF
from .qualification_codex import CONTRACT_DIGEST as LOCKED_CONTRACT_DIGEST
from .qualification_codex import MODEL as LOCKED_MODEL_REF
from .qualification_cohort import ExactCandidateBatch
from .qualification_state import (
    QualificationStateError,
    read_decisions_bytes,
    read_qualification_manifest,
)
from .qualification_work_state import QualificationWorkStateError

_TERMINAL_SEMANTIC_STATES = frozenset({"ACTIONABLE", "SKIP_SCOPE", "HOLD_VERIFY"})
_ALLOWED_DECISION_STATES = _TERMINAL_SEMANTIC_STATES | frozenset(
    {"DUPLICATE_HISTORY", "DEFERRED_JIT_LIMIT"}
)
_DIGEST_FIELDS = frozenset(
    {"profile_digest", "fact_pack_digest", "fact_pack_provenance_digest", "policy_digest"}
)
_TEXT_FIELDS = frozenset({"adapter_ref", "model_ref"})


def reconcile_candidate_batch(
    exact: ExactCandidateBatch,
    qualification_root: Path,
    *,
    profile_digest: str | None = None,
    fact_pack_digest: str | None = None,
    fact_pack_provenance_digest: str | None = None,
    policy_digest: str | None = None,
    adapter_ref: str | None = None,
    model_ref: str | None = None,
) -> dict[str, object] | None:
    source = exact.source
    if not source.candidates:
        return None
    if source.candidate_batch_ref is None or source.candidate_batch_digest is None:
        raise QualificationWorkStateError("Non-empty cohort is missing immutable CandidateBatch identity.")

    versions = {
        item.vacancy_id: {
            "vacancy_id": item.vacancy_id,
            "fingerprint": item.fingerprint,
            "disposition": item.disposition,
            "coverage_state": "PENDING",
            "qualification_id": None,
        }
        for item in exact.versions
    }
    if len(versions) != len(exact.versions):
        raise QualificationWorkStateError("CandidateBatch contains duplicate vacancy identities.")

    matching = _select_legacy_qualifications(_matching_qualifications(exact, qualification_root))
    qualification_refs: list[str] = []
    semantic_states: dict[str, str] = {}
    legacy_import = False
    for _completed_at, qualification_id, decisions, is_legacy, _manifest in matching:
        qualification_refs.append(qualification_id)
        legacy_import = legacy_import or is_legacy
        for vacancy_id, state in decisions.items():
            current = versions[vacancy_id]
            if state in _TERMINAL_SEMANTIC_STATES:
                previous = semantic_states.get(vacancy_id)
                if previous is not None and previous != state:
                    raise QualificationWorkStateError(
                        "Conflicting immutable semantic decisions exist for one candidate version."
                    )
                semantic_states[vacancy_id] = state
                if current["coverage_state"] == "PENDING":
                    current["coverage_state"] = "SEMANTIC_COMPLETED"
                    current["qualification_id"] = qualification_id
            elif state == "DUPLICATE_HISTORY":
                if current["coverage_state"] == "PENDING":
                    current["coverage_state"] = "HISTORY_DUPLICATE"

    current_manifests = [manifest for *_prefix, is_legacy, manifest in matching if not is_legacy]
    if not current_manifests:
        current_manifests = [manifest for *_prefix, _is_legacy, manifest in matching]
    provenance = {
        "profile_digest": _provenance_value(current_manifests, "profile_digest", profile_digest),
        "fact_pack_digest": _provenance_value(
            current_manifests, "fact_pack_digest", fact_pack_digest
        ),
        "fact_pack_provenance_digest": _provenance_value(
            current_manifests,
            "fact_pack_provenance_digest",
            fact_pack_provenance_digest,
        ),
        "policy_digest": _provenance_value(current_manifests, "policy_digest", policy_digest),
        "adapter_ref": _provenance_value(current_manifests, "adapter_ref", adapter_ref),
        "model_ref": _provenance_value(current_manifests, "model_ref", model_ref),
    }

    candidate_versions = [versions[item.vacancy_id] for item in exact.versions]
    pending = sum(item["coverage_state"] == "PENDING" for item in candidate_versions)
    return {
        "cohort_id": source.operation_id,
        "source_operation_id": source.operation_id,
        "source_retrieval_run_id": source.retrieval_run_id,
        "source_epoch_id": exact.epoch_id,
        "source_candidate_batch_ref": source.candidate_batch_ref,
        "source_candidate_batch_digest": source.candidate_batch_digest,
        "operational_contract_ref": source.operational_contract_ref,
        "lifecycle_state": "SEMANTIC_COMPLETE" if pending == 0 else "ACTIVE",
        "candidate_versions": candidate_versions,
        "qualification_refs": qualification_refs,
        **provenance,
        "legacy_import": legacy_import,
    }


def _matching_qualifications(
    exact: ExactCandidateBatch,
    qualification_root: Path,
) -> list[tuple[datetime, str, dict[str, str], bool, dict[str, object]]]:
    runs_root = qualification_root / "runs"
    if not runs_root.exists():
        return []
    if runs_root.is_symlink() or not runs_root.is_dir():
        raise QualificationWorkStateError("Qualification runs root is unsafe.")
    expected_ids = {item.vacancy_id for item in exact.versions}
    matches: list[tuple[datetime, str, dict[str, str], bool, dict[str, object]]] = []
    for child in sorted(runs_root.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir():
            raise QualificationWorkStateError("Qualification runs contain an unsafe entry.")
        qualification_id = child.name
        if not (child / "qualification.json").exists():
            try:
                if is_incomplete_process_attempt(qualification_root, qualification_id):
                    continue
            except QualificationStateError as exc:
                raise QualificationWorkStateError(
                    "Incomplete qualification attempt failed integrity validation."
                ) from exc
        try:
            manifest = read_qualification_manifest(qualification_root, qualification_id)
        except QualificationStateError as exc:
            raise QualificationWorkStateError("Qualification artifact integrity validation failed.") from exc
        if manifest.get("source_operation_id") != exact.source.operation_id:
            continue
        _verify_source_binding(exact, manifest)
        decisions = _read_decisions(qualification_root, qualification_id)
        scope = manifest.get("artifact_scope")
        if scope is None:
            if set(decisions) != expected_ids:
                raise QualificationWorkStateError(
                    "Legacy qualification artifact does not cover its exact CandidateBatch identity set."
                )
            is_legacy = True
        elif scope == PROCESS_CHUNK_SCOPE:
            selected = _selected_ids(manifest.get("selected_candidate_ids"), expected_ids)
            if set(decisions) != set(selected):
                raise QualificationWorkStateError(
                    "Process chunk decisions do not match selected candidate identities."
                )
            if any(state == "DEFERRED_JIT_LIMIT" for state in decisions.values()):
                raise QualificationWorkStateError(
                    "Process chunk must not persist DEFERRED_JIT_LIMIT as semantic coverage."
                )
            is_legacy = False
        else:
            raise QualificationWorkStateError(
                "Qualification artifact has an unsupported scope for exact-source reconciliation."
            )
        completed_at = _timestamp(manifest.get("completed_at"), "qualification completed_at")
        matches.append((completed_at, qualification_id, decisions, is_legacy, manifest))
    return sorted(matches, key=lambda item: (item[0], item[1]))


def _select_legacy_qualifications(
    matching: list[tuple[datetime, str, dict[str, str], bool, dict[str, object]]],
) -> list[tuple[datetime, str, dict[str, str], bool, dict[str, object]]]:
    legacy = [item for item in matching if item[3]]
    if len(legacy) <= 1:
        return matching

    accepted = [item for item in legacy if _is_locked_production_legacy(item[4])]
    if len(accepted) != 1:
        raise QualificationWorkStateError(
            "Multiple legacy qualification artifacts require exactly one locked production v5 artifact."
        )

    accepted_id = accepted[0][1]
    return [item for item in matching if not item[3] or item[1] == accepted_id]


def _is_locked_production_legacy(manifest: Mapping[str, object]) -> bool:
    runtime = manifest.get("runtime_metadata")
    return (
        manifest.get("adapter_ref") == LOCKED_ADAPTER_REF
        and manifest.get("model_ref") == LOCKED_MODEL_REF
        and isinstance(runtime, Mapping)
        and runtime.get("contract_digest") == LOCKED_CONTRACT_DIGEST
    )


def _provenance_value(
    manifests: list[dict[str, object]], field: str, explicit: str | None
) -> str | None:
    values = {manifest.get(field) for manifest in manifests if manifest.get(field) is not None}
    if explicit is not None:
        values.add(explicit)
    if len(values) > 1:
        raise QualificationWorkStateError(f"Qualification process provenance drift: {field}.")
    if not values:
        return None
    value = next(iter(values))
    if field in _DIGEST_FIELDS:
        return _digest(value, field)
    if field in _TEXT_FIELDS:
        return _bounded_text(value, field)
    raise QualificationWorkStateError("Unsupported qualification provenance field.")


def _selected_ids(value: object, expected_ids: set[str]) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= 20:
        raise QualificationWorkStateError("Process chunk selected_candidate_ids are invalid.")
    selected: list[str] = []
    for item in value:
        if not isinstance(item, str) or item not in expected_ids:
            raise QualificationWorkStateError("Process chunk selected candidate is outside its cohort.")
        selected.append(item)
    if len(set(selected)) != len(selected):
        raise QualificationWorkStateError("Process chunk selected candidate identities must be unique.")
    return tuple(selected)


def _verify_source_binding(exact: ExactCandidateBatch, manifest: Mapping[str, object]) -> None:
    source = exact.source
    expected = {
        "source_retrieval_run_id": source.retrieval_run_id,
        "source_candidate_batch_ref": source.candidate_batch_ref,
        "source_candidate_batch_digest": source.candidate_batch_digest,
        "source_operational_contract_ref": source.operational_contract_ref,
    }
    for field, value in expected.items():
        if manifest.get(field) != value:
            raise QualificationWorkStateError(
                f"Qualification artifact exact-source binding mismatch: {field}."
            )


def _read_decisions(root: Path, qualification_id: str) -> dict[str, str]:
    try:
        raw = read_decisions_bytes(root, qualification_id)
    except QualificationStateError as exc:
        raise QualificationWorkStateError("Qualification decisions integrity validation failed.") from exc
    try:
        lines = raw.decode("utf-8").split("\n")
    except UnicodeDecodeError as exc:
        raise QualificationWorkStateError("Qualification decisions are not UTF-8.") from exc
    decisions: dict[str, str] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise QualificationWorkStateError("Qualification decisions contain malformed JSONL.") from exc
        if not isinstance(row, dict):
            raise QualificationWorkStateError("Qualification decision row must be an object.")
        vacancy_id = row.get("vacancy_id")
        state = row.get("state")
        if not isinstance(vacancy_id, str) or not vacancy_id.isdigit() or vacancy_id.startswith("0"):
            raise QualificationWorkStateError("Qualification decision vacancy_id is invalid.")
        if state not in _ALLOWED_DECISION_STATES:
            raise QualificationWorkStateError("Qualification decision state is invalid.")
        if vacancy_id in decisions:
            raise QualificationWorkStateError("Qualification decisions contain duplicate vacancy_id.")
        decisions[vacancy_id] = str(state)
    return decisions


def _digest(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise QualificationWorkStateError(f"Qualification {label} is invalid.")
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise QualificationWorkStateError(f"Qualification {label} is invalid.")
    return value


def _bounded_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 256:
        raise QualificationWorkStateError(f"Qualification {label} is invalid.")
    return value.strip()


def _timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise QualificationWorkStateError(f"{label} is invalid.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise QualificationWorkStateError(f"{label} is invalid.") from exc
    if parsed.tzinfo is None:
        raise QualificationWorkStateError(f"{label} must include timezone.")
    return parsed
