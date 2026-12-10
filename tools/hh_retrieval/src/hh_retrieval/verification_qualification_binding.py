from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .qualification_chunk_service import PROCESS_CHUNK_SCOPE
from .qualification_codex import is_supported_codex_cli_version, is_supported_semantic_model
from .qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from .qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from .qualification_codex_keyed import CONTRACT_DIGEST as KEYED_QUALIFICATION_CONTRACT_DIGEST
from .qualification_cohort import ExactCandidateBatch, load_candidate_batch_by_operation
from .qualification_inputs import (
    CandidateBatchSource,
    QualificationInputError,
    QualificationIntegrityError,
)
from .qualification_state import (
    QualificationStateError,
    read_decisions_bytes,
    read_qualification_manifest,
)

_ALLOWED_STATES = frozenset(
    {
        "ACTIONABLE",
        "SKIP_SCOPE",
        "HOLD_VERIFY",
        "DUPLICATE_HISTORY",
        "DEFERRED_JIT_LIMIT",
    }
)
_ACCEPTED_QUALIFICATION_CONTRACT_DIGESTS = frozenset(
    {
        QUALIFICATION_CONTRACT_DIGEST,
        KEYED_QUALIFICATION_CONTRACT_DIGEST,
    }
)
_EXACT_BATCH_CACHE: ContextVar[
    dict[tuple[str | None, str], ExactCandidateBatch] | None
] = ContextVar("verification_exact_batch_cache", default=None)


@dataclass(frozen=True, slots=True)
class ExplicitQualificationBinding:
    qualification_id: str
    source: CandidateBatchSource
    manifest: dict[str, object]
    decision_rows: tuple[dict[str, object], ...]


class VerificationQualificationBindingError(RuntimeError):
    def __init__(self, message: str, *, kind: str) -> None:
        super().__init__(message)
        self.kind = kind


@contextmanager
def qualification_batch_cache() -> Iterator[None]:
    """Reuse one already-validated immutable CandidateBatch within a bounded call tree."""
    current = _EXACT_BATCH_CACHE.get()
    if current is not None:
        yield
        return
    token = _EXACT_BATCH_CACHE.set({})
    try:
        yield
    finally:
        _EXACT_BATCH_CACHE.reset(token)


def load_cached_candidate_batch(
    operator_root: str | Path | None,
    operation_id: str,
) -> ExactCandidateBatch:
    cache = _EXACT_BATCH_CACHE.get()
    root_key = None if operator_root is None else str(Path(operator_root).expanduser())
    key = (root_key, operation_id)
    if cache is not None and key in cache:
        return cache[key]
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    if cache is not None:
        cache[key] = exact
    return exact


def load_explicit_qualification_binding(
    *,
    qroot: Path,
    operator_root: str | Path | None,
    qualification_id: str,
) -> ExplicitQualificationBinding:
    if not _safe_id(qualification_id):
        raise VerificationQualificationBindingError(
            "Explicit qualification_id is invalid.", kind="INVALID"
        )
    try:
        manifest = read_qualification_manifest(qroot, qualification_id)
    except QualificationStateError as exc:
        raise VerificationQualificationBindingError(
            "Explicit qualification artifact is missing or invalid.", kind="REQUIRED"
        ) from exc
    if manifest.get("state") != "COMPLETE":
        raise VerificationQualificationBindingError(
            "Explicit qualification artifact is not complete.", kind="INVALID"
        )
    _validate_accepted_runtime(manifest)

    operation_id = manifest.get("source_operation_id")
    if not isinstance(operation_id, str) or not _safe_id(operation_id):
        raise VerificationQualificationBindingError(
            "Explicit qualification source operation is invalid.", kind="INVALID"
        )
    try:
        exact = load_cached_candidate_batch(operator_root, operation_id)
    except QualificationInputError as exc:
        raise VerificationQualificationBindingError(
            "Explicit qualification source CandidateBatch is unavailable.", kind="REQUIRED"
        ) from exc
    except QualificationIntegrityError as exc:
        raise VerificationQualificationBindingError(
            "Explicit qualification source CandidateBatch failed integrity validation.",
            kind="INVALID",
        ) from exc
    source = exact.source
    expected = {
        "source_operation_id": source.operation_id,
        "source_retrieval_run_id": source.retrieval_run_id,
        "source_candidate_batch_ref": source.candidate_batch_ref,
        "source_candidate_batch_digest": source.candidate_batch_digest,
        "source_operational_contract_ref": source.operational_contract_ref,
    }
    for field, value in expected.items():
        if manifest.get(field) != value:
            raise VerificationQualificationBindingError(
                f"Explicit qualification source binding mismatch: {field}.", kind="INVALID"
            )
    rows = _read_rows(qroot, qualification_id)
    _validate_scope(manifest, rows, source)
    return ExplicitQualificationBinding(
        qualification_id=qualification_id,
        source=source,
        manifest=manifest,
        decision_rows=rows,
    )


def _validate_accepted_runtime(manifest: dict[str, object]) -> None:
    runtime_metadata = manifest.get("runtime_metadata")
    if not (
        manifest.get("adapter_ref") == QUALIFICATION_ADAPTER_REF
        and is_supported_semantic_model(manifest.get("model_ref"))
        and isinstance(runtime_metadata, dict)
        and is_supported_codex_cli_version(runtime_metadata.get("runtime_version"))
        and is_supported_semantic_model(runtime_metadata.get("model"))
        and runtime_metadata.get("model") == manifest.get("model_ref")
        and runtime_metadata.get("reasoning") == "low"
        and runtime_metadata.get("contract_digest")
        in _ACCEPTED_QUALIFICATION_CONTRACT_DIGESTS
        and runtime_metadata.get("tools_used") == 0
        and runtime_metadata.get("cost_usd") == "UNKNOWN"
    ):
        raise VerificationQualificationBindingError(
            "Explicit qualification contract/runtime is stale.", kind="STALE"
        )


def _read_rows(qroot: Path, qualification_id: str) -> tuple[dict[str, object], ...]:
    try:
        raw = read_decisions_bytes(qroot, qualification_id).decode("utf-8")
    except (QualificationStateError, UnicodeDecodeError) as exc:
        raise VerificationQualificationBindingError(
            "Explicit qualification decisions are unreadable.", kind="INVALID"
        ) from exc
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise VerificationQualificationBindingError(
                "Explicit qualification decisions contain malformed JSONL.", kind="INVALID"
            ) from exc
        if not isinstance(row, dict):
            raise VerificationQualificationBindingError(
                "Explicit qualification decision row is malformed.", kind="INVALID"
            )
        vacancy_id = row.get("vacancy_id")
        if not isinstance(vacancy_id, str) or not vacancy_id.isdigit() or vacancy_id.startswith("0"):
            raise VerificationQualificationBindingError(
                "Explicit qualification decision vacancy_id is invalid.", kind="INVALID"
            )
        state = row.get("state")
        if state not in _ALLOWED_STATES:
            raise VerificationQualificationBindingError(
                "Explicit qualification decision state is invalid.", kind="INVALID"
            )
        if vacancy_id in seen:
            raise VerificationQualificationBindingError(
                "Explicit qualification decisions contain duplicate identities.", kind="INVALID"
            )
        seen.add(vacancy_id)
        rows.append(row)
    return tuple(rows)


def _validate_scope(
    manifest: dict[str, object],
    rows: tuple[dict[str, object], ...],
    source: CandidateBatchSource,
) -> None:
    counts = manifest.get("counts")
    if not isinstance(counts, dict) or counts.get("input") != len(rows):
        raise VerificationQualificationBindingError(
            "Explicit qualification decision accounting is inconsistent.", kind="INVALID"
        )
    row_ids = {str(row["vacancy_id"]) for row in rows}
    source_ids = {candidate.vacancy_id for candidate in source.candidates}
    scope = manifest.get("artifact_scope")
    if scope is None:
        if row_ids != source_ids:
            raise VerificationQualificationBindingError(
                "Legacy explicit qualification does not cover its exact CandidateBatch.",
                kind="INVALID",
            )
        return
    if scope != PROCESS_CHUNK_SCOPE:
        raise VerificationQualificationBindingError(
            "Explicit qualification artifact scope is unsupported.", kind="INVALID"
        )
    selected = manifest.get("selected_candidate_ids")
    if not isinstance(selected, list) or not 1 <= len(selected) <= 20:
        raise VerificationQualificationBindingError(
            "Explicit process qualification selected IDs are invalid.", kind="INVALID"
        )
    if not all(isinstance(item, str) and item in source_ids for item in selected):
        raise VerificationQualificationBindingError(
            "Explicit process qualification selected ID is outside CandidateBatch.", kind="INVALID"
        )
    if len(set(selected)) != len(selected) or row_ids != set(selected):
        raise VerificationQualificationBindingError(
            "Explicit process qualification decision identities are inconsistent.", kind="INVALID"
        )
    if any(row.get("state") == "DEFERRED_JIT_LIMIT" for row in rows):
        raise VerificationQualificationBindingError(
            "Explicit process qualification cannot defer selected semantic work.", kind="INVALID"
        )


def _safe_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and value[0].isalnum()
        and all(char.isalnum() or char in "._-" for char in value)
    )
