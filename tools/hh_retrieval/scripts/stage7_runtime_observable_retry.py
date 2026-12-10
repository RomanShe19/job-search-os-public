from __future__ import annotations

import json
import os
import queue
import re
import sqlite3
import subprocess
import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hh_retrieval import qualification_codex as runtime
from hh_retrieval.browser_exact_transport import HybridExactFetcher
from hh_retrieval.cohort_receipt import read_cohort_receipt
from hh_retrieval.operator_state import default_runtime_root, validate_runtime_root
from hh_retrieval.phase10 import ExactVacancyStatus, _evidence_from_row
from hh_retrieval.preparation_verifier import FinalVerifierError, evaluate as final_verify
from hh_retrieval.process_service import process
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_config import load_qualification_config
from hh_retrieval.qualification_inputs import (
    load_pipeline_snapshot,
    load_policy_context,
    load_profile_context,
)
from hh_retrieval.qualification_semantic import SemanticAdapterError, strict_json
from hh_retrieval.qualification_state import (
    default_qualification_root,
    validate_qualification_root,
)
from hh_retrieval.qualification_work_state import ProcessLock, read_work_state
from hh_retrieval.verification_codex import (
    VerificationSemanticError,
    response_schema,
)
from hh_retrieval.verification_models import VerificationCandidateState
from hh_retrieval.verification_obligations import derive_verification_obligations
from hh_retrieval.verification_qualification_binding import (
    load_explicit_qualification_binding,
)
from hh_retrieval.verification_service import (
    _default_semantic_verifier,
    _derived_state,
)
from hh_retrieval.verification_state import (
    default_verification_root,
    phase10_store_path,
    validate_verification_root,
)

OPERATION_ID = "op-hh-inc-20260905T152244-63798a8cbd"
CANDIDATE_COUNT = 3702
QUALIFICATION_ID = "qual-20260907T072927-689747e3"
FAILED_TARGET_ID = "136957845"
FAILED_EVIDENCE_DIGEST = (
    "sha256:6dd20134e4779f631b4d2cd71052e8c950d9eeceeb2c1403348419668fdf34ec"
)
EXPECTED_COVERAGE = {
    "SEMANTIC_COMPLETED": 3610,
    "PENDING": 82,
    "HISTORY_DUPLICATE": 10,
}
EXPECTED_REF_COUNT = 181
EXPECTED_VERIFICATION = (163, 17, 1)

repo = Path.cwd().resolve()
oroot = validate_runtime_root(default_runtime_root())
qroot = validate_qualification_root(default_qualification_root())
vroot = validate_verification_root(default_verification_root())


def fail(code: str) -> None:
    raise RuntimeError(code)


def _safe_runtime_failure_code(event: dict[str, object]) -> str:
    error = event.get("error")
    error_code = None
    error_type = None
    status = event.get("status")

    if isinstance(error, dict):
        raw_code = error.get("code")
        raw_type = error.get("type")
        if isinstance(raw_code, str):
            error_code = raw_code.strip().lower()
        if isinstance(raw_type, str):
            error_type = raw_type.strip().lower()
        if status is None:
            status = error.get("status")

    mappings = {
        "invalid_json_schema": "RUNTIME_INVALID_JSON_SCHEMA",
        "invalid_request_error": "RUNTIME_INVALID_REQUEST",
        "rate_limit_exceeded": "RUNTIME_RATE_LIMITED",
        "rate_limit_error": "RUNTIME_RATE_LIMITED",
        "authentication_error": "RUNTIME_AUTH_FAILED",
        "permission_denied_error": "RUNTIME_PERMISSION_DENIED",
        "context_length_exceeded": "RUNTIME_CONTEXT_EXCEEDED",
        "server_error": "RUNTIME_SERVER_ERROR",
        "internal_server_error": "RUNTIME_SERVER_ERROR",
    }
    if error_code in mappings:
        return mappings[error_code]
    if error_type in mappings:
        return mappings[error_type]

    if isinstance(status, int):
        if status == 400:
            return "RUNTIME_HTTP_400"
        if status == 401:
            return "RUNTIME_AUTH_FAILED"
        if status == 403:
            return "RUNTIME_PERMISSION_DENIED"
        if status == 429:
            return "RUNTIME_RATE_LIMITED"
        if 500 <= status <= 599:
            return "RUNTIME_SERVER_ERROR"

    for value in (error_code, error_type):
        if value and re.fullmatch(r"[a-z0-9_.-]{1,48}", value):
            normalized = re.sub(r"[^A-Z0-9]+", "_", value.upper()).strip("_")
            return ("RUNTIME_API_" + normalized)[:64]

    return "RUNTIME_FAILED"


def run_events_observable(
    argv: list[str],
    payload: bytes,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> list[dict]:
    """Same accepted runtime boundary, with safe error-code observability only."""
    events: list[dict] = []
    lines: queue.Queue = queue.Queue(maxsize=128)

    with subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        shell=False,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ) as proc:

        def read() -> None:
            assert proc.stdout is not None
            while True:
                try:
                    line = proc.stdout.readline(runtime.MAX_RUNTIME_BYTES + 1)
                except (OSError, ValueError):
                    return
                lines.put(line)
                if not line:
                    return

        threading.Thread(target=read, daemon=True).start()

        def write() -> None:
            try:
                assert proc.stdin is not None
                proc.stdin.write(payload)
                proc.stdin.close()
            except (OSError, ValueError):
                return

        try:
            deadline = time.monotonic() + runtime.TIMEOUT_SECONDS
            threading.Thread(target=write, daemon=True).start()
            total = 0

            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SemanticAdapterError("RUNTIME_TIMEOUT")
                try:
                    line = lines.get(timeout=remaining)
                except queue.Empty as exc:
                    raise SemanticAdapterError("RUNTIME_TIMEOUT") from exc
                if not line:
                    break

                total += len(line)
                if total > runtime.MAX_RUNTIME_BYTES:
                    raise SemanticAdapterError("RUNTIME_OUTPUT_BUDGET_EXCEEDED")

                event = strict_json(line.decode())
                if not isinstance(event, dict):
                    raise SemanticAdapterError("RUNTIME_EVENT_INVALID")

                kind = event.get("type")
                if kind in {"error", "turn.failed"}:
                    raise SemanticAdapterError(_safe_runtime_failure_code(event))

                if kind in {"item.started", "item.updated", "item.completed"}:
                    item = event.get("item", {})
                    if (
                        kind == "item.completed"
                        and isinstance(item, dict)
                        and item.get("type") == "error"
                        and item.get("message")
                        == (
                            "Code Mode is unavailable because code-mode host is disabled. "
                            "Code mode will fail closed; enable `features.code_mode_host` "
                            "and install `codex-code-mode-host`."
                        )
                    ):
                        continue
                    if not isinstance(item, dict) or item.get("type") not in {
                        "reasoning",
                        "agent_message",
                    }:
                        raise SemanticAdapterError("RUNTIME_TOOL_OR_EXTRA_ITEM")
                    if item.get("type") == "reasoning":
                        continue
                elif kind not in {"thread.started", "turn.started", "turn.completed"}:
                    raise SemanticAdapterError("RUNTIME_EVENT_UNREVIEWED")

                events.append(event)

            if proc.wait(timeout=max(0.1, deadline - time.monotonic())) != 0:
                raise SemanticAdapterError("RUNTIME_NONZERO")
        finally:
            if proc.poll() is None:
                proc.kill()

    return events


def assert_structured_output_preflight(schema: object) -> None:
    """Check documented strict Structured Outputs invariants before consuming retry budget."""
    if not isinstance(schema, dict):
        fail("OUTPUT_SCHEMA_INVALID")
    if schema.get("type") != "object" or "anyOf" in schema:
        fail("OUTPUT_SCHEMA_ROOT_INVALID")

    property_count = 0
    enum_count = 0
    string_budget = 0
    max_depth = 0

    def walk(node: object, depth: int) -> None:
        nonlocal property_count, enum_count, string_budget, max_depth
        max_depth = max(max_depth, depth)

        if isinstance(node, dict):
            if node.get("type") == "object":
                properties = node.get("properties")
                if not isinstance(properties, dict):
                    fail("OUTPUT_SCHEMA_OBJECT_PROPERTIES_INVALID")
                if node.get("additionalProperties") is not False:
                    fail("OUTPUT_SCHEMA_OBJECT_NOT_CLOSED")
                required = node.get("required")
                if not isinstance(required, list) or set(required) != set(properties):
                    fail("OUTPUT_SCHEMA_OBJECT_REQUIRED_INVALID")
                property_count += len(properties)
                string_budget += sum(len(str(key)) for key in properties)

            enum = node.get("enum")
            if isinstance(enum, list):
                enum_count += len(enum)
                string_budget += sum(len(item) for item in enum if isinstance(item, str))

            for key, value in node.items():
                if key not in {"properties", "enum"}:
                    walk(value, depth + 1)
            properties = node.get("properties")
            if isinstance(properties, dict):
                for value in properties.values():
                    walk(value, depth + 1)

        elif isinstance(node, list):
            for value in node:
                walk(value, depth + 1)

    walk(schema, 1)

    if max_depth > 10:
        fail("OUTPUT_SCHEMA_DEPTH_EXCEEDED")
    if property_count > 5000:
        fail("OUTPUT_SCHEMA_PROPERTY_LIMIT_EXCEEDED")
    if enum_count > 1000:
        fail("OUTPUT_SCHEMA_ENUM_LIMIT_EXCEEDED")
    if string_budget > 120000:
        fail("OUTPUT_SCHEMA_STRING_LIMIT_EXCEEDED")


def snapshot():
    state = read_work_state(qroot)
    raw = state.get("cohorts")
    if not isinstance(raw, list):
        fail("WORK_STATE_COHORTS_INVALID")

    cohort = next(
        (
            item
            for item in raw
            if isinstance(item, dict) and item.get("cohort_id") == OPERATION_ID
        ),
        None,
    )
    if cohort is None:
        fail("STAGE7_COHORT_MISSING")

    versions = cohort.get("candidate_versions")
    if not isinstance(versions, list):
        fail("CANDIDATE_VERSIONS_INVALID")

    counts = Counter(
        str(item.get("coverage_state"))
        for item in versions
        if isinstance(item, dict)
    )
    coverage = {
        "SEMANTIC_COMPLETED": counts["SEMANTIC_COMPLETED"],
        "PENDING": counts["PENDING"],
        "HISTORY_DUPLICATE": counts["HISTORY_DUPLICATE"],
    }

    refs = cohort.get("qualification_refs")
    if not isinstance(refs, list) or not all(isinstance(item, str) for item in refs):
        fail("QUALIFICATION_REFS_INVALID")

    inventory = derive_verification_obligations(
        operator_root=oroot,
        qualification_root=qroot,
        verification_root=vroot,
        operation_ids=(OPERATION_ID,),
    )
    return state, coverage, list(refs), inventory


def safe_chain(exc: BaseException) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[int] = set()
    current: BaseException | None = exc

    while current is not None and id(current) not in seen and len(rows) < 8:
        seen.add(id(current))
        row = {"type": type(current).__name__}

        reason = getattr(current, "reason_code", None)
        if reason is not None:
            row["reason_code"] = str(getattr(reason, "value", reason))

        text = str(current).strip()
        if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", text):
            row["safe_code"] = text

        rows.append(row)
        current = current.__cause__ or current.__context__

    return rows


def completed_receipt() -> dict[str, object] | None:
    path = qroot / "receipts" / "completed" / f"{OPERATION_ID}.json"
    if not path.exists():
        return None
    return read_cohort_receipt(qroot, OPERATION_ID, completed=True)


def authoritative_readback(*, process_result=None, process_error=None) -> dict[str, object]:
    state, coverage, refs, inventory = snapshot()
    receipt = completed_receipt()

    receipt_ok = False
    if isinstance(receipt, dict):
        receipt_ok = (
            receipt.get("source_operation_id") == OPERATION_ID
            and receipt.get("source_candidate_count") == CANDIDATE_COUNT
            and receipt.get("semantic_completed") == coverage["SEMANTIC_COMPLETED"]
            and receipt.get("semantic_pending") == coverage["PENDING"]
            and receipt.get("exact_history_exclusions") == coverage["HISTORY_DUPLICATE"]
            and receipt.get("qualification_ref_count") == len(refs)
            and receipt.get("verification_resolved") == inventory.resolved_count
            and receipt.get("verification_no_target") == inventory.no_target_count
            and receipt.get("verification_pending") == inventory.verification_pending
            and receipt.get("lifecycle_state") == "COMPLETE"
        )

    g7 = (
        coverage["PENDING"] == 0
        and inventory.verification_pending == 0
        and len(refs) == len(set(refs))
        and state.get("network_blocker") is None
        and receipt_ok
    )

    return {
        "G7": "PASS" if g7 else "OPEN",
        "candidate_count": CANDIDATE_COUNT,
        "coverage": coverage,
        "qualification_ref_count": len(refs),
        "qualification_refs_unique": len(refs) == len(set(refs)),
        "verification": {
            "resolved": inventory.resolved_count,
            "no_target": inventory.no_target_count,
            "pending": inventory.verification_pending,
            "pending_obligations": [item.qualification_id for item in inventory.pending],
        },
        "network_blocker": state.get("network_blocker"),
        "complete_receipt": receipt,
        "process_result": None if process_result is None else process_result.as_dict(),
        "process_error_chain": None if process_error is None else safe_chain(process_error),
    }


def print_readback(label: str, payload: dict[str, object]) -> None:
    print(label)
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


expected_head = os.environ.get("STAGE7_EXPECTED_HEAD", "").strip()
if not re.fullmatch(r"[0-9a-f]{40}", expected_head):
    fail("EXPECTED_HEAD_ENV_INVALID")

head = subprocess.run(
    ["git", "rev-parse", "HEAD"],
    cwd=repo,
    text=True,
    capture_output=True,
    check=True,
).stdout.strip()
if head != expected_head:
    fail("HEAD_DRIFT")

schema = response_schema()
assert_structured_output_preflight(schema)

# This is the one bounded retry after the user-local RUNTIME_FAILED on this exact
# evidence digest. Do not add another retry loop here.
runtime.run_events = run_events_observable

with ProcessLock(qroot):
    exact = load_candidate_batch_by_operation(oroot, OPERATION_ID)
    state, coverage, refs, inventory = snapshot()

    if len(exact.source.candidates) != CANDIDATE_COUNT:
        fail("CANDIDATE_COUNT_DRIFT")
    if coverage != EXPECTED_COVERAGE:
        fail("LOCAL_CHECKPOINT_DRIFT")
    if sum(coverage.values()) != CANDIDATE_COUNT:
        fail("COVERAGE_CONSERVATION_FAILED")
    if len(refs) != EXPECTED_REF_COUNT or len(refs) != len(set(refs)):
        fail("QUALIFICATION_REFS_DRIFT")
    if state.get("network_blocker") is not None:
        fail("NETWORK_BLOCKER_NOT_CLEAR")

    resolved, no_target, pending = EXPECTED_VERIFICATION
    if (
        inventory.resolved_count != resolved
        or inventory.no_target_count != no_target
        or inventory.verification_pending != pending
        or inventory.pending[0].qualification_id != QUALIFICATION_ID
    ):
        fail("VERIFICATION_CHECKPOINT_DRIFT")

    obligation = inventory.pending[0]
    if FAILED_TARGET_ID not in obligation.target_ids:
        fail("FAILED_TARGET_NOT_IN_PENDING_OBLIGATION")

    config = load_qualification_config(qroot)
    if config.jit_limit != 20:
        fail("JIT_LIMIT_DRIFT")

    binding = load_explicit_qualification_binding(
        qroot=qroot,
        operator_root=oroot,
        qualification_id=QUALIFICATION_ID,
    )
    candidates = {candidate.vacancy_id: candidate for candidate in binding.source.candidates}
    candidate = candidates.get(FAILED_TARGET_ID)
    if candidate is None:
        fail("FAILED_TARGET_CANDIDATE_MISSING")

    now = datetime.now(UTC)
    pipeline = load_pipeline_snapshot(
        config.pipeline_snapshot,
        now=now,
        max_age_hours=config.pipeline_snapshot_max_age_hours,
    )
    policy = load_policy_context(repo)
    profile = load_profile_context(config.profile_context)

    if (
        binding.manifest.get("pipeline_snapshot_digest") != pipeline.digest
        or binding.manifest.get("profile_digest") != profile.digest
        or binding.manifest.get("policy_digest") != policy.digest
        or binding.manifest.get("fact_pack_digest") != config.fact_pack_digest
        or binding.manifest.get("fact_pack_provenance_digest")
        != config.fact_pack_provenance_digest
    ):
        fail("QUALIFICATION_INPUT_DRIFT")

    db = phase10_store_path(vroot).resolve()
    if not db.is_file():
        fail("PHASE10_STORE_MISSING")

    connection = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT * FROM full_jd_evidence WHERE evidence_digest = ? LIMIT 1",
            (FAILED_EVIDENCE_DIGEST,),
        ).fetchone()
    finally:
        connection.close()

    if row is None:
        fail("EXACT_FAILURE_EVIDENCE_MISSING")

    evidence = _evidence_from_row(row)
    if (
        evidence.vacancy_id != FAILED_TARGET_ID
        or evidence.evidence_digest != FAILED_EVIDENCE_DIGEST
        or evidence.exact_url != candidate.exact_url
        or evidence.vacancy_status is not ExactVacancyStatus.LIVE
    ):
        fail("EXACT_FAILURE_EVIDENCE_DRIFT")

    age = now - evidence.retrieved_at.astimezone(UTC)
    if age < -timedelta(minutes=5) or age > timedelta(hours=24):
        fail("EXACT_FAILURE_EVIDENCE_TTL_EXPIRED")

    try:
        decision, semantic_metadata = _default_semantic_verifier(evidence, policy, profile)
    except VerificationSemanticError as exc:
        print_readback(
            "=== ZERO-WRITE BOUNDED RETRY STOPPED ===",
            {
                "result": "FAIL",
                "retry_budget": "CONSUMED",
                "qualification_id": QUALIFICATION_ID,
                "vacancy_id": FAILED_TARGET_ID,
                "evidence_digest": FAILED_EVIDENCE_DIGEST,
                "safe_code": str(exc),
            },
        )
        raise SystemExit(2)

    replay: dict[str, object] = {
        "result": "PASS",
        "retry_budget": "CONSUMED",
        "qualification_id": QUALIFICATION_ID,
        "vacancy_id": FAILED_TARGET_ID,
        "evidence_digest": FAILED_EVIDENCE_DIGEST,
        "semantic_adapter_ref": semantic_metadata.get("adapter_ref"),
        "semantic_model": semantic_metadata.get("model"),
        "derived_state": _derived_state(decision).value,
    }

    if _derived_state(decision) is VerificationCandidateState.READY:
        try:
            final, final_metadata = final_verify(evidence, decision, policy, profile)
        except FinalVerifierError as exc:
            print_readback(
                "=== ZERO-WRITE FINAL VERIFIER STOPPED ===",
                {
                    **replay,
                    "result": "FAIL",
                    "final_safe_code": str(exc),
                },
            )
            raise SystemExit(2)
        except SemanticAdapterError as exc:
            print_readback(
                "=== ZERO-WRITE FINAL VERIFIER STOPPED ===",
                {
                    **replay,
                    "result": "FAIL",
                    "final_safe_code": str(exc),
                },
            )
            raise SystemExit(2)

        replay["final_verdict"] = final.verdict.value
        replay["final_adapter_ref"] = final_metadata.get("adapter_ref")

print_readback("=== ZERO-WRITE BOUNDED RETRY PASS ===", replay)


def forbid_fresh_retrieval(_root):
    raise RuntimeError("FRESH_HH_RETRIEVAL_FORBIDDEN")


process_result = None
process_error = None

try:
    process_result = process(
        operator_root=oroot,
        qualification_root=qroot,
        verification_root=vroot,
        repo_root=repo,
        fetcher=HybridExactFetcher(),
        routine_runner=forbid_fresh_retrieval,
    )
except Exception as exc:
    process_error = exc

final = authoritative_readback(
    process_result=process_result,
    process_error=process_error,
)
print_readback("=== STAGE7 OBSERVABLE RECOVERY: FINAL AUTHORITATIVE READBACK ===", final)
raise SystemExit(0 if final["G7"] == "PASS" else 2)
