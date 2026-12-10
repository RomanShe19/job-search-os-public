from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .master_adapter import build_master_snapshot
from .models import (
    AdaptationOperation,
    ApplicationChannel,
    DirectDeliveryMechanics,
    DirectDeliveryMode,
    Fact,
    MasterSnapshot,
    OperationType,
    OpportunityInput,
)

DEFAULT_MAX_INPUT_BYTES = 8 * 1024 * 1024
_MAX_FACTS = 5_000
_MAX_OPERATIONS = 1_000


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    output: dict[str, object] = {}
    for key, value in pairs:
        if key in output:
            raise ValueError(f"INPUT_JSON_DUPLICATE_KEY:{key}")
        output[key] = value
    return output


def _reject_nonfinite(value: str) -> None:
    raise ValueError(f"INPUT_JSON_NONFINITE_VALUE:{value}")


def load_json_object(
    path: Path,
    *,
    max_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> dict[str, Any]:
    if max_bytes <= 0:
        raise ValueError("INPUT_SIZE_LIMIT_INVALID")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError("INPUT_READ_FAILED") from exc
    if not raw or len(raw) > max_bytes:
        raise ValueError("INPUT_SIZE_INVALID")
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("INPUT_JSON_INVALID") from exc
    if not isinstance(payload, dict):
        raise ValueError("INPUT_ROOT_MUST_BE_OBJECT")
    return payload


def master_from_json(
    data: dict[str, Any],
    *,
    expected_document_id: str | None = None,
    expected_revision_id: str | None = None,
    expected_content_hash: str | None = None,
    require_paragraphs: bool = False,
) -> MasterSnapshot:
    if "paragraphs" in data:
        paragraphs = data.get("paragraphs")
        if not isinstance(paragraphs, list) or not paragraphs or len(paragraphs) > _MAX_FACTS:
            raise ValueError("MASTER_PARAGRAPHS_INVALID")
        for paragraph in paragraphs:
            if not isinstance(paragraph, dict):
                raise ValueError("MASTER_PARAGRAPH_INVALID")
            if not isinstance(paragraph.get("text"), str):
                raise ValueError("MASTER_PARAGRAPH_TEXT_INVALID")
            for name in ("startIndex", "endIndex"):
                value = paragraph.get(name)
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError("MASTER_PARAGRAPH_INDEX_INVALID")
            tab_id = paragraph.get("tabId")
            if tab_id is not None and not isinstance(tab_id, str):
                raise ValueError("MASTER_PARAGRAPH_TAB_INVALID")

        document_id = _first_required_text(data, ("documentId", "master_doc_id"))
        revision_id = _first_required_text(data, ("revisionId", "master_revision_id"))
        embedded_document_id = _optional_text(data, "expected_master_doc_id")
        embedded_revision_id = _optional_text(data, "expected_master_revision_id")
        embedded_content_hash = _optional_text(data, "expected_master_content_hash")
        if (
            expected_document_id is not None
            and embedded_document_id is not None
            and expected_document_id != embedded_document_id
        ):
            raise ValueError("MASTER_EXPECTED_DOCUMENT_CONFLICT")
        if (
            expected_revision_id is not None
            and embedded_revision_id is not None
            and expected_revision_id != embedded_revision_id
        ):
            raise ValueError("MASTER_EXPECTED_REVISION_CONFLICT")
        if (
            expected_content_hash is not None
            and embedded_content_hash is not None
            and expected_content_hash != embedded_content_hash
        ):
            raise ValueError("MASTER_EXPECTED_CONTENT_HASH_CONFLICT")
        accepted_document_id = expected_document_id or embedded_document_id
        accepted_revision_id = expected_revision_id or embedded_revision_id
        accepted_content_hash = expected_content_hash or embedded_content_hash
        return build_master_snapshot(
            document_id=document_id,
            revision_id=revision_id,
            paragraphs=paragraphs,
            expected_document_id=accepted_document_id,
            expected_revision_id=accepted_revision_id,
            expected_content_hash=accepted_content_hash,
        )

    if require_paragraphs:
        raise ValueError("MASTER_PARAGRAPH_SNAPSHOT_REQUIRED")

    facts_raw = data.get("facts")
    if not isinstance(facts_raw, list) or not facts_raw or len(facts_raw) > _MAX_FACTS:
        raise ValueError("MASTER_FACTS_INVALID")
    facts: dict[str, Fact] = {}
    for item in facts_raw:
        if not isinstance(item, dict):
            raise ValueError("MASTER_FACT_INVALID")
        fact = Fact(
            fact_id=_required_text(item, "fact_id"),
            text=_required_text(item, "text"),
            source_locator=_required_text(item, "source_locator"),
            source_revision=_required_text(item, "source_revision"),
            section_id=_optional_text(item, "section_id") or "UNSPECIFIED",
            employers=_string_tuple(item, "employers"),
            dates=_string_tuple(item, "dates"),
            metrics=_string_tuple(item, "metrics"),
            technologies=_string_tuple(item, "technologies"),
            domains=_string_tuple(item, "domains"),
        )
        if fact.fact_id in facts:
            raise ValueError("MASTER_FACT_ID_INVALID_OR_DUPLICATE")
        facts[fact.fact_id] = fact

    master_doc_id = _required_text(data, "master_doc_id")
    master_revision_id = _required_text(data, "master_revision_id")
    master_content_hash = _required_text(data, "master_content_hash")
    if expected_document_id is not None and master_doc_id != expected_document_id:
        raise ValueError("MASTER_DOCUMENT_MISMATCH")
    if expected_revision_id is not None and master_revision_id != expected_revision_id:
        raise ValueError("MASTER_REVISION_MISMATCH")
    if expected_content_hash is not None and f"sha256:{master_content_hash}" != expected_content_hash:
        raise ValueError("MASTER_CONTENT_HASH_MISMATCH")
    if any(fact.source_revision != master_revision_id for fact in facts.values()):
        raise ValueError("MASTER_FACT_REVISION_MISMATCH")
    return MasterSnapshot(
        master_doc_id=master_doc_id,
        master_revision_id=master_revision_id,
        master_content_hash=master_content_hash,
        facts=facts,
    )


def direct_delivery_from_json(data: dict[str, Any] | None) -> DirectDeliveryMechanics | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("DIRECT_DELIVERY_INVALID")
    mode = _required_text(data, "mode")
    preferred_delivery = _optional_text(data, "preferred_delivery")
    return DirectDeliveryMechanics(
        mode=DirectDeliveryMode(mode),
        accepted_file_formats=_string_tuple(data, "accepted_file_formats"),
        preferred_delivery=preferred_delivery,
    )


def opportunity_from_json(data: dict[str, Any]) -> OpportunityInput:
    if not isinstance(data, dict):
        raise ValueError("OPPORTUNITY_INPUT_INVALID")
    return OpportunityInput(
        opportunity_id=_required_text(data, "opportunity_id"),
        vacancy_source_url=_required_text(data, "vacancy_source_url"),
        vacancy_fingerprint=_required_text(data, "vacancy_fingerprint"),
        vacancy_evidence_checked_at=_required_text(data, "vacancy_evidence_checked_at"),
        application_channel=ApplicationChannel(_required_text(data, "application_channel")),
        source_adaptation_label=_required_text(data, "source_adaptation_label"),
        vacancy_protected_terms=_string_tuple(data, "vacancy_protected_terms"),
        direct_delivery=direct_delivery_from_json(data.get("direct_delivery")),
    )


def operations_from_json(items: list[dict[str, Any]]) -> tuple[AdaptationOperation, ...]:
    if not isinstance(items, list) or len(items) > _MAX_OPERATIONS:
        raise ValueError("OPERATIONS_INPUT_INVALID")
    output: list[AdaptationOperation] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("OPERATION_INPUT_INVALID")
        proposed = item.get("proposed_text")
        if proposed is not None and not isinstance(proposed, str):
            raise ValueError("OPERATION_PROPOSED_TEXT_INVALID")
        rationale = item.get("rationale", "")
        if not isinstance(rationale, str):
            raise ValueError("OPERATION_RATIONALE_INVALID")
        output.append(
            AdaptationOperation(
                op_id=_required_text(item, "op_id"),
                type=OperationType(_required_text(item, "type")),
                section_id=_required_text(item, "section_id"),
                fact_refs=_string_tuple(item, "fact_refs"),
                vacancy_requirement_refs=_string_tuple(item, "vacancy_requirement_refs"),
                rationale=rationale,
                proposed_text=proposed,
            )
        )
    return tuple(output)


def _required_text(mapping: dict[str, Any], name: str) -> str:
    if name not in mapping:
        raise ValueError(f"REQUIRED_TEXT_MISSING:{name}")
    value = mapping[name]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"REQUIRED_TEXT_INVALID:{name}")
    return value.strip()


def _first_required_text(mapping: dict[str, Any], names: tuple[str, ...]) -> str:
    for name in names:
        if name in mapping and mapping[name] is not None:
            return _required_text(mapping, name)
    raise ValueError("REQUIRED_TEXT_MISSING:" + "|".join(names))


def _optional_text(mapping: dict[str, Any], name: str) -> str | None:
    value = mapping.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"OPTIONAL_TEXT_INVALID:{name}")
    return value.strip()


def _string_tuple(mapping: dict[str, Any], name: str) -> tuple[str, ...]:
    value = mapping.get(name, [])
    if not isinstance(value, list):
        raise ValueError(f"STRING_LIST_INVALID:{name}")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"STRING_LIST_ITEM_INVALID:{name}")
        output.append(item.strip())
    return tuple(output)


__all__ = [
    "DEFAULT_MAX_INPUT_BYTES",
    "direct_delivery_from_json",
    "load_json_object",
    "master_from_json",
    "operations_from_json",
    "opportunity_from_json",
]
