"""#137 pure HH slot-history/visibility reconciliation from local private receipts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .runtime_paths import default_state_root
from .semantic_inventory import reconcile_census_with_forms


def main() -> int:
    p = argparse.ArgumentParser(description="Reconcile HH inventory and form receipts without HH or Sheets writes")
    p.add_argument("--inventory", type=Path, required=True)
    p.add_argument("--forms", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if not args.output.resolve().is_relative_to(default_state_root().resolve()):
        raise SystemExit("PRIVATE_OUTPUT_MUST_BE_UNDER_STATE_ROOT")
    if args.output.exists():
        raise SystemExit("RECONCILIATION_RECEIPT_ALREADY_EXISTS")
    try:
        inventory = json.loads(args.inventory.read_text(encoding="utf8"))
        forms = json.loads(args.forms.read_text(encoding="utf8"))
        result = reconcile_census_with_forms(inventory, forms)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8")
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (ValueError, OSError, TypeError, KeyError) as exc:
        print(json.dumps({"state": "STOPPED_SAFE", "reason": str(exc),
                          "hh_writes": 0, "application_submits": 0}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
