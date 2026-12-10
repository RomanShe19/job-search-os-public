from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from typing import Sequence

from .qualification_inputs import TextContext
from .qualification_models import QualificationCandidate, SemanticDecision, SemanticDecisionKind

SEMANTIC_PROTOCOL_SCHEMA_VERSION = 1
SEMANTIC_FAILURE_MARKER_PREFIX = "SEMANTIC_CODEX_FAILED_CLOSED:"
GENERIC_SEMANTIC_FAILURE_CODE = "SEMANTIC_ADAPTER_FAILED_CLOSED"
SAFE_SEMANTIC_FAILURE_CODES = frozenset(
    {
        GENERIC_SEMANTIC_FAILURE_CODE,
        "REQUEST_SCHEMA_INVALID",
        "REQUEST_TASK_INVALID",
        "CONTEXT_SCHEMA_INVALID",
        "CONTEXT_INVALID",
        "CONTEXT_BUDGET_EXCEEDED",
        "CONTEXT_DIGEST_MISMATCH",
        "BATCH_BUDGET_EXCEEDED",
        "CARD_SCHEMA_INVALID",
        "CARD_FIELD_INVALID",
        "CARD_ID_INVALID",
        "CARD_TITLE_MISSING",
        "CARD_ID_DUPLICATE",
        "INPUT_BUDGET_EXCEEDED",
        "USER_LOCAL_FILE_AUTH_REQUIRED",
        "RUNTIME_TIMEOUT",
        "RUNTIME_OUTPUT_BUDGET_EXCEEDED",
        "RUNTIME_EVENT_INVALID",
        "RUNTIME_FAILED",
        "RUNTIME_TOOL_OR_EXTRA_ITEM",
        "RUNTIME_EVENT_UNREVIEWED",
        "RUNTIME_NONZERO",
        "CODEX_NOT_FOUND",
        "RUNTIME_VERSION_UNREVIEWED",
        "RUNTIME_FINAL_INVALID",
        "MODEL_SCHEMA_INVALID",
        "REASON_CODE_DECISION_MISMATCH",
        "SCOPE_REJECT_EVIDENCE_MISSING",
        "EVIDENCE_FIELD_ABSENT",
        "TOKEN_BUDGET_EXCEEDED",
        "ADAPTER_VALUE_ERROR",
        "ADAPTER_OS_ERROR",
        "ADAPTER_SUBPROCESS_ERROR",
        "SEMANTIC_RESPONSE_ROOT_INVALID",
        "SEMANTIC_RESPONSE_FIELDS_INVALID",
        "SEMANTIC_RESPONSE_VERSION_INVALID",
        "SEMANTIC_RESPONSE_DECISIONS_INVALID",
        "SEMANTIC_REQUEST_IDENTITY_DUPLICATE",
        "SEMANTIC_DECISION_INVALID",
        "SEMANTIC_DECISION_FIELDS_INVALID",
        "SEMANTIC_RESPONSE_IDENTITY_UNEXPECTED",
        "SEMANTIC_RESPONSE_IDENTITY_DUPLICATE",
        "SEMANTIC_RESPONSE_DECISION_INVALID",
        "SEMANTIC_RESPONSE_REASON_CODE_INVALID",
        "SEMANTIC_RESPONSE_REASON_INVALID",
        "SEMANTIC_RESPONSE_EVIDENCE_FIELDS_INVALID",
        "SEMANTIC_RESPONSE_EVIDENCE_FIELD_UNSUPPORTED",
        "SEMANTIC_RESPONSE_EVIDENCE_FIELDS_DUPLICATE",
        "SEMANTIC_RESPONSE_IDENTITY_INCOMPLETE",
        "SEMANTIC_DUPLICATE_JSON_KEY",
        "SEMANTIC_NONFINITE_JSON_VALUE",
        "SEMANTIC_RUNTIME_METADATA_FIELDS_INVALID",
        "SEMANTIC_RUNTIME_METADATA_TEXT_INVALID",
        "SEMANTIC_RUNTIME_METADATA_COUNT_INVALID",
        "SEMANTIC_RUNTIME_METADATA_CLAIMS_INVALID",
    }
)
_REVIEWED_FAILURE_MESSAGES = {
    "Semantic response root must be an object.": "SEMANTIC_RESPONSE_ROOT_INVALID",
    "Semantic response fields do not match the protocol contract.": "SEMANTIC_RESPONSE_FIELDS_INVALID",
    "Semantic response schema version is unsupported.": "SEMANTIC_RESPONSE_VERSION_INVALID",
    "Semantic response decisions must be an array.": "SEMANTIC_RESPONSE_DECISIONS_INVALID",
    "Semantic request identity set contains duplicates.": "SEMANTIC_REQUEST_IDENTITY_DUPLICATE",
    "Semantic decision must be an object.": "SEMANTIC_DECISION_INVALID",
    "Semantic decision fields do not match the protocol contract.": "SEMANTIC_DECISION_FIELDS_INVALID",
    "Semantic response contains an unexpected vacancy identity.": "SEMANTIC_RESPONSE_IDENTITY_UNEXPECTED",
    "Semantic response contains duplicate vacancy identities.": "SEMANTIC_RESPONSE_IDENTITY_DUPLICATE",
    "Semantic response contains unsupported decision.": "SEMANTIC_RESPONSE_DECISION_INVALID",
    "Semantic response reason_code is invalid.": "SEMANTIC_RESPONSE_REASON_CODE_INVALID",
    "Semantic response reason is empty or unsafe.": "SEMANTIC_RESPONSE_REASON_INVALID",
    "Semantic response evidence_fields must be a non-empty array.": "SEMANTIC_RESPONSE_EVIDENCE_FIELDS_INVALID",
    "Semantic response evidence field is unsupported.": "SEMANTIC_RESPONSE_EVIDENCE_FIELD_UNSUPPORTED",
    "Semantic response evidence_fields contains duplicates.": "SEMANTIC_RESPONSE_EVIDENCE_FIELDS_DUPLICATE",
    "Semantic response identity set is incomplete.": "SEMANTIC_RESPONSE_IDENTITY_INCOMPLETE",
    "Duplicate JSON key.": "SEMANTIC_DUPLICATE_JSON_KEY",
    "Non-finite JSON value.": "SEMANTIC_NONFINITE_JSON_VALUE",
    "Runtime metadata fields invalid.": "SEMANTIC_RUNTIME_METADATA_FIELDS_INVALID",
    "Runtime metadata text invalid.": "SEMANTIC_RUNTIME_METADATA_TEXT_INVALID",
    "Runtime metadata count invalid.": "SEMANTIC_RUNTIME_METADATA_COUNT_INVALID",
    "Runtime metadata contains unreviewed claims.": "SEMANTIC_RUNTIME_METADATA_CLAIMS_INVALID",
}
_MAX_ADAPTER_OUTPUT_BYTES = 2 * 1024 * 1024
_MAX_ADAPTER_STDERR_BYTES = 4096
_MAX_REASON_LENGTH = 160
_MAX_REF_LENGTH = 256
_REASON_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_FAILURE_MARKER = re.compile(
    rf"^{re.escape(SEMANTIC_FAILURE_MARKER_PREFIX)}([A-Z][A-Z0-9_]{{0,63}})$"
)
_ALLOWED_EVIDENCE_FIELDS = frozenset(
    {
        "title",
        "company_name",
        "area",
        "work_format",
        "salary",
        "published_at",
        "updated_at",
        "card_excerpt",
        "policy_context",
        "profile_context",
    }
)


class SemanticAdapterError(RuntimeError):
    """Raised when the external semantic adapter cannot produce trusted structured output."""


@dataclass(frozen=True, slots=True)
class SemanticAdapterConfig:
    command: tuple[str, ...]
    timeout_seconds: float = 120.0

    def __post_init__(self) -> None:
        if not self.command or any(not isinstance(part, str) or not part.strip() for part in self.command):
            raise ValueError("Semantic adapter command must be a non-empty argv sequence.")
        if not 1 <= self.timeout_seconds <= 600:
            raise ValueError("Semantic adapter timeout must be between 1 and 600 seconds.")


@dataclass(frozen=True, slots=True)
class SemanticAdapterResult:
    adapter_ref: str
    model_ref: str
    decisions: tuple[SemanticDecision, ...]
    runtime_metadata: dict[str, object] | None = None


class SubprocessSemanticAdapter:
    """Provider-neutral stdin/stdout adapter with no shell or credential ownership."""

    def __init__(self, config: SemanticAdapterConfig) -> None:
        self.config = config

    def evaluate(
        self,
        *,
        candidates: Sequence[QualificationCandidate],
        policy: TextContext,
        profile: TextContext,
    ) -> SemanticAdapterResult:
        if not 1 <= len(candidates) <= 20:
            raise SemanticAdapterError("Semantic adapter must not be called with an empty candidate set.")
        request = _semantic_request(candidates=candidates, policy=policy, profile=profile)
        payload = json.dumps(
            request,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        try:
            completed = subprocess.run(
                self.config.command,
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.config.timeout_seconds,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SemanticAdapterError("Semantic adapter execution failed safely.") from exc
        if completed.returncode != 0:
            failure_code = parse_semantic_failure_marker(completed.stderr)
            if failure_code is not None:
                raise SemanticAdapterError(failure_code)
            raise SemanticAdapterError("Semantic adapter returned a non-zero exit status.")
        if len(completed.stdout) > _MAX_ADAPTER_OUTPUT_BYTES:
            raise SemanticAdapterError("Semantic adapter output exceeds safe size limit.")
        try:
            response = strict_json(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SemanticAdapterError("Semantic adapter output is not valid UTF-8 JSON.") from exc
        return validate_semantic_response(
            response,
            expected_ids=tuple(candidate.vacancy_id for candidate in candidates),
        )


def safe_semantic_failure_code(error: BaseException | str) -> str:
    """Return only a reviewed token suitable for durable diagnostics."""
    value = str(error).strip()
    if value in SAFE_SEMANTIC_FAILURE_CODES:
        return value
    return _REVIEWED_FAILURE_MESSAGES.get(value, GENERIC_SEMANTIC_FAILURE_CODE)


def semantic_failure_marker(code: str) -> str:
    safe = safe_semantic_failure_code(code)
    return f"{SEMANTIC_FAILURE_MARKER_PREFIX}{safe}"


def parse_semantic_failure_marker(raw: bytes) -> str | None:
    """Extract one reviewed child failure token without surfacing arbitrary stderr."""
    if not raw or len(raw) > _MAX_ADAPTER_STDERR_BYTES:
        return None
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    match = _FAILURE_MARKER.fullmatch(text)
    if match is None:
        return None
    code = match.group(1)
    return code if code in SAFE_SEMANTIC_FAILURE_CODES else None


def validate_semantic_response(
    response: object,
    *,
    expected_ids: Sequence[str],
) -> SemanticAdapterResult:
    if not isinstance(response, dict):
        raise SemanticAdapterError("Semantic response root must be an object.")
    allowed_root = {"schema_version", "adapter_ref", "model_ref", "decisions"}
    if set(response) not in (allowed_root, allowed_root | {"runtime_metadata"}):
        raise SemanticAdapterError("Semantic response fields do not match the protocol contract.")
    if type(response.get("schema_version")) is not int or response.get("schema_version") != SEMANTIC_PROTOCOL_SCHEMA_VERSION:
        raise SemanticAdapterError("Semantic response schema version is unsupported.")
    adapter_ref = _safe_ref(response.get("adapter_ref"), "adapter_ref")
    model_ref = _safe_ref(response.get("model_ref"), "model_ref")
    metadata = response.get("runtime_metadata")
    if "runtime_metadata" in response:
        validate_runtime_metadata(metadata)
    raw_decisions = response.get("decisions")
    if not isinstance(raw_decisions, list):
        raise SemanticAdapterError("Semantic response decisions must be an array.")
    expected = tuple(expected_ids)
    if len(set(expected)) != len(expected):
        raise SemanticAdapterError("Semantic request identity set contains duplicates.")
    decisions: list[SemanticDecision] = []
    seen: set[str] = set()
    for raw in raw_decisions:
        if not isinstance(raw, dict):
            raise SemanticAdapterError("Semantic decision must be an object.")
        allowed = {"vacancy_id", "decision", "reason_code", "reason", "evidence_fields"}
        if set(raw) != allowed:
            raise SemanticAdapterError("Semantic decision fields do not match the protocol contract.")
        vacancy_id = raw.get("vacancy_id")
        if not isinstance(vacancy_id, str) or vacancy_id not in expected:
            raise SemanticAdapterError("Semantic response contains an unexpected vacancy identity.")
        if vacancy_id in seen:
            raise SemanticAdapterError("Semantic response contains duplicate vacancy identities.")
        seen.add(vacancy_id)
        try:
            decision = SemanticDecisionKind(str(raw.get("decision")))
        except ValueError as exc:
            raise SemanticAdapterError("Semantic response contains unsupported decision.") from exc
        reason_code = raw.get("reason_code")
        if not isinstance(reason_code, str) or _REASON_CODE.fullmatch(reason_code) is None:
            raise SemanticAdapterError("Semantic response reason_code is invalid.")
        reason = raw.get("reason")
        if (
            not isinstance(reason, str)
            or not reason.strip()
            or len(reason) > _MAX_REASON_LENGTH
            or any(ord(char) < 32 and char not in "\t\n\r" for char in reason)
        ):
            raise SemanticAdapterError("Semantic response reason is empty or unsafe.")
        evidence = raw.get("evidence_fields")
        if not isinstance(evidence, list) or not evidence:
            raise SemanticAdapterError("Semantic response evidence_fields must be a non-empty array.")
        evidence_fields: list[str] = []
        for field in evidence:
            if not isinstance(field, str) or field not in _ALLOWED_EVIDENCE_FIELDS:
                raise SemanticAdapterError("Semantic response evidence field is unsupported.")
            evidence_fields.append(field)
        if len(set(evidence_fields)) != len(evidence_fields):
            raise SemanticAdapterError("Semantic response evidence_fields contains duplicates.")
        decisions.append(
            SemanticDecision(
                vacancy_id=vacancy_id,
                decision=decision,
                reason_code=reason_code,
                reason=reason.strip(),
                evidence_fields=tuple(evidence_fields),
            )
        )
    if seen != set(expected) or len(decisions) != len(expected):
        raise SemanticAdapterError("Semantic response identity set is incomplete.")
    by_id = {decision.vacancy_id: decision for decision in decisions}
    return SemanticAdapterResult(
        adapter_ref=adapter_ref,
        model_ref=model_ref,
        decisions=tuple(by_id[vacancy_id] for vacancy_id in expected),
        runtime_metadata=metadata,
    )


def validate_runtime_metadata(metadata: object) -> None:
    texts = {"runtime_version", "model", "model_identity", "reasoning", "contract_digest", "cost_usd"}
    counts = {"input_bytes", "elapsed_ms", "tools_used", "input_tokens", "output_tokens", "cached_input_tokens"}
    if not isinstance(metadata, dict) or set(metadata) != texts | counts:
        raise SemanticAdapterError("Runtime metadata fields invalid.")
    for key in texts:
        if not isinstance(metadata[key], str) or re.fullmatch(r"[A-Za-z0-9 :._/-]{1,128}", metadata[key]) is None:
            raise SemanticAdapterError("Runtime metadata text invalid.")
    for key in counts:
        value = metadata[key]
        if value != "UNKNOWN" and (type(value) is not int or not 0 <= value <= 10000000):
            raise SemanticAdapterError("Runtime metadata count invalid.")
    if metadata["tools_used"] != 0 or metadata["cost_usd"] != "UNKNOWN":
        raise SemanticAdapterError("Runtime metadata contains unreviewed claims.")


def _semantic_request(
    *,
    candidates: Sequence[QualificationCandidate],
    policy: TextContext,
    profile: TextContext,
) -> dict[str, object]:
    if len(policy.text.encode("utf-8")) > 8192 or len(profile.text.encode("utf-8")) > 2048:
        raise SemanticAdapterError("Compact context budget exceeded.")
    if not 1 <= len(candidates) <= 20:
        raise SemanticAdapterError("Candidate batch budget exceeded.")
    request = {
        "schema_version": SEMANTIC_PROTOCOL_SCHEMA_VERSION,
        "task": "HH_MVPB_CARD_LEVEL_JIT_QUALIFICATION",
        "policy": {"digest": policy.digest, "text": policy.text},
        "profile": {"digest": profile.digest, "text": profile.text},
        "candidates": [candidate.as_semantic_dict() for candidate in candidates],
    }
    if len(json.dumps(request, ensure_ascii=False).encode("utf-8")) > 32768:
        raise SemanticAdapterError("Semantic request budget exceeded.")
    return request


def strict_json(text: str) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        output: dict[str, object] = {}
        for key, value in pairs:
            if key in output:
                raise SemanticAdapterError("Duplicate JSON key.")
            output[key] = value
        return output

    def invalid_constant(value: str) -> None:
        raise SemanticAdapterError("Non-finite JSON value.")

    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)


def _safe_ref(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise SemanticAdapterError(f"Semantic {label} must be text.")
    text = value.strip()
    if not text or len(text) > _MAX_REF_LENGTH or "\x00" in text:
        raise SemanticAdapterError(f"Semantic {label} is empty or unsafe.")
    return text
