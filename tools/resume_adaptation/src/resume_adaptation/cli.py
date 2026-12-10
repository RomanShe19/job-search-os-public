from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from .channel import (
    CurrentSourceOfTruth,
    resolve_current_application_channel,
    resolve_current_materialization,
)
from .input_json import (
    load_json_object,
    master_from_json,
    operations_from_json,
    opportunity_from_json,
)
from .models import ApplicationChannel, dataclass_to_dict
from .planner import build_spec
from .variant_resolver import plan_signature
from .verifier import verify_spec


def _current_source_from_json(data: dict[str, Any]) -> CurrentSourceOfTruth:
    raw = data.get("current_source")
    if not isinstance(raw, dict):
        raise ValueError("CURRENT_SOURCE_REQUIRED")

    exact_url = raw.get("exact_url")
    if not isinstance(exact_url, str) or not exact_url.strip():
        raise ValueError("CURRENT_SOURCE_EXACT_URL_REQUIRED")

    source = raw.get("source", "")
    source_class = raw.get("source_class", "")
    if not isinstance(source, str) or not isinstance(source_class, str):
        raise ValueError("CURRENT_SOURCE_METADATA_INVALID")

    return CurrentSourceOfTruth(
        source=source.strip(),
        source_class=source_class.strip(),
        exact_url=exact_url.strip(),
    )


def _existing_application_channels_from_json(
    data: dict[str, Any],
) -> tuple[ApplicationChannel, ...]:
    if "existing_application_channels" not in data:
        raise ValueError("APPLICATION_HISTORY_RECONCILIATION_REQUIRED")
    raw = data["existing_application_channels"]
    if not isinstance(raw, list):
        raise ValueError("EXISTING_APPLICATION_CHANNELS_INVALID")
    try:
        return tuple(ApplicationChannel(item) for item in raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("EXISTING_APPLICATION_CHANNELS_INVALID") from exc


def _cross_post_reconciled_from_json(data: dict[str, Any]) -> bool:
    value = data.get("cross_post_reconciled", False)
    if not isinstance(value, bool):
        raise ValueError("CROSS_POST_RECONCILED_INVALID")
    return value


def run(input_path: Path) -> dict[str, Any]:
    payload = load_json_object(input_path)
    master_raw = payload.get("master")
    if not isinstance(master_raw, dict):
        raise ValueError("MASTER_INPUT_INVALID")
    master = master_from_json(master_raw)

    raw_opportunities = payload.get("opportunities", [])
    if not isinstance(raw_opportunities, list):
        raise ValueError("OPPORTUNITIES_INPUT_INVALID")
    outputs: list[dict[str, Any]] = []
    for raw in raw_opportunities:
        if not isinstance(raw, dict):
            raise ValueError("OPPORTUNITY_INPUT_INVALID")
        opportunity = opportunity_from_json(raw)
        operations_raw = raw.get("operations", [])
        if not isinstance(operations_raw, list) or any(
            not isinstance(item, dict) for item in operations_raw
        ):
            raise ValueError("OPERATIONS_INPUT_INVALID")
        operations = operations_from_json(operations_raw)
        spec = build_spec(opportunity, master, operations)
        verification = verify_spec(spec, master)

        signature = None
        materialization = None
        output_spec = spec
        if verification.passed:
            current_source = _current_source_from_json(raw)
            existing_application_channels = _existing_application_channels_from_json(raw)
            cross_post_reconciled = _cross_post_reconciled_from_json(raw)
            current_channel = resolve_current_application_channel(current_source)
            output_spec = replace(
                spec,
                vacancy_source_url=current_source.exact_url,
                application_channel=current_channel,
            )
            signature = plan_signature(output_spec)
            materialization = resolve_current_materialization(
                current_source,
                output_spec.decision,
                opportunity.direct_delivery,
                existing_application_channels=existing_application_channels,
                cross_post_reconciled=cross_post_reconciled,
            )

        outputs.append(
            {
                "opportunity_id": opportunity.opportunity_id,
                "spec": dataclass_to_dict(output_spec),
                "verification": dataclass_to_dict(verification),
                "plan_signature": signature,
                "materialization": dataclass_to_dict(materialization),
            }
        )

    return {
        "schema_version": 1,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "opportunity_count": len(outputs),
        "outputs": outputs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only Resume Adaptation Runtime M1 planner/verifier."
    )
    parser.add_argument("input", type=Path, help="JSON input with master snapshot and opportunities")
    parser.add_argument("--output", type=Path, help="Optional local output JSON path")
    args = parser.parse_args()

    result = run(args.input)
    rendered = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
