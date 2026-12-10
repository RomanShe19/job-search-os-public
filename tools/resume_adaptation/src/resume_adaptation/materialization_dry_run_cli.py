from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .input_json import load_json_object, master_from_json, operations_from_json
from .master_contract import load_master_source_contract
from .materialization_dry_run import (
    MaterializationDryRunCandidate,
    run_hh_materialization_intent_dry_run,
)
from .materialization_intent import (
    HHFreshnessSnapshot,
    HHResumeInventoryItem,
    HHResumeInventoryState,
    HumanGateSnapshot,
)
from .models import (
    AdaptationDecision,
    AdaptationSpec,
    ApplicationChannel,
    MasterSnapshot,
    dataclass_to_dict,
)
from .spec_identity import assert_spec_identity
from .variant_resolver import plan_signature
from .verifier import verify_spec

_MAX_CANDIDATES = 100
_MAX_INVENTORY_ITEMS = 1_000
_DERIVED_CANDIDATE_FIELDS = frozenset(
    {
        "plan_signature",
        "coverage_review_required",
        "reusable_variant_requested",
        "human_gates",
        "patch_hash",
    }
)


def _required_text(mapping: dict[str, Any], name: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"M2_REQUIRED_TEXT_INVALID:{name}")
    return value.strip()


def _optional_text(mapping: dict[str, Any], name: str) -> str | None:
    value = mapping.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"M2_OPTIONAL_TEXT_INVALID:{name}")
    return value.strip()


def _required_bool(mapping: dict[str, Any], name: str, *, default: bool | None = None) -> bool:
    value = mapping.get(name, default)
    if type(value) is not bool:
        raise ValueError(f"M2_BOOL_INVALID:{name}")
    return value


def _string_tuple(mapping: dict[str, Any], name: str) -> tuple[str, ...]:
    value = mapping.get(name, [])
    if not isinstance(value, list):
        raise ValueError(f"M2_STRING_LIST_INVALID:{name}")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"M2_STRING_LIST_ITEM_INVALID:{name}")
        output.append(item.strip())
    return tuple(output)


def _spec_from_json(data: dict[str, Any]) -> AdaptationSpec:
    if not isinstance(data, dict):
        raise ValueError("M2_SPEC_INVALID")
    schema_version = data.get("schema_version")
    if type(schema_version) is not int or schema_version != 1:
        raise ValueError("M2_SPEC_SCHEMA_VERSION_INVALID")
    operations_raw = data.get("operations", [])
    if not isinstance(operations_raw, list):
        raise ValueError("M2_SPEC_OPERATIONS_INVALID")
    return AdaptationSpec(
        schema_version=1,
        spec_id=_required_text(data, "spec_id"),
        opportunity_id=_required_text(data, "opportunity_id"),
        vacancy_fingerprint=_required_text(data, "vacancy_fingerprint"),
        vacancy_source_url=_required_text(data, "vacancy_source_url"),
        vacancy_evidence_checked_at=_required_text(data, "vacancy_evidence_checked_at"),
        application_channel=ApplicationChannel(_required_text(data, "application_channel")),
        master_doc_id=_required_text(data, "master_doc_id"),
        master_revision_id=_required_text(data, "master_revision_id"),
        master_content_hash=_required_text(data, "master_content_hash"),
        decision=AdaptationDecision(_required_text(data, "decision")),
        operations=operations_from_json(operations_raw),
        vacancy_protected_terms=_string_tuple(data, "vacancy_protected_terms"),
        planner_runtime_version=_required_text(data, "planner_runtime_version"),
        spec_hash=_required_text(data, "spec_hash"),
    )


def _freshness_from_json(data: dict[str, Any]) -> HHFreshnessSnapshot:
    if not isinstance(data, dict):
        raise ValueError("M2_FRESHNESS_INVALID")
    return HHFreshnessSnapshot(
        vacancy_source_url=_required_text(data, "vacancy_source_url"),
        checked_at=_required_text(data, "checked_at"),
        vacancy_status=_required_text(data, "vacancy_status"),
        within_materialization_ttl=_required_bool(data, "within_materialization_ttl"),
        evidence_digest=_required_text(data, "evidence_digest"),
    )


def _inventory_from_json(items: object) -> tuple[HHResumeInventoryItem, ...]:
    if not isinstance(items, list) or len(items) > _MAX_INVENTORY_ITEMS:
        raise ValueError("M2_INVENTORY_INVALID")
    output: list[HHResumeInventoryItem] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("M2_INVENTORY_ITEM_INVALID")
        output.append(
            HHResumeInventoryItem(
                hh_resume_id=_required_text(item, "hh_resume_id"),
                version_token=_required_text(item, "version_token"),
                artifact_identity_key=_required_text(item, "artifact_identity_key"),
                master_revision_id=_required_text(item, "master_revision_id"),
                master_content_hash=_required_text(item, "master_content_hash"),
                content_hash=_required_text(item, "content_hash"),
                state=HHResumeInventoryState(_required_text(item, "state")),
                submitted_locked=_required_bool(item, "submitted_locked", default=False),
            )
        )
    return tuple(output)


def _candidate_from_json(
    data: dict[str, Any],
    *,
    master: MasterSnapshot,
) -> MaterializationDryRunCandidate:
    if not isinstance(data, dict):
        raise ValueError("M2_CANDIDATE_INVALID")
    forbidden = sorted(_DERIVED_CANDIDATE_FIELDS.intersection(data))
    if forbidden:
        raise ValueError("M2_DERIVED_FIELD_FORBIDDEN:" + ",".join(forbidden))
    spec_raw = data.get("spec")
    freshness_raw = data.get("freshness")
    if not isinstance(spec_raw, dict) or not isinstance(freshness_raw, dict):
        raise ValueError("M2_CANDIDATE_CONTRACT_INVALID")

    spec = _spec_from_json(spec_raw)
    assert_spec_identity(spec)
    verification = verify_spec(spec, master)
    if not verification.passed:
        raise ValueError(
            f"M2_SPEC_VERIFICATION_FAILED:{spec.opportunity_id}:"
            + ",".join(verification.errors)
        )

    expected_content_hash = data.get("expected_content_hash")
    if expected_content_hash is not None:
        if not isinstance(expected_content_hash, str) or not expected_content_hash.strip():
            raise ValueError("M2_EXPECTED_CONTENT_HASH_INVALID")
        expected_content_hash = expected_content_hash.strip()

    variant_ref = _optional_text(data, "variant_ref")
    coverage_review_required = any(
        "CONTENT_COVERAGE_REVIEW" in reason for reason in verification.review_reasons
    )
    return MaterializationDryRunCandidate(
        spec=spec,
        plan_signature=plan_signature(spec),
        expected_content_hash=expected_content_hash,
        freshness=_freshness_from_json(freshness_raw),
        inventory=_inventory_from_json(data.get("inventory", [])),
        human_gates=HumanGateSnapshot(),
        variant_ref=variant_ref,
        patch_hash=None,
        coverage_review_required=coverage_review_required,
        reusable_variant_requested=variant_ref is not None,
    )


def run(
    input_path: Path,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    payload = load_json_object(input_path)
    master_raw = payload.get("master")
    if not isinstance(master_raw, dict):
        raise ValueError("M2_MASTER_INPUT_INVALID")
    master_contract = load_master_source_contract(repo_root)
    master = master_from_json(
        master_raw,
        expected_document_id=master_contract.document_id,
        expected_revision_id=master_contract.revision_id,
        expected_content_hash=master_contract.content_hash,
        require_paragraphs=True,
    )

    candidates_raw = payload.get("candidates")
    if (
        not isinstance(candidates_raw, list)
        or not candidates_raw
        or len(candidates_raw) > _MAX_CANDIDATES
    ):
        raise ValueError("M2_CANDIDATES_INVALID")
    candidates = tuple(
        _candidate_from_json(item, master=master) for item in candidates_raw
    )
    report = run_hh_materialization_intent_dry_run(
        candidates,
        current_master_revision_id=master.master_revision_id,
        current_master_content_hash=master.master_content_hash,
        renderer_version=_required_text(payload, "renderer_version"),
        template_version=_required_text(payload, "template_version"),
        max_candidates=_MAX_CANDIDATES,
    )
    result = dataclass_to_dict(report)
    result["master_source_contract"] = dataclass_to_dict(master_contract)
    result["authorization_state"] = "ZERO_WRITE_ONLY"
    return result


def _render_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Zero-write HH M2 materialization intent dry-run."
    )
    parser.add_argument("input", type=Path, help="Sanitized local M2 intent input JSON")
    parser.add_argument("--output", type=Path, help="Optional local JSON report path")
    args = parser.parse_args()

    try:
        result = run(args.input)
        rendered = _render_json(result)
        if args.output:
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 0
    except (ValueError, OSError) as exc:
        stopped = {
            "schema_version": 1,
            "state": "STOPPED_SAFE",
            "write_mode": "READ_ONLY",
            "external_write_count": 0,
            "authorization_state": "ZERO_WRITE_ONLY",
            "error": str(exc),
        }
        sys.stderr.write(_render_json(stopped))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
