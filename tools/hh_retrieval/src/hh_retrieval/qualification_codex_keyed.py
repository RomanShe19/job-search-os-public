"""Identity-safe model transport overlay for the accepted HH semantic v5 adapter.

The downstream semantic protocol stays unchanged: stdout still contains the v5 list of
vacancy decisions. Only the model-facing structured-output container is keyed by exact
vacancy_id so cardinality cannot be satisfied by repeating one expected identity while
omitting another.
"""

from __future__ import annotations

import hashlib
import sys
import threading

from . import qualification_codex as base
from .qualification_semantic import (
    SemanticAdapterError,
    safe_semantic_failure_code,
    semantic_failure_marker,
    strict_json,
    validate_semantic_response,
)

STATUS = "PRODUCTION CANDIDATE / V5 SEMANTICS / KEYED IDENTITY TRANSPORT"
MODEL = base.MODEL
VERSION = base.VERSION
REASONING = base.REASONING
MAX_INPUT_BYTES = base.MAX_INPUT_BYTES
# Keep the accepted v5 adapter family identity stable so an in-flight saved cohort can
# reconcile old and hardened chunks. The exact transport revision remains explicit in
# CONTRACT_DIGEST inside each immutable runtime_metadata record.
ADAPTER_REF = base.ADAPTER_REF
_PROMPT_OLD = (
    'Return only {"decisions":[{"vacancy_id":"...","decision":"...",'
    '"reason_code":"UPPER_SNAKE_CASE","reason":"...","evidence_fields":["..."]}]}.'
)
_PROMPT_NEW = (
    'Return only {"decisions":{"<vacancy_id>":{"decision":"...",'
    '"reason_code":"UPPER_SNAKE_CASE","reason":"...",'
    '"evidence_fields":["..."]}}}. Every supplied vacancy_id must appear exactly once as '
    'a decisions object property. Do not repeat vacancy_id inside the decision value.'
)
if _PROMPT_OLD not in base.PROMPT:
    raise RuntimeError("Accepted v5 prompt output-shape anchor changed unexpectedly.")
PROMPT = base.PROMPT.replace(_PROMPT_OLD, _PROMPT_NEW, 1)
CONTRACT_DIGEST = "sha256:" + hashlib.sha256(PROMPT.encode()).hexdigest()
_BASE_RESPONSE_SCHEMA = base.response_schema
_PATCH_LOCK = threading.Lock()
_DECISIONS = ("ACTIONABLE", "SKIP_SCOPE", "HOLD_VERIFY")
_REASON_CODES = (
    "CARD_SCOPE_MATCH",
    "CARD_SCOPE_MISMATCH",
    "CARD_AMBIGUOUS",
    "GEOGRAPHY_UNKNOWN",
    "MATERIAL_GAP",
)
_VALUE_FIELDS = {"decision", "reason_code", "reason", "evidence_fields"}


def _decision_value_schema(*, evidence_fields: tuple[str, ...]) -> dict:
    fields = {
        "decision": {"type": "string", "enum": list(_DECISIONS)},
        "reason_code": {"type": "string", "enum": list(_REASON_CODES)},
        "reason": {"type": "string", "minLength": 1, "maxLength": 160},
        "evidence_fields": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string", "enum": list(evidence_fields)},
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(fields),
        "properties": fields,
    }


def response_schema(cards: list[dict] | None = None) -> dict:
    """Bind every supplied vacancy identity to one required JSON object property.

    Semantic pairing constraints deliberately remain in the accepted v5 validator. The
    model-facing schema owns only transport shape and exact identity conservation; this
    keeps the schema small enough for the current Codex structured-output runtime.
    """
    if cards is None:
        return _BASE_RESPONSE_SCHEMA(None)
    if not 1 <= len(cards) <= 20:
        raise SemanticAdapterError("BATCH_BUDGET_EXCEEDED")

    properties: dict[str, object] = {}
    required: list[str] = []
    for card in cards:
        vacancy_id = card.get("vacancy_id")
        if not isinstance(vacancy_id, str):
            raise SemanticAdapterError("CARD_ID_INVALID")
        if vacancy_id in properties:
            raise SemanticAdapterError("CARD_ID_DUPLICATE")
        required.append(vacancy_id)
        properties[vacancy_id] = _decision_value_schema(
            evidence_fields=base._present_evidence_fields(card)
        )

    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["decisions"],
        "properties": {
            "decisions": {
                "type": "object",
                "additionalProperties": False,
                "required": required,
                "properties": properties,
            }
        },
    }


def normalize_transport_response(
    response: object,
    *,
    expected_ids: list[str] | tuple[str, ...],
) -> dict:
    """Convert keyed model transport into the unchanged v5 semantic response shape."""
    if not isinstance(response, dict) or set(response) != {
        "schema_version",
        "adapter_ref",
        "model_ref",
        "decisions",
    }:
        raise SemanticAdapterError("MODEL_SCHEMA_INVALID")
    raw_decisions = response.get("decisions")
    if not isinstance(raw_decisions, dict):
        raise SemanticAdapterError("MODEL_SCHEMA_INVALID")

    expected = tuple(expected_ids)
    if len(set(expected)) != len(expected):
        raise SemanticAdapterError("Semantic request identity set contains duplicates.")
    actual = set(raw_decisions)
    expected_set = set(expected)
    if actual - expected_set:
        raise SemanticAdapterError("Semantic response contains an unexpected vacancy identity.")
    if expected_set - actual:
        raise SemanticAdapterError("Semantic response identity set is incomplete.")

    rows: list[dict] = []
    for vacancy_id in expected:
        row = raw_decisions[vacancy_id]
        if not isinstance(row, dict):
            raise SemanticAdapterError("Semantic decision must be an object.")
        if set(row) != _VALUE_FIELDS:
            raise SemanticAdapterError(
                "Semantic decision fields do not match the protocol contract."
            )
        rows.append({"vacancy_id": vacancy_id, **row})

    normalized = dict(response)
    normalized["decisions"] = rows
    return normalized


def _transport_validator(response: object, *, expected_ids) -> object:
    normalized = normalize_transport_response(response, expected_ids=tuple(expected_ids))
    return validate_semantic_response(normalized, expected_ids=expected_ids)


def evaluate(request: object) -> tuple[dict, dict]:
    """Run accepted v5 evaluation with only the structured-output transport overlaid."""
    validated_request = base.validate_request(request)
    expected_ids = tuple(card["vacancy_id"] for card in validated_request["candidates"])

    with _PATCH_LOCK:
        previous = (
            base.PROMPT,
            base.CONTRACT_DIGEST,
            base.ADAPTER_REF,
            base.response_schema,
            base.validate_semantic_response,
        )
        base.PROMPT = PROMPT
        base.CONTRACT_DIGEST = CONTRACT_DIGEST
        base.ADAPTER_REF = ADAPTER_REF
        base.response_schema = response_schema
        base.validate_semantic_response = _transport_validator
        try:
            transport_response, metadata = base.evaluate(validated_request)
        finally:
            (
                base.PROMPT,
                base.CONTRACT_DIGEST,
                base.ADAPTER_REF,
                base.response_schema,
                base.validate_semantic_response,
            ) = previous

    normalized = normalize_transport_response(transport_response, expected_ids=expected_ids)
    return normalized, metadata


def main() -> int:
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise SemanticAdapterError("INPUT_BUDGET_EXCEEDED")
        response, metadata = evaluate(strict_json(raw.decode()))
        response["runtime_metadata"] = metadata
        sys.stdout.buffer.write(base.encode(response) + b"\n")
        return 0
    except SemanticAdapterError as exc:
        print(semantic_failure_marker(safe_semantic_failure_code(exc)), file=sys.stderr)
        return 3
    except ValueError:
        print(semantic_failure_marker("ADAPTER_VALUE_ERROR"), file=sys.stderr)
        return 3
    except OSError:
        print(semantic_failure_marker("ADAPTER_OS_ERROR"), file=sys.stderr)
        return 3
    except base.subprocess.SubprocessError:
        print(semantic_failure_marker("ADAPTER_SUBPROCESS_ERROR"), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
